"""Install only the public web components and local HTTP client for MyCut."""
from pathlib import Path
import shutil
import subprocess
import tempfile

REVISION="8c40ca796c785e27a46a3eef562c43309f5e39f8"
SOURCE="https://github.com/jackotom/hongguo-drama.git"


def install(tools):
    tools.mkdir(exist_ok=True)
    target=tools/"jackotom-hongguo"
    if target.exists():
        raise SystemExit(f"已有目录，未覆盖 {target}")
    npm=shutil.which("npm.cmd") or shutil.which("npm")
    if not npm or not shutil.which("node") or not shutil.which("git"):
        raise SystemExit("请检查 Node.js、npm 和 Git")
    with tempfile.TemporaryDirectory(dir=tools) as temp:
        repo=Path(temp)/"repo"
        deps=Path(temp)/"http"
        deps.mkdir()
        def git(*args):
            subprocess.run(["git","-C",str(repo),*args],check=True)
        repo.mkdir()
        git("init","-q")
        git("remote","add","origin",SOURCE)
        git("fetch","--depth=1","origin",REVISION)
        git("sparse-checkout","set","--no-cone","/src/native/*.js","/src/native/*.json",
            "/package.json","/LICENSE","/README_ZH.md")
        git("checkout","--detach",REVISION)
        subprocess.run([npm,"install","--prefix",str(deps),"--ignore-scripts","--no-audit",
                        "--no-fund","axios@1.20.0"],check=True)
        (deps/"node_modules").rename(repo/"node_modules")
        subprocess.run(["node","-e","require('./src/native/hongguo.js')"],cwd=repo,check=True)
        repo.rename(target)
    print("已安装",target)


if __name__=="__main__":
    install(Path(__file__).resolve().parent/"tools")
