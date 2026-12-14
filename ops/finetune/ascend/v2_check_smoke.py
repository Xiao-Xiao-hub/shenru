"""按训练器的实际微批核对 20 步、标签数、有限损失和整卡显存。"""

import csv, json, math
from collections import Counter
from pathlib import Path

p = Path("smoke")
read = lambda f: [json.loads(l) for l in (p / f).read_text().splitlines()]
actual = read("microbatches.jsonl")
expected = json.load(open("mac-smoke.json"))
assert Counter((r["input_sha256"], r["loss"]) for r in actual) == Counter(
    (r["input_sha256"], r["loss"]) for r in expected
)
steps = read("steps.jsonl")
losses = read("loss.jsonl")
assert (
    len(steps) == len(losses) == 20
    and len(expected) == 160
    and all(math.isfinite(r["loss"]) and math.isfinite(r["grad_norm"]) for r in losses)
)
peak = max(int(r["used_mb"]) for r in csv.DictReader((p / "hbm.csv").open()))
assert 0 < peak < 32768
Path("smoke-proof.json").write_text(
    json.dumps(
        {
            "steps": len(steps),
            "microbatches": len(actual),
            "loss_tokens": sum(r["loss"] for r in actual),
            "peak_mb": peak,
            "first_loss": losses[0]["loss"],
            "last_loss": losses[-1]["loss"],
            "all_batches_match": True,
        }
    )
)
