"""经 Nexent 上的智能体回答问答题库，输出与 eval/e5_run.py 相同格式的回答文件（给 eval/e5_qa.py 打分）。

每题一个新会话，串行运行（本地模型一次只跑一个请求）。每题的完整记录（请求、全部事件、原始 SSE、会话回读）
保存在 --records 目录下，已有记录的题不重跑，所以中断后可以直接再运行一次接着做。

用法（在 Windows 的工作区里）：
  python ops/nexent/e5_batch.py --name nexent-qwen35-9b [--limit 20] [--ids Q001,Q049]
回答写到 eval/results/e5-answers-<name>.jsonl，记录在 --records 指定的目录（默认仓库下的 run/nexent-e5）下的 <name>/<题号>.json。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ask import summarize
from run_checks import run_one
from setup import DEFAULT_ENV, ROOT, Nexent


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--name", required=True)
    ap.add_argument("--gold", type=Path, default=ROOT / "data/eval/e5_qa.jsonl")
    ap.add_argument("--records", type=Path, default=ROOT / "run/nexent-e5")
    ap.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    ap.add_argument("--agent-id", type=int)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--ids", help="只跑这些题号（逗号分隔）")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    qs = [json.loads(ln) for ln in a.gold.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
    if a.ids:
        want = set(a.ids.split(","))
        qs = [q for q in qs if q["id"] in want]
    qs = qs[: a.limit]
    out = ROOT / "eval/results" / f"e5-answers-{a.name}.jsonl"
    rows: dict[str, dict] = {}
    if out.exists():
        for ln in out.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                r = json.loads(ln)
                rows[r["id"]] = r
    client = Nexent(a.env_file)
    client.login()
    agent_id = a.agent_id or next(x["agent_id"] for x in client.request("GET", "/agent/list") if x["name"] == "shenru")
    done = 0
    try:
        for i, q in enumerate(qs, 1):
            path = a.records / a.name / f"{q['id']}.json"
            if path.exists():
                record = json.loads(path.read_text(encoding="utf-8"))
            else:
                record = run_one(client, agent_id, 0, path, query=q["question"], verbose=False)
            s = summarize(record)
            row = {"id": q["id"], "answer": s["answer"] if s["success"] else "", "seconds": s["seconds"],
                   "tool_calls": [{"tool": c["name"], "args": c["arguments"]} for c in s["tools"]]}
            if not s["success"]:
                row["error"] = ("协议失败" if s["protocol_failed"] else str(s["transport_error"] or s["errors"] or s["persisted_status"]))[:300]
                row["raw_answer"] = s["answer"][:2000]
            rows[q["id"]] = row
            done += s["success"]
            out.write_text("\n".join(json.dumps(rows[k], ensure_ascii=False) for k in sorted(rows)) + "\n", encoding="utf-8")
            print(f"{i}/{len(qs)} {q['id']} {s['seconds']}s 工具 {len(s['tools'])} 次 {'成功' if s['success'] else '失败：' + row['error'][:60]}", flush=True)
    finally:
        client.client.close()
    meta = {"mode": "nexent", "agent_id": agent_id, "n": len(rows), "success": sum(1 for r in rows.values() if r.get("answer")),
            "records": str(a.records / a.name)}
    (ROOT / "eval/results" / f"e5-answers-{a.name}.meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    print(meta)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
