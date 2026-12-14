"""按第 6 步至最后一步的累计非填充 token、实际墙钟时间汇总。"""
import csv
import json
import math
import statistics
import sys
from pathlib import Path

for name in sys.argv[1:]:
    p = Path(name)
    steps = [json.loads(line) for line in (p / "steps.jsonl").read_text().splitlines()]
    losses = [json.loads(line) for line in (p / "loss.jsonl").read_text().splitlines()]
    assert [s["step"] for s in steps] == list(range(1, 51))
    assert [x["step"] for x in losses] == list(range(1, 51))
    assert all(math.isfinite(x["loss"]) and math.isfinite(x["grad_norm"]) for x in losses)
    warm = steps[5:]
    assert all(x["tokens"] > 0 and x["seconds"] > 0 for x in warm)
    with (p / "hbm.csv").open() as f:
        peak = max(int(row["used_mb"]) for row in csv.DictReader(f))
    print(json.dumps(dict(run=p.name, steps=len(steps), peak_card_mb=peak,
          median_seconds=statistics.median(x["seconds"] for x in warm),
          tokens_per_second=sum(x["tokens"] for x in warm) / sum(x["seconds"] for x in warm),
          first5_loss=statistics.mean(x["loss"] for x in losses[:5]),
          last5_loss=statistics.mean(x["loss"] for x in losses[-5:])), ensure_ascii=False))
