"""Rebuild MyCut 08 from pinned, verified CosyVoice ONNX files on CPU."""

import tempfile
from collections import Counter
from pathlib import Path

from mycut import ROOT, digest, require

DEST = ROOT / "tools/cosy08"
UPSTREAM = "FunAudioLLM/Fun-CosyVoice3-0.5B-2512/resolve/29e01c4e8d000f4bcd70751be16fa94bf3d85a18"
EXPORT = "Lourdle/Fun-CosyVoice3-0.5B-2512_ONNX/resolve/77a2fcc7aaa535394a4de490c4d9a4c57cec8d33"
FLOW = "cbcd99556e71c91229fc19ed7655133222a50c35dccbf3b74b0527f18ca024dd"
FILES = {
    "campplus.onnx": "a6ac6a63997761ae2997373e2ee1c47040854b4b759ea41ec48e4e42df0f4d73",
    "speech_tokenizer_v3.onnx": "23236a74175dbdda47afc66dbadd5bcb41303c467a57c261cb8539ad9db9208d",
    "hift.onnx": "9831daaeda8662730c703cf3c763617e6a60bd04c23c4f07f595fd6a7601a6f1",
    "flow_08.onnx": "4165fd78938bbe8cf7cb2b6c258ee7ae3f2d5e06f21c98ecfbeec12d2ba49564",
    "flow_int8.data": "bebda1ee9ef75b01805517b6e48f125e61131e086dcb45f25ddbd49c9d451583",
}


def build_filters(output):
    """Optional reproduction of the bundled DSP tables, no model or recording.

    Reference build: numpy 1.26.4, librosa 0.10.2, torch and torchaudio 2.7.0 CPU.
    These build dependencies are not needed for installation or inference.
    """
    import numpy as np
    import torch
    import torchaudio
    from librosa.filters import mel
    from torchaudio.compliance.kaldi import get_mel_banks

    b = torchaudio.transforms.Resample(24000, 16000)
    np.savez_compressed(
        output,
        whisper=mel(sr=16000, n_fft=400, n_mels=128),
        kaldi=get_mel_banks(80, 512, 16000.0, 20.0, 0.0, 100.0, -500.0, 1.0)[0].numpy(),
        mel=mel(sr=24000, n_fft=1920, n_mels=80),
        resample=b.kernel[:, 0, :].numpy(),
        width=b.width,
        whann=torch.hann_window(400).numpy(),
        mhann=torch.hann_window(1920).numpy(),
        kpow=torch.hann_window(400, periodic=False).pow(0.85).numpy(),
    )


def graphnodes(graph):
    for node in graph.node:
        yield node
        for attribute in node.attribute:
            if attribute.HasField("g"):
                yield from graphnodes(attribute.g)


def build(fn, dest):
    import numpy as np
    import onnx
    from onnx import helper as h
    from onnx import numpy_helper as nh

    require(digest(fn) == FLOW, "Flow 模型校验失败")
    model = onnx.load(str(fn))
    top = {node.name: node for node in model.graph.node}
    # Integrate the entire cosine schedule, including its last interval.
    grid = np.linspace(0.0, 1.0, 5, dtype=np.float32) * np.float32(np.pi / 2.0)
    top["/decoder/Constant_5"].attribute[0].t.CopyFrom(nh.from_array(grid))
    top["/decoder/Constant_40"].attribute[0].t.CopyFrom(
        nh.from_array(np.array(4, dtype=np.float32))
    )
    # Dynamic uint8 activations and per-channel uint8 weights inside the DiT loop.
    g = model.graph
    orig = {z.name: z for z in g.initializer}
    assert model.opset_import and len(g.output) > 0
    allns = list(graphnodes(g))
    refs = Counter(i for n in allns for i in n.input)
    target = {
        n.input[1]: (n.op_type == "Gemm")
        for n in allns
        if n.op_type in ("MatMul", "Gemm")
        and n.input[1] in orig
        and "/decoder/estimator/" in n.name
        and len(orig[n.input[1]].dims) == 2
    }

    require(len(target) == 159, "Flow 结构不匹配")
    data_path = dest / "flow_int8.data"
    q_names = {}

    def ext(z, buf, stream):
        off = stream.tell()
        stream.write(buf)
        z.ClearField("raw_data")
        z.ClearField("external_data")
        z.data_location = onnx.TensorProto.EXTERNAL
        for key, val in [
            ("location", data_path.name),
            ("offset", off),
            ("length", len(buf)),
        ]:
            entry = z.external_data.add()
            entry.key = key
            entry.value = str(val)

    with data_path.open("wb") as fo:
        for idx, (key, z) in enumerate(orig.items()):
            if key not in target:
                if z.ByteSize() >= 8192:
                    x = nh.to_array(z, base_dir=str(fn.parent))
                    ext(z, x.tobytes(), fo)
                continue
            arr = nh.to_array(z, base_dir=str(fn.parent))
            assert refs[key] == 1 and arr.dtype == np.float32
            if target[key]:
                arr = arr.T
            arr = np.ascontiguousarray(arr)

            scale = np.maximum(np.abs(arr).max(axis=0), np.float32(1e-10)) / np.float32(
                127.0
            )
            q = (np.clip(np.rint(arr / scale), -127, 127) + 128).astype("uint8")
            prefix = "B6_w_" + str(idx)
            q_names[key] = prefix
            z.name = prefix
            z.data_type = onnx.TensorProto.UINT8
            del z.dims[:]
            z.dims.extend(q.shape)
            ext(z, q.tobytes(), fo)
            g.initializer.extend(
                [
                    nh.from_array(scale, prefix + "_scale"),
                    nh.from_array(
                        np.full(scale.shape, 128, dtype="uint8"), prefix + "_zp"
                    ),
                ]
            )
    count = 0

    def rewrite(graph):
        nonlocal count
        dynamic = {}
        nodes = []
        for n in graph.node:
            for a in n.attribute:
                if a.HasField("g"):
                    rewrite(a.g)
            if n.op_type not in ("MatMul", "Gemm") or n.input[1] not in target:
                nodes.append(n)
                continue
            isgem = n.op_type == "Gemm"
            if isgem:
                attr = {a.name: h.get_attribute_value(a) for a in n.attribute}
                assert (
                    attr.get("transB", 0) == 1
                    and not attr.get("transA", 0)
                    and attr.get("alpha", 1.0) == attr.get("beta", 1.0) == 1.0
                )
            a, b = n.input[:2]
            prefix = "B6_op_" + str(count)
            count += 1
            w = q_names[b]
            if a not in dynamic:
                x = prefix + "_x"
                dynamic[a] = x
                nodes.append(
                    h.make_node(
                        "DynamicQuantizeLinear",
                        [a],
                        [x, x + "_s", x + "_z"],
                        name=x + "/dynamic",
                    )
                )
            x = dynamic[a]
            nodes.append(
                h.make_node(
                    "MatMulInteger",
                    [x, w, x + "_z", w + "_zp"],
                    [prefix + "_yq"],
                    name=prefix + "/integer",
                )
            )
            nodes.append(
                h.make_node(
                    "Cast",
                    [prefix + "_yq"],
                    [prefix + "_yf"],
                    to=onnx.TensorProto.FLOAT,
                    name=prefix + "/cast",
                )
            )
            nodes.append(
                h.make_node(
                    "Mul",
                    [x + "_s", w + "_scale"],
                    [prefix + "_factor"],
                    name=prefix + "/scale",
                )
            )
            hasbias = isgem and len(n.input) > 2
            nodes.append(
                h.make_node(
                    "Mul",
                    [prefix + "_yf", prefix + "_factor"],
                    [prefix + "_v" if hasbias else n.output[0]],
                    name=prefix + "/dequant",
                )
            )
            if hasbias:
                nodes.append(
                    h.make_node(
                        "Add",
                        [prefix + "_v", n.input[2]],
                        [n.output[0]],
                        name=prefix + "/bias",
                    )
                )
        del graph.node[:]
        graph.node.extend(nodes)

    rewrite(g)
    assert count == len(target)
    path = dest / "flow_08.onnx"
    path.write_bytes(model.SerializeToString())
    onnx.checker.check_model(str(path))
    for name in ("flow_int8.data", "flow_08.onnx"):
        require(digest(dest / name) == FILES[name], "生成模型与 08 基准不一致 " + name)


def install():
    from setup_audio import fetch

    DEST.mkdir(parents=True, exist_ok=True)
    for name in ("speech_tokenizer_v3.onnx", "campplus.onnx", "hift.onnx"):
        repo = EXPORT if name == "hift.onnx" else UPSTREAM
        fetch(None, DEST / name, FILES[name], f"https://huggingface.co/{repo}/{name}")
    if not all(
        (DEST / n).is_file() and digest(DEST / n) == FILES[n]
        for n in ("flow_int8.data", "flow_08.onnx")
    ):
        with tempfile.TemporaryDirectory(dir=DEST) as tmp:
            folder = Path(tmp)
            src = folder / "flow_fp32.onnx"
            fetch(None, src, FLOW, f"https://huggingface.co/{EXPORT}/{src.name}")
            build(src, folder)
            for name in ("flow_int8.data", "flow_08.onnx"):
                (folder / name).replace(DEST / name)
    print("CosyVoice 3 ONNX INT8 08 ready")
    if not (ROOT / "voices/zh-female-07.flac").is_file():
        print("还需在本机提供 voices/zh-female-07.flac")


if __name__ == "__main__":
    install()
