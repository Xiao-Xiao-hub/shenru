"""记录实际送入每个冒烟微批的输入摘要和参与因果损失的标签数。"""

import hashlib
import json
import os
from pathlib import Path

from swift.callbacks import TrainerCallback, callbacks_map


class BatchAudit(TrainerCallback):
    def on_train_begin(self, args, state, control, **kwargs):
        original = self.trainer.training_step
        path = Path(os.environ["METER_DIR"]) / "microbatches.jsonl"

        def measured(model, inputs, *rest, **opts):
            ids = inputs["input_ids"][0].detach().cpu().tolist()
            labels = inputs["labels"][0].detach().cpu().tolist()
            key = hashlib.sha256(
                json.dumps(ids, separators=(",", ":")).encode()
            ).hexdigest()
            with path.open("a") as stream:
                print(
                    json.dumps(
                        {
                            "input_sha256": key,
                            "loss": sum(x != -100 for x in labels[1:]),
                        }
                    ),
                    file=stream,
                )
            return original(model, inputs, *rest, **opts)

        self.trainer.training_step = measured


callbacks_map["v2_batch_audit"] = BatchAudit
