"""依据官方文档编写，未在真机运行。ms-swift 回调，记录同步后的耗时、实际非填充 token 与进程峰值 HBM。"""

import argparse
import json
import os
import statistics
import time
from pathlib import Path


def report(path, mean_tokens):
    steps = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if [s["step"] for s in steps] != list(range(1, 51)):
        raise ValueError("计量需要连续且完整的50个优化步")
    seconds = sum(s["seconds"] for s in steps)
    total = sum(s["tokens"] for s in steps)
    if total <= 0:
        raise ValueError("训练器缺少实际 token 计数")
    rate = total / seconds
    print(
        f"50步训练窗口 {seconds:.2f} 秒，{rate:.1f} token/秒，平均 {seconds / 50:.2f} 秒/步，单步中位数 {statistics.median(s['seconds'] for s in steps):.2f} 秒"
    )
    print(
        "进程峰值分配 / 预留 GiB",
        max(s["allocated"] for s in steps) / 2**30,
        max(s["reserved"] for s in steps) / 2**30,
    )
    for n in (5000, 10000, 15000):
        h = n * mean_tokens * 2 / rate / 3600
        print(
            f"{n}条 × {mean_tokens:.1f} token × 2轮：{h:.2f} 小时，计算费 {h * 18.682:.2f} 元"
        )


def register():
    import torch
    from swift.callbacks import TrainerCallback, callbacks_map

    class Meter(TrainerCallback):
        def on_train_begin(self, args, state, control, **kw):
            torch.npu.synchronize()
            self.start = time.monotonic()
            self.tokens = state.num_input_tokens_seen
            self.path = Path(os.environ["FT_METER_PATH"])
            self.stream = self.path.open("x")

        def on_step_end(self, args, state, control, **kw):
            torch.npu.synchronize()
            now = time.monotonic()
            row = {
                "step": state.global_step,
                "seconds": now - self.start,
                "tokens": state.num_input_tokens_seen - self.tokens,
                "allocated": torch.npu.max_memory_allocated(),
                "reserved": torch.npu.max_memory_reserved(),
            }
            print(json.dumps(row), file=self.stream, flush=True)
            self.start = now
            self.tokens = state.num_input_tokens_seen

        def on_train_end(self, *args, **kwargs):
            self.stream.close()

    callbacks_map["shenru_meter"] = Meter


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("log", type=Path)
    ap.add_argument(
        "--mean-tokens",
        type=float,
        required=True,
        help="按每道成品的各对话行token之和取平均",
    )
    a = ap.parse_args()
    report(a.log, a.mean_tokens)
else:
    register()
