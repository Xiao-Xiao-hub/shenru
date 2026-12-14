"""给一批原始文件生成校验清单（相对路径、大小、修改时间、SHA-256），用来留存原创与过程证据。

清单本身提交进 git：提交时间和哈希一起，能证明这些文件在那个时间点已经存在且之后没有被改动；
文件本体体积大（事故报告原件等），另行归档，不进仓库。

用法：python ops/evidence/manifest.py --root data/raw --name data-raw [--out docs/evidence]
输出：<out>/<name>.manifest.csv 和 <out>/<name>.summary.json（文件数、总字节数、清单自身的 SHA-256）
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--out", type=Path, default=ROOT / "docs/evidence")
    a = ap.parse_args()
    files = sorted(p for p in a.root.rglob("*") if p.is_file())
    a.out.mkdir(parents=True, exist_ok=True)
    dst = a.out / f"{a.name}.manifest.csv"
    total = 0
    with dst.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["path", "bytes", "modified_utc", "sha256"])
        for p in files:
            st = p.stat()
            total += st.st_size
            w.writerow([p.relative_to(a.root).as_posix(), st.st_size,
                        datetime.fromtimestamp(st.st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), sha256(p)])
    summary = {"name": a.name, "root": str(a.root), "files": len(files), "bytes": total,
               "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "manifest_sha256": sha256(dst)}
    (a.out / f"{a.name}.summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    main()
