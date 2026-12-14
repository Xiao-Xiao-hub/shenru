# 910B 真机已验证（2026-11-24，贵阳一，单卡 910B4）。
"""ms-swift 存档回调。首轮记录全局最低值，从首轮之后开始计连续未改善次数。"""

import json
import os
import time
from datetime import datetime
from pathlib import Path

from swift.callbacks import callbacks_map
from swift.callbacks.early_stop import EarlyStopCallback


class AfterFirstEpoch(EarlyStopCallback):
    def __init__(self, args, trainer):
        super().__init__(args, trainer)
        self.total_interval = int(os.environ["EARLY_STOP_PATIENCE"])

    def on_train_begin(self, args, state, control, **kwargs):
        if os.environ.get("RESUME_FROM"):
            path = Path(args.output_dir) / "early-stop.jsonl"
            previous = json.loads(path.read_text().splitlines()[-1])
            assert previous["step"] == state.global_step
            assert previous["best"] == state.best_metric
            self.best_metric = state.best_metric
            self.interval = previous["stale"]

    def on_save(self, args, state, control, **kwargs):
        ev = [
            r
            for r in state.log_history
            if r.get("step") == state.global_step and "eval_loss" in r
        ]
        if not ev:
            return
        if state.best_metric is None:
            raise RuntimeError("训练器没有维护最低验证损失")
        if state.epoch <= 1:
            self.best_metric = state.best_metric
            self.interval = 0
        else:
            super().on_save(args, state, control, **kwargs)
        with (Path(args.output_dir) / "early-stop.jsonl").open("a") as stream:
            print(
                json.dumps(
                    dict(
                        step=state.global_step,
                        epoch=state.epoch,
                        eval_loss=ev[-1]["eval_loss"],
                        best=state.best_metric,
                        stale=self.interval,
                        patience=self.total_interval,
                        early_stop=self.interval >= self.total_interval,
                    )
                ),
                file=stream,
            )

        budget = Path(args.output_dir).parent / "cloud-budget.json"
        if (
            os.environ.get("V2_DATA") == "1"
            and budget.is_file()
            and not control.should_training_stop
        ):
            policy = json.loads(budget.read_text())
            step, interval = state.global_step, state.eval_steps
            start = datetime.fromisoformat(
                (Path(args.output_dir) / "start.utc").read_text().strip()
            ).timestamp()
            now = time.time()
            # 首轮后才计未改善次数。用现有数据估算最早合法早停点和后处理费用。
            first_eligible = (policy["steps_per_epoch"] // interval + 1) * interval
            earliest = (
                max(step + interval, first_eligible)
                + (self.total_interval - self.interval - 1) * interval
            )
            remaining = max(0, min(earliest, state.max_steps) - step)
            training_seconds = now - start
            if "previous_training_seconds" in policy:
                resumed = (Path(args.output_dir) / "resume-start.utc").read_text().strip()
                training_seconds = policy["previous_training_seconds"] + now - datetime.fromisoformat(resumed).timestamp()
            finish_hours = (
                policy.get("previous_cloud_seconds", 0) + now - policy["cloud_start"]
                + training_seconds / step * remaining
            ) / 3600 + policy["delivery_hours"]
            projected = finish_hours * policy["hourly"] + policy["other_yuan"]
            record = dict(
                step=step,
                earliest_step=min(earliest, state.max_steps),
                projected_yuan=projected,
            )
            with (Path(args.output_dir) / "budget.jsonl").open("a") as stream:
                print(json.dumps(record), file=stream)
            if projected > policy["limit_yuan"]:
                (Path(args.output_dir) / "budget-stop.json").write_text(
                    json.dumps(record)
                )
                control.should_training_stop = True


callbacks_map["after_first_epoch"] = AfterFirstEpoch
