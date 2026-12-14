"""从 uv.lock 导出 Windows x64 CPython 3.12 的备料回执。用 uv run --extra dev python ops/offline_wheels.py。"""
import argparse
import hashlib
import json
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import unquote, urlsplit

from packaging.requirements import Requirement
from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import parse_wheel_filename

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "nexent/evidence/platform/offline/wheels-v12-win-amd64-py312.json"
TARGET = {"sys_platform": "win32", "os_name": "nt", "platform_system": "Windows",
          "platform_machine": "AMD64", "python_version": "3.12", "python_full_version": "3.12.10",
          "implementation_name": "cpython", "platform_python_implementation": "CPython"}


def requirements(extra):
    cmd = ["uv", "export", "--frozen", "--no-emit-project", "--no-hashes", "--no-annotate"]
    if extra:
        cmd += ["--extra", extra]
    output = subprocess.check_output(cmd, cwd=ROOT, text=True)
    result = set()
    for line in output.splitlines():
        if not line or line.startswith("#"):
            continue
        req = Requirement(line)
        if not req.marker or req.marker.evaluate(TARGET):
            version, = req.specifier
            result.add((req.name, version.version))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-dir", type=Path, help="逐件核实已下载 wheel 的大小和 SHA-256")
    args = parser.parse_args()
    lock = (ROOT / "uv.lock").read_bytes()
    packages = {(p["name"], p["version"]): p for p in tomllib.loads(lock.decode())["package"]}
    tags = list(cpython_tags((3, 12), ["cp312"], ["win_amd64"]))
    tags.extend(compatible_tags((3, 12), "cp312", ["win_amd64"]))
    groups = {g: requirements(extra) for g, extra in [("core", ""), ("ocr", "ocr"), ("embed", "embed")]}
    rows = []
    for key in sorted(set.union(*groups.values())):
        options = []
        for wheel in packages[key]["wheels"]:
            filename = unquote(urlsplit(wheel["url"]).path.split("/")[-1])
            wheel_tags = parse_wheel_filename(filename)[3]
            rank = next((i for i, t in enumerate(tags) if t in wheel_tags), None)
            if rank is not None:
                options.append((rank, filename, wheel))
        if not options:
            sys.exit(f"目标平台缺 wheel：{key}")
        _, filename, wheel = min(options)
        uses = ["core"] if key in groups["core"] else [g for g, deps in groups.items() if key in deps]
        rows.append(dict(name=key[0], version=key[1], groups=uses, filename=filename,
                         size=wheel["size"], sha256=wheel["hash"].removeprefix("sha256:")))
    receipt = dict(target=TARGET, method="uv export --frozen，按目标 marker 与 wheel 标签择件；清单来自锁文件",
                   uv_lock_sha256=hashlib.sha256(lock).hexdigest(), count=len(rows),
                   size=sum(r["size"] for r in rows), wheels=rows)
    if args.verify_dir:
        for row in rows:
            artifact = args.verify_dir / row["filename"]
            if not artifact.is_file() or artifact.stat().st_size != row["size"]:
                sys.exit(f"缺件或长度不符：{artifact}")
            with artifact.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != row["sha256"]:
                    sys.exit(f"摘要不符：{artifact}")
        receipt["verification"] = {"host": sys.platform, "files_size_and_sha256_verified": len(rows)}
    OUT.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
