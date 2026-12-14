"""往图谱库里登记演示用的作业（人工构造，用于演示和联调，不是任何企业的真实记录）。

用法：python -m shenru.demo --db data/shenru.db
登记后可用 job_check 核查：
  DEMO-SEWAGE-OK        材料齐全且合规
  DEMO-SEWAGE-GAS       进入前复测硫化氢超限，进入确认表仍勾“检测合格”
  DEMO-SEWAGE-PAPER     没有交底记录和风险评估记录，表上却都勾了“已完成”
  DEMO-SEWAGE-MIXED     培训过期 + 监护人被列为作业人 + 没有警示标志
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .reason.check import check_job
from .store import Store

ROOT = Path(__file__).resolve().parents[1]
DEMOS = {
    "DEMO-SEWAGE-OK": ("1号污水调节池清淤（材料合规）", []),
    "DEMO-SEWAGE-GAS": ("1号污水调节池清淤（复测硫化氢超限）", ["gas-h2s-over"]),
    "DEMO-SEWAGE-PAPER": ("1号污水调节池清淤（勾选无记录）", ["briefing-missing", "no-risk-assessment"]),
    "DEMO-SEWAGE-MIXED": ("1号污水调节池清淤（培训过期、监护人兼作业人、无警示标志）",
                          ["training-expired", "attendant-is-operator", "no-warning-sign"]),
}


def register(store: Store) -> dict[str, str]:
    sys.path.insert(0, str(ROOT))
    from eval.e3_defects import make_case
    out = {}
    for job_id, (title, defects) in DEMOS.items():
        facts, _ = make_case(defects)
        store.put_job(job_id, "permit_check", title, {}, facts)
        store.db.commit()
        out[job_id] = check_job(store, job_id)["decision"]
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="登记演示作业")
    ap.add_argument("--db", default="data/shenru.db")
    a = ap.parse_args()
    for job_id, decision in register(Store(a.db)).items():
        print(f"{job_id}: {decision}")


if __name__ == "__main__":
    main()
