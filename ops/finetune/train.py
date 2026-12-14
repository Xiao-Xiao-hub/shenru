"""依据官方文档编写，未在真机运行。读取 JSONL、打印配置；传 --run 才调用训练框架。"""

import argparse
import json
import os
import shlex
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--route",
        choices=["swift-npu", "factory-npu", "factory-cuda"],
        default="swift-npu",
    )
    p.add_argument(
        "--data-dir", type=Path, default=HERE.parents[1] / "data/finetune/v1"
    )
    p.add_argument("--model", default="model")
    p.add_argument("--output", default="output/shenru")
    p.add_argument("--resume")
    p.add_argument("--smoke", action="store_true")
    p.add_argument("--run", action="store_true")
    a = p.parse_args()
    swift = a.route == "swift-npu"
    if a.smoke and (not swift or a.resume):
        p.error("50步计量使用全新的 swift-npu 输出目录")
    family = "swift" if swift else "factory"
    is_v1 = (a.data_dir / f"train.{family}.jsonl").is_file()
    data = a.data_dir / (f"train.{family}.jsonl" if is_v1 else f"{family}.jsonl")
    validation = a.data_dir / f"val.{family}.jsonl"
    if is_v1 and not validation.is_file():
        p.error("缺少按取材节点分组的验证文件")
    key = "messages" if swift else "conversations"
    with data.open() as lines:
        count = 0
        for line in lines:
            if line.strip():
                row = json.loads(line)
                if not row.get(key):
                    p.error("缺少对话字段 " + key)
                count += 1
    # 项目配方见 docs/reference/微调方案.md §1.5。
    # https://github.com/modelscope/ms-swift/blob/v4.4.0/docs/source_en/BestPractices/NPU-support.md
    # https://github.com/hiyouga/LlamaFactory/blob/v0.9.5/examples/train_lora/qwen3_lora_sft.yaml
    cfg = {
        "output_dir": a.output,
        "learning_rate": 1e-4,
        "num_train_epochs": 2,
        "lr_scheduler_type": "cosine",
        "warmup_ratio": 0.04,
        "per_device_train_batch_size": 1,
        "gradient_accumulation_steps": 32,
        "gradient_checkpointing": True,
        "bf16": True,
        "logging_steps": 1 if a.smoke else 5,
        "save_steps": 50,
        "save_total_limit": 3,
        "report_to": "none",
        "lora_rank": 16,
        "lora_alpha": 32,
        "lora_dropout": 0.05,
        "seed": 20261123,
    }
    if swift:
        cmd = ["swift", "sft"]
        cfg.update(
            model=a.model,
            dataset=str(data),
            tuner_type="lora",
            target_modules="all-linear",
            torch_dtype="bfloat16",
            max_length=8192,
            freeze_vit=True,
            freeze_aligner=True,
            loss_scale="default+ignore_empty_think",
            split_dataset_ratio=0,
            enable_thinking=False,
        )
        if a.smoke:
            cfg.update(
                max_steps=50,
                include_num_input_tokens_seen="non_padding",
                callbacks="shenru_meter",
                external_plugins=str(HERE / "smoke_meter.py"),
            )
    else:
        cmd = ["llamafactory-cli", "train"]
        cfg.update(
            stage="sft",
            do_train=True,
            model_name_or_path=a.model,
            dataset="shenru",
            dataset_dir=str(a.data_dir),
            template="qwen3_5_nothink",
            finetuning_type="lora",
            lora_target="all",
            cutoff_len=8192,
            train_on_prompt=False,
            mask_history=False,
            freeze_vision_tower=True,
            freeze_multi_modal_projector=True,
        )
    if is_v1 and not a.smoke:
        cfg.update(eval_strategy="steps", eval_steps=50)
        if swift:
            cfg["val_dataset"] = str(validation)
        else:
            cfg["eval_dataset"] = "shenru_val"
    if a.resume:
        cfg["resume_from_checkpoint"] = a.resume
    for k, v in cfg.items():
        cmd.extend(["--" + k, str(v).lower() if isinstance(v, bool) else str(v)])
    print("对话行", count, "；配置命令", shlex.join(cmd), flush=True)
    if not a.run:
        return
    if not count:
        p.error("训练集为空，不能启动")
    if not a.resume and Path(a.output).exists() and any(Path(a.output).iterdir()):
        p.error("新训练需空输出目录，续训请指定 --resume")
    if a.resume and not (Path(a.resume) / "trainer_state.json").is_file():
        p.error("缺少完整断点的 trainer_state.json")
    env = os.environ.copy()
    if "npu" in a.route:
        env.update(ASCEND_RT_VISIBLE_DEVICES="0", NPROC_PER_NODE="1")
        import torch
        import torch_npu

        if not torch.npu.is_available() or not torch_npu.__version__.startswith(
            "2.10.0.post4"
        ):
            p.error("请先核对指定镜像与 NPU 环境")
    else:
        env.update(CUDA_VISIBLE_DEVICES="0")
    subprocess.run(cmd, check=True, env=env)


if __name__ == "__main__":
    main()
