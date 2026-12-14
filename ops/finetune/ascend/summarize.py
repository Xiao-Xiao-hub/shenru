"""按真实输入 token、完整训练墙钟和每 5 秒的显存采样汇总训练，绘制训练及验证损失。"""

import argparse
import csv
import json
import math
from datetime import datetime
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager


def readlines(path):
    return list(map(json.loads, path.read_text().splitlines()))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("directory", type=Path)
    ap.add_argument("--compute-rate", type=float, required=True)
    ap.add_argument("--disk-rate", type=float, required=True)
    ap.add_argument("--train-records", type=int, default=324)
    ap.add_argument("--validation-records", type=int, default=17)
    ap.add_argument("--name", default="v0 试训")
    args = ap.parse_args()
    root = args.directory
    train = root / "train"
    rows = readlines(train / "steps.jsonl")
    losses = readlines(train / "loss.jsonl")
    choice = json.loads((root / "selection.json").read_text())
    assert (
        [r["step"] for r in rows]
        == [r["step"] for r in losses]
        == list(range(1, choice.get("last_step", len(rows)) + 1))
    )
    assert all(
        math.isfinite(float(r[k])) for r in losses for k in ("loss", "grad_norm")
    )
    begin, end = [
        datetime.fromisoformat(
            (train / f"{side}.utc").read_text().strip().replace("Z", "+00:00")
        )
        for side in ("start", "end")
    ]
    seconds = (end - begin).total_seconds()
    tokens = sum(r["tokens"] for r in rows)
    rate = tokens / seconds
    with (train / "hbm.csv").open() as stream:
        mem = [
            int(r["used_mb"]) for r in csv.DictReader(stream) if r["used_mb"].isdigit()
        ]
    cost = args.compute_rate
    final_state = json.loads(
        (train / f"checkpoint-{rows[-1]['step']}" / "trainer_state.json").read_text()
    )
    records_seen = round(args.train_records * final_state["epoch"])
    avg = tokens / records_seen
    out = dict(
        steps=len(rows),
        train_input_tokens=tokens,
        records_seen=records_seen,
        epochs=final_state["epoch"],
        mean_tokens_per_training_record=avg,
        wall_seconds=seconds,
        median_step_seconds=median(r["seconds"] for r in rows),
        end_to_end_input_tokens_per_second=rate,
        npu_smi_peak_mb=max(mem),
        allocator_peak_bytes=max(r["allocated"] for r in rows),
        reserved_peak_bytes=max(r["reserved"] for r in rows),
        training_compute_yuan=seconds / 3600 * cost,
        forecast=[],
    )
    for n in (2000, 2500):
        hours = n * 3 * avg / rate / 3600
        out["forecast"].append(
            dict(
                records=n,
                epochs=3,
                tokens=round(n * avg * 3),
                hours=hours,
                compute_yuan=hours * cost,
                evs_yuan=hours * args.disk_rate,
            )
        )
    (root / "训练统计.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n"
    )
    for family in (
        "Heiti SC",
        "Hiragino Sans GB",
        "Noto Sans CJK SC",
        "Microsoft YaHei",
    ):
        if any(f.name == family for f in font_manager.fontManager.ttflist):
            plt.rcParams["font.family"] = family
            break
    fig, ax = plt.subplots(figsize=(9, 4.5), layout="constrained")
    ax.plot(
        [r["step"] for r in losses],
        [float(r["loss"]) for r in losses],
        color="#55718b",
        lw=1,
        label="训练损失（逐步）",
    )
    x, y = zip(*choice["scores"])
    ax.plot(
        x,
        y,
        color="#a34f20",
        marker="o",
        lw=2,
        label=f"验证损失（{args.validation_records} 条）",
    )
    ax.scatter(
        choice["step"],
        choice["loss"],
        s=95,
        facecolors="none",
        edgecolors="#202020",
        zorder=5,
        label="选中存档",
    )
    ax.set(
        xlabel="优化步",
        ylabel="交叉熵损失",
        xlim=(0, rows[-1]["step"] * 1.03),
        title=f"Qwen3.5-9B {args.name}",
    )
    ax.set_xticks([0, *x])
    ax.spines[["right", "top"]].set_visible(False)
    ax.grid(axis="y", alpha=0.22)
    ax.legend(frameon=False)
    fig.savefig(root / "损失曲线.png", dpi=180)
    plt.close(fig)


if __name__ == "__main__":
    main()
