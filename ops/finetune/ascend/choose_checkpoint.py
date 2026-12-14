# 910B 真机已验证（2026-11-23 至 24 日，贵阳一，单卡 910B4；本阶段使用保留的 ModelArts 工作盘）。
"""按完整存档中保存的未舍入验证损失选择，损失相同时取较早的步。"""

import json
import math
import os
import sys
from pathlib import Path

root = Path(sys.argv[1])
scores = []
paths = sorted(root.glob("checkpoint-*"), key=lambda p: int(p.name.split("-")[-1]))
if not paths:
    raise ValueError("没有找到训练存档")
last = json.loads((paths[-1] / "trainer_state.json").read_text())
history = root / "early-stop.jsonl"
stops = (
    list(map(json.loads, history.read_text().splitlines())) if history.exists() else []
)
early = bool(
    stops and stops[-1]["early_stop"] and stops[-1]["step"] == last["global_step"]
)
budget = root / "budget-stop.json"
budget_cutoff = (
    os.environ.get("DELIVER_AT_BUDGET") == "1" and budget.is_file()
    and json.loads(budget.read_text())["step"] == last["global_step"]
)
if last["global_step"] != last["max_steps"] and not early and not budget_cutoff:
    raise ValueError("训练尚未完成")
interval = last["eval_steps"]
if interval < 1 or interval != last["save_steps"]:
    raise ValueError("评估和存档间隔须相同")
expected = list(range(interval, last["global_step"] + 1, interval))
if last["global_step"] not in expected and any(
    r.get("step") == last["global_step"] and "eval_loss" in r
    for r in last["log_history"]
):
    expected.append(last["global_step"])
for path in paths:
    state = json.loads((path / "trainer_state.json").read_text())
    step = state["global_step"]
    if step not in expected:
        continue
    (loss,) = [
        r["eval_loss"]
        for r in state["log_history"]
        if r["step"] == step and "eval_loss" in r
    ]
    if not math.isfinite(loss) or not (path / "adapter_model.safetensors").is_file():
        raise ValueError(f"存档无效 {step}")
    scores.append((step, loss))
scores.sort()
if [s for s, _ in scores] != expected or not scores:
    raise ValueError(f"验证存档不全 {scores}")
step, loss = min(scores, key=lambda r: (r[1], r[0]))
print(
    json.dumps(
        {
            "step": step,
            "loss": loss,
            "scores": scores,
            "last_step": last["global_step"],
            "early_stop": early,
            "budget_cutoff": budget_cutoff,
        },
        indent=2,
    )
)
