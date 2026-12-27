"""Build a KV-cache ONNX predictor for the pinned Qwen3 CustomVoice CPU export."""
from pathlib import Path
import hashlib
import shutil
import tempfile
import json

ORIGINAL = "5f134a8cdb4b68fceca2791d7cde3584dd1a5692a3ce8fb4c9d9f644a67ffec1"


def compile_predictor(source, target):
    import onnx
    from onnx import helper as h, TensorProto as T
    from onnx.utils import Extractor

    with source.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != ORIGINAL:
            raise ValueError("Qwen3 模型版本不符，不能转换此预测器")
    model = onnx.load(source)
    graph = model.graph
    del graph.value_info[:]
    def add_input(name, dtype, dims):
        graph.input.append(h.make_tensor_value_info(name, dtype, dims))
    add_input("step_ids", T.INT64, ["current"])
    add_input("mask", T.FLOAT, [1, 1, "current", "total"])
    graph.initializer.append(h.make_tensor("last", T.INT64, [], [-1]))
    nodes = list(graph.node)
    del graph.node[:]
    for node in nodes:
        name = node.output[0]
        if name == "/model/Range_output_0":
            graph.node.append(h.make_node("Identity", ["step_ids"], [name]))
            continue
        if name.endswith("/self_attn/Add_2_output_0"):
            node.input[1] = "mask"
        if node.op_type == "Gather" and node.input[0] == "/model/norm/Mul_1_output_0":
            node.input[1] = "last"
        if name == "/Concat_output_0":
            node.output[0] = "full_inputs"
            graph.node.append(node)
            graph.node.append(h.make_node("Gather", ["full_inputs", "step_ids"], [name], axis=1))
            continue
        # Concatenate cached K/V before expanding the eight KV heads to 16.
        if name.endswith(("/self_attn/Add_1_output_0", "/self_attn/Transpose_2_output_0")):
            key = ("k" if "/Add_" in name else "v") + name.split("layers.")[1].split("/")[0]
            add_input("old_" + key, T.FLOAT, [1, 8, "old", 128])
            node.output[0] = "new_" + key
            graph.node.append(node)
            graph.node.append(h.make_node("Concat", ["old_" + key, "new_" + key], [name], axis=2))
            graph.output.append(h.make_tensor_value_info(name,T.FLOAT,[1,8,"total",128]))
            continue
        graph.node.append(node)
    assert len(graph.output) == 11
    # Retain just the dependencies of the logits and the new K/V tensors.
    model = Extractor(model).extract_model([v.name for v in graph.input], [v.name for v in graph.output])
    onnx.checker.check_model(model)
    onnx.save(model, target)

# onnx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice b7c9117ef8ef762236b304723fd1980ee4369cf8
# Tokenizer files from Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice. Both Apache-2.0.
FILES = {
    "config.json": "17a07f527a1c25ea30b4e023a184482a23d3e279d697b1dc81b1bde498d29cf9",
    "vocab.json": "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910",
    "merges.txt": "599bab54075088774b1733fde865d5bd747cbcc7a547c5bc12610e874e26f5e3",
    "codec_embed.onnx": "c268d24060a87ad790cbd56206a7eac2b9c6878d3cb11ac518997e84b51669d2",
    "residual_embed.onnx": "e21df5b0160784e642910d2038931da782d56c234b8ad5da50f2f3d647e4960d",
    "talker_cache.onnx": "fa3de5daa36a7a1b9859b02f1536fda37d3f2479caba23930ec754d3009ef5bc",
    "text_embed.onnx": "7af915442cfb3912fd9d66ed0881a45f9d35c559b34f016cfb113f073e459942",
    "tok_decoder.onnx": "8ec10051735029f6e08b04834128c9108428885c39384f443e49a6790ccb129f",
}


def install(source):
    dest = Path(__file__).resolve().parent / "tools" / "qwen3-custom-int4"
    if dest.exists():
        raise FileExistsError(dest)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / dest.name
        stage.mkdir()
        for name, expected in FILES.items():
            folder = source / "cpu_int4" if name.endswith(".onnx") else source
            target = stage / name
            shutil.copyfile(folder / name, target)
            with target.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                    raise ValueError("文件校验失败 " + name)
        pred = stage / "predictor_kv.onnx"
        compile_predictor(source / "cpu_int4/code_predictor.onnx", pred)
        with pred.open("rb") as f:
            hashes = dict(FILES, **{pred.name: hashlib.file_digest(f, "sha256").hexdigest()})
        (stage / "hashes.json").write_text(json.dumps(hashes, indent=2), encoding="utf8")
        stage.rename(dest)
    print(dest)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Prepare a local Qwen3 ONNX model once")
    parser.add_argument("source", type=Path)
    install(parser.parse_args().source)
