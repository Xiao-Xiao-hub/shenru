"""在 Windows x64 上从指定的源码和数据生成可搬移的离线包。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tarfile
import zipfile

NAME = "ShenRu-Windows-x64"
WORK = Path(os.environ.get("SHENRU_BUNDLE_WORK") or Path.cwd() / "bundle-work")  # 下载缓存与中间文件；可用 --work 指定
PYTHON = "cpython-3.12.16+20261211-x86_64-pc-windows-msvc-install_only.tar.gz"
OLLAMA = "ollama-windows-amd64.zip"
RELEASES = {
    PYTHON: ("astral-sh/python-build-standalone", "20261211",
             "f9dad5bbd14035202bf9598e2032ac15d3036b6ab3e1acaaa13d3f9986168b82"),
    OLLAMA: ("ollama/ollama", "v0.34.3",
             "306ce9e81e3491d147f558e60d7a389499f244d10f71859c6e4e899241d1b4ae"),
}
BASE = Path("manifests/registry.ollama.ai/library")
BGE = "models--Qdrant--bge-small-zh-v1.5"


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def release(filename: str) -> Path:
    repo, tag, sha = RELEASES[filename]
    path = WORK / "cache" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        url = f"https://github.com/{repo}/releases/download/{tag}/{filename.replace('+', '%2B')}"
        part = path.with_suffix(path.suffix + ".part")
        subprocess.run(["curl.exe", "-fL", "--retry", "3", "-o", part, url], check=True)
        if digest(part) != sha:
            raise ValueError(f"{filename} 下载校验失败")
        part.replace(path)
    elif digest(path) != sha:
        raise ValueError(f"缓存校验失败，请移走后重试：{path}")
    return path


def install(source, root, env):
    runtime = root / "runtime"
    with tarfile.open(release(PYTHON)) as archive:
        archive.extractall(runtime, filter="data")
    python = runtime / "python/python.exe"
    requirements = WORK / "cache" / "requirements.txt"
    subprocess.run(["uv", "export", "--frozen", "--no-dev", "--extra", "ocr", "--extra", "embed",
                    "--no-emit-project", "--output-file", requirements], cwd=source, env=env,
                   stdout=subprocess.DEVNULL, check=True)
    # 直接从包根目录导入源码，不安装指向构建机的可编辑项目。
    subprocess.run(["uv", "pip", "install", "--python", python, "--require-hashes", "--no-deps",
                    "--link-mode", "copy", "-r", requirements], cwd=root, env=env, check=True)
    with zipfile.ZipFile(release(OLLAMA)) as archive:
        for entry in archive.infolist():
            if "rocm" not in entry.filename.lower():
                archive.extract(entry, runtime / "ollama")
    if not (runtime / "ollama/ollama.exe").is_file():
        raise RuntimeError("未找到 ollama.exe")
    return python


def copy_models(models: Path, target: Path):
    """原模型与别名共用所有大层，只新增一份参数层。"""
    manifest = BASE / "qwen3.5/9b-q4_K_M"
    source = models / manifest
    data = json.loads(source.read_text("utf8"))
    (target / manifest).parent.mkdir(parents=True)
    shutil.copyfile(source, target / manifest)
    blobs = target / "blobs"
    blobs.mkdir()
    for layer in [data["config"], *data["layers"]]:
        sha = layer["digest"]
        if not re.fullmatch("sha256:[0-9a-f]{64}", sha):
            raise ValueError("模型摘要格式异常")
        name = sha.replace(":", "-")
        dest = blobs / name
        shutil.copyfile(models / "blobs" / name, dest)
        if dest.stat().st_size != layer["size"] or digest(dest) != sha[7:]:
            raise ValueError(f"模型文件校验失败：{name}")
    params = next(x for x in data["layers"] if x["mediaType"] == "application/vnd.ollama.image.params")
    values = json.loads((blobs / params["digest"].replace(":", "-")).read_text("utf8"))
    values.update(num_ctx=24576, temperature=0, num_batch=64, num_thread=4)
    content = json.dumps(values, separators=(",", ":"), sort_keys=True).encode()
    sha = hashlib.sha256(content).hexdigest()
    (blobs / ("sha256-" + sha)).write_bytes(content)
    params.update(digest="sha256:" + sha, size=len(content))
    alias = target / BASE / "shenru-nexent-qwen35/9b-24k"
    alias.parent.mkdir()
    alias.write_text(json.dumps(data, separators=(",", ":")), encoding="utf8")


def copy_embedding(python, root, env):
    cache = Path(os.environ.get("SHENRU_EMBED_CACHE") or Path.home() / ".cache/shenru-embed")
    model = cache / BGE
    if not (model / "refs/main").exists():
        # 仅在构建机缺少缓存时通过 fastembed 从官方模型库下载。
        model = WORK / "cache/embed" / BGE
        subprocess.run([python, "-c", "from fastembed import TextEmbedding; import sys; "
                        "TextEmbedding('BAAI/bge-small-zh-v1.5', cache_dir=sys.argv[1])",
                        model.parent], cwd=root, env=env, check=True)
    snapshot = model / "snapshots" / (model / "refs/main").read_text("ascii").strip()
    dest = root / "models/embed"
    dest.mkdir(parents=True)
    for name in ("config.json", "model_optimized.onnx", "special_tokens_map.json",
                 "tokenizer.json", "tokenizer_config.json"):
        shutil.copyfile(snapshot / name, dest / name)  # 解引用缓存里的跨目录符号链接
    env.update(SHENRU_EMBED_CACHE=str(dest), SHENRU_EMBED_MODEL_PATH=str(dest),
               SHENRU_EMBED_OFFLINE="1", HF_HUB_OFFLINE="1")


def copy_program(source, root):
    for name in ("shenru", "data/seed"):
        shutil.copytree(source / name, root / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("LICENSE", "nexent/prompts/shenru-main.md", "eval/__init__.py", "eval/e3_defects.py"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, root / name)
    # 仅打包指定源码附带的演示样本，不带走开发机上传过的其他材料。
    demo = "污水池清淤-0603"
    (root / "materials").mkdir()
    if (source / "data/jobs" / demo).is_dir():
        shutil.copytree(source / "data/jobs" / demo, root / "materials" / demo)
    for name in ("launcher.py", "启动慎入.bat", "停止慎入.bat", "使用说明.txt"):
        text = (source / "ops/bundle" / name).read_text("utf8")
        (root / name).write_text(text, encoding="utf8", newline="\r\n")


def databases(python, source, root, env):
    def run(*args):
        subprocess.run([python, "-B", "-s", "-X", "utf8", *args], cwd=root, env=env, check=True)

    # RapidOCR 的三份 ONNX 位于其 wheel 内，按模块相对路径加载。
    run("-c", "from shenru.assets.scan import _engine; _engine()")
    raw = source / "data/raw"
    run("-m", "shenru.build", "--db", "data/shenru.db", "--raw", raw)
    run("-m", "shenru.demo", "--db", "data/shenru.db")
    run("-m", "shenru.web.demo", "--db", "data/demo.db", "--raw", raw)
    for name in ("shenru.db", "demo.db"):
        db = sqlite3.connect(root / "data" / name)
        try:
            count = db.execute("SELECT COUNT(*) FROM vectors WHERE model='BAAI/bge-small-zh-v1.5'").fetchone()[0]
            if not count or db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] != 4:
                raise RuntimeError(f"{name} 的向量表或演示作业不完整")
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError(f"{name} 校验失败")
        finally:
            db.close()


def split_size(value):
    match = re.fullmatch(r"([1-9]\d*)([kmg]?)", value.lower())
    if not match:
        raise argparse.ArgumentTypeError("分卷大小请用正整数字节或 1900m、1g 等写法")
    return int(match[1]) * 1024 ** ("", "k", "m", "g").index(match[2])


def archive(root: Path, size: int):
    out = root.parent
    zip_path = out / (NAME + ".zip")
    with zipfile.ZipFile(zip_path, "x", allowZip64=True, compression=zipfile.ZIP_DEFLATED,
                         compresslevel=2) as z:
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root)
            if path.is_dir():
                if not any(path.iterdir()):
                    z.mkdir(path.relative_to(out).as_posix())
                continue
            stored = rel.parts[0] == "models" or path.suffix == ".onnx"
            z.write(path, path.relative_to(out), compress_type=zipfile.ZIP_STORED if stored else None)
    print("ZIP 字节数", zip_path.stat().st_size, flush=True)
    parts, sums = [], []
    total = hashlib.sha256()
    with zip_path.open("rb") as src:
        while src.tell() < zip_path.stat().st_size:
            part = out / f"{zip_path.name}.{len(parts)+1:03}"
            sha, left = hashlib.sha256(), size
            with part.open("xb") as f:
                while left and (block := src.read(min(left, 4 * 1024**2))):
                    f.write(block)
                    total.update(block)
                    sha.update(block)
                    left -= len(block)
            sums.append(f"{sha.hexdigest()}  {part.name}")
            parts.append(part.name)
            print(part.name, part.stat().st_size, flush=True)
    command = "+".join(parts)
    if len(command) > 7800:
        raise ValueError("分卷过多，请增大 --split-size")
    bat = out / "ShenRu-merge-and-extract.bat"  # GitHub Releases 不支持中文附件名
    bat.write_text(f"""@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if exist "{NAME}" goto exists
if exist "{NAME}.zip" goto extract
copy /b {command} "{NAME}.zip" >nul || goto failed
:extract
tar.exe -xf "{NAME}.zip" || goto failed
echo Done. Open the {NAME} folder.
exit /b 0
:exists
echo The target folder already exists. Please use an empty folder.
goto end
:failed
echo Check all parts and free disk space, then retry in a new folder.
:end
pause
exit /b 1
""", encoding="ascii", newline="\r\n")
    guide = out / "ShenRu-usage-zh.txt"
    shutil.copyfile(root / guide.name, guide)
    for file in (bat, guide):
        sums.append(f"{digest(file)}  {file.name}")
    sums.append(f"{total.hexdigest()}  {zip_path.name}")
    (out / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--ollama-models", type=Path,
                        default=Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama/models"),
                        help="本机 Ollama 模型目录（默认取 OLLAMA_MODELS，否则 ~/.ollama/models）")
    parser.add_argument("--work", type=Path, default=None, help="下载缓存与中间文件目录（默认 ./bundle-work）")
    parser.add_argument("--split-size", type=split_size, default="1900m")
    args = parser.parse_args()
    global WORK
    if args.work is not None:
        WORK = args.work.resolve()
    source, out = args.source.resolve(), args.out.resolve()
    if out.exists() and any(out.iterdir()):
        parser.error("请使用空输出目录，已有产物不会覆盖。")
    root = out / NAME
    root.mkdir(parents=True)
    temp = WORK / "tmp"
    temp.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SHENRU_", "PYTHON", "UV_PROJECT_"))}
    env.update(TEMP=str(temp), TMP=str(temp), UV_CACHE_DIR=str(WORK / "uv-cache"), PYTHONUTF8="1",
               HF_HOME=str(WORK / "cache/hf"), SHENRU_STORE="sqlite")
    print("准备运行环境", flush=True)
    python = install(source, root, env)
    copy_embedding(python, root, env)
    print("核对模型与资料", flush=True)
    copy_models(args.ollama_models.resolve(), root / "models/ollama")
    copy_program(source, root)
    databases(python, source, root, env)
    archive(root, args.split_size)


if __name__ == "__main__":
    main()
