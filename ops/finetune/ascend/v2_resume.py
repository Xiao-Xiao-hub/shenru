"""在更新参数前核对完整存档与实际恢复的优化器、学习率及训练状态。"""
import hashlib
import json
import math
import os
from pathlib import Path

import torch
from swift.callbacks import TrainerCallback, callbacks_map


def optimizer_steps(states):
    return sorted({int(item["step"]) for item in states.values()})


def audit(checkpoint):
    files = {}
    for name in ("optimizer.pt", "scheduler.pt", "trainer_state.json", "rng_state.pth",
                 "adapter_model.safetensors", "adapter_config.json"):
        path = checkpoint / name
        with path.open("rb") as f:
            files[name] = {"bytes": path.stat().st_size, "sha256": hashlib.file_digest(f, "sha256").hexdigest()}
        assert files[name]["bytes"] > 0
    state = json.loads((checkpoint / "trainer_state.json").read_text())
    step = state["global_step"]
    optimizer = torch.load(checkpoint / "optimizer.pt", map_location="cpu", weights_only=True)
    sched = torch.load(checkpoint / "scheduler.pt", map_location="cpu", weights_only=True)
    groups = optimizer["param_groups"]
    assert set(optimizer["state"]) == {p for g in groups for p in g["params"]}
    assert all("exp_avg" in s and "exp_avg_sq" in s for s in optimizer["state"].values())
    assert optimizer_steps(optimizer["state"]) == [step]
    assert sched["last_epoch"] == step and sched["_last_lr"] == [g["lr"] for g in groups]
    assert state["eval_steps"] == state["save_steps"] and checkpoint.name == f"checkpoint-{step}"
    return dict(step=step, epoch=state["epoch"], max_steps=state["max_steps"], interval=state["eval_steps"],
                last_lr=sched["_last_lr"], optimizer_slots=len(optimizer["state"]),
                input_tokens=state["num_input_tokens_seen"], files=files)


class ResumeAudit(TrainerCallback):
    def on_train_begin(self, args, state, control, optimizer, lr_scheduler, **kwargs):
        self.work = Path(args.output_dir)
        self.ref = json.loads((self.work / "resume-checkpoint.json").read_text())
        step = self.ref["step"]
        assert state.global_step == lr_scheduler.last_epoch == step
        assert state.num_input_tokens_seen == self.ref["input_tokens"]
        assert state.max_steps == self.ref["max_steps"]
        assert state.save_steps == state.eval_steps == self.ref["interval"]
        assert not args.ignore_data_skip
        assert optimizer_steps(optimizer.state) == [step] and len(optimizer.state) == self.ref["optimizer_slots"]
        assert self.ref["last_lr"] == [g["lr"] for g in optimizer.param_groups]
        self.record(state, optimizer, lr_scheduler, "加载后")

    def record(self, state, optimizer, scheduler, stage):
        row = dict(stage=stage, step=state.global_step, scheduler_step=scheduler.last_epoch,
                   lr=[g["lr"] for g in optimizer.param_groups], input_tokens=state.num_input_tokens_seen)
        with (self.work / "resume-live.jsonl").open("a") as f:
            print(json.dumps(row, ensure_ascii=False), file=f)

    def on_step_end(self, args, state, control, optimizer, lr_scheduler, **kwargs):
        if state.global_step == self.ref["step"] + 1:
            assert lr_scheduler.last_epoch == state.global_step
            assert state.num_input_tokens_seen > self.ref["input_tokens"]
            warm = args.get_warmup_steps(state.max_steps)
            fraction = (state.global_step - warm) / (state.max_steps - warm)
            expected = args.learning_rate * (1 + math.cos(math.pi * fraction)) / 2
            assert all(math.isclose(g["lr"], expected, rel_tol=1e-8) for g in optimizer.param_groups)
            self.record(state, optimizer, lr_scheduler, "首个续训步后")


callbacks_map["v2_resume_audit"] = ResumeAudit

if __name__ == "__main__":
    ck = Path(os.environ["RESUME_FROM"])
    (ck.parent / "resume-checkpoint.json").write_text(json.dumps(audit(ck), indent=2))
