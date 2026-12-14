"""ms-swift 回调，记录每个优化步的实际非填充 token 数、耗时与损失。"""
import json
import os
import time
from pathlib import Path
import torch
from swift.callbacks import TrainerCallback, callbacks_map


class SmokeMeter(TrainerCallback):
    def on_train_begin(self, args, state, control, **kwargs):
        self.path = Path(os.environ["METER_DIR"])
        self.path.mkdir(parents=True, exist_ok=True)
        model = kwargs["model"]
        gdn = next((m for m in model.modules() if hasattr(m, "chunk_gated_delta_rule")), None)
        fn = getattr(gdn, "chunk_gated_delta_rule", None)
        self.emit("backend.jsonl", dict(
            gdn=getattr(fn, "__module__", None), kernel=getattr(fn, "__name__", None),
            trainable=sum(p.numel() for p in model.parameters() if p.requires_grad),
            trainable_visual=[n for n, p in model.named_parameters() if p.requires_grad and ".visual." in n]))
        self.tokens = state.num_input_tokens_seen
        torch.npu.synchronize()
        self.start = time.monotonic()

    def emit(self, file, obj):
        with (self.path / file).open("a") as stream:
            print(json.dumps(obj), file=stream)

    def on_step_end(self, args, state, control, **kwargs):
        torch.npu.synchronize()
        end = time.monotonic()
        self.emit("steps.jsonl", dict(step=state.global_step, seconds=end-self.start,
                  tokens=state.num_input_tokens_seen-self.tokens,
                  allocated=torch.npu.max_memory_allocated(), reserved=torch.npu.max_memory_reserved()))
        self.start = end
        self.tokens = state.num_input_tokens_seen

    def on_log(self, args, state, control, logs=None, **kwargs):
        if logs and "loss" in logs:
            self.emit("loss.jsonl", dict(step=state.global_step, loss=logs["loss"], grad_norm=logs.get("grad_norm")))


callbacks_map["smoke_meter"] = SmokeMeter
