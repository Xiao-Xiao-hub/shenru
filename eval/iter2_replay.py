"""按真实工具调用参数重放失败题；复用指定提交的 pack 源码并核对返回长度。"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

from shenru.api import Service
from shenru.embed import VectorIndex
from shenru.store import Store


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--directory", type=Path, required=True)
    ap.add_argument("--commit", required=True)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--ids", nargs="*")
    ap.add_argument("--out", type=Path, help="另存重放结果，保留较早的审计记录")
    a = ap.parse_args()
    os.environ.update(SHENRU_EMBED_CACHE=os.environ.get("SHENRU_EMBED_CACHE") or str(Path(__file__).resolve().parents[1] / "models/embed"), SHENRU_EMBED_OFFLINE="1")
    # 后续轮次的辅助检索模块也必须与被重放提交一致。
    helper_ref = f"{a.commit}:shenru/pack_evidence.py"
    if subprocess.run(["git", "cat-file", "-e", helper_ref], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        helper_source = subprocess.check_output(["git", "show", helper_ref])
        helper_path = a.directory / "原始辅助检索实现.py"
        if not helper_path.exists():
            helper_path.write_bytes(helper_source)
        elif helper_path.read_bytes() != helper_source:
            raise RuntimeError("该目录已经保存不同版本的辅助源码")
        helper_spec = importlib.util.spec_from_file_location("shenru.pack_evidence", helper_path)
        helper = importlib.util.module_from_spec(helper_spec)
        sys.modules["shenru.pack_evidence"] = helper
        helper_spec.loader.exec_module(helper)
    source = subprocess.check_output(["git", "show", f"{a.commit}:shenru/pack.py"])
    source_path = a.directory / "原始工具实现.py"
    if not source_path.exists():
        source_path.write_bytes(source)
    elif source_path.read_bytes() != source:
        raise RuntimeError("该目录已经保存不同版本的工具源码")
    spec = importlib.util.spec_from_file_location("shenru.pack", source_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["shenru.pack"] = module
    spec.loader.exec_module(module)
    svc = Service(Store(a.db))
    svc.today = "2026-11-17"
    svc.vectors = VectorIndex(svc.store)
    svc.vectors._sync()
    result = []
    for path in sorted(a.directory.glob("e5-answers-*.jsonl")):
        score_file = a.directory / f"e5-score-{path.stem}.json"
        ids = set(a.ids or [])
        if score_file.exists() and not a.ids:
            ids = {r["id"] for r in json.loads(score_file.read_text(encoding="utf-8"))["rows"] if r.get("strict") is not True}
        for row in map(json.loads, path.read_text(encoding="utf-8").splitlines()):
            if row["id"] not in ids:
                continue
            calls = []
            for call in row["tool_calls"]:
                args = call["args"]
                if call["tool"] == "regulation_lookup":
                    out = svc.regulation_lookup(args.get("question", ""), args.get("date") or None, args.get("industry") or None)
                elif call["tool"] == "cite":
                    out = svc.cite(args.get("anchor_id", ""))
                else:
                    continue
                length = len(json.dumps(out, ensure_ascii=False))
                calls.append({**call, "重放长度": length, "长度一致": length == call["chars"], "返回": out})
            result.append({"文件": path.name, "题号": row["id"], "调用": calls})
            print(f"已重放 {path.name}/{row['id']}", flush=True)
    (a.out or a.directory / "失分题实际工具重放.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
