#!/usr/bin/env bash
# 910B 真机已验证（2026-11-23，贵阳一 cn-southwest-2，modelarts.bm.npu.arm.1snt9b1，pytorch_2.10.0-cann_9.1.0-py_3.12-hce_2.0.2607.1-aarch64-snt9b）
set -eo pipefail
source /usr/local/Ascend/ascend-toolkit/set_env.sh
source /usr/local/Ascend/nnal/atb/set_env.sh --cxx_abi=1
set -u
cd "${FT_WORK:-/home/ma-user/work/ft-smoke}"
source env/bin/activate
export ASCEND_RT_VISIBLE_DEVICES=0 OMP_NUM_THREADS=4
export PYTORCH_NPU_ALLOC_CONF=expandable_segments:True
export HF_HUB_OFFLINE=1 WANDB_DISABLED=true
export METER_DIR="${OUTPUT_DIR:?请指定新的输出目录}"
mkdir -p "$METER_DIR"
[[ ! -e "$METER_DIR/hbm.csv" ]] || exit 2
python sample.py "$METER_DIR/hbm.csv" &
sampler=$!
trap 'kill "$sampler" 2>/dev/null || true; wait "$sampler" 2>/dev/null || true' EXIT
extra=()
if [[ -n ${RESUME_FROM:-} ]]; then extra+=(--resume_from_checkpoint "$RESUME_FROM"); fi
if [[ -n ${MAX_STEPS:-} ]]; then extra+=(--max_steps "$MAX_STEPS"); fi
swift sft --model "$PWD/model" --model_type qwen3_5 --tuner_type lora \
  --dataset "${DATA_PATH:?请指定训练 JSONL}" --split_dataset_ratio 0 --max_length "${SEQ_LEN:-2048}" \
  --lora_rank 16 --lora_alpha 32 --lora_dropout 0.05 --target_modules all-linear \
  --freeze_vit true --freeze_aligner true --loss_scale default --torch_dtype bfloat16 --bf16 true \
  --attn_impl sdpa --learning_rate 1e-4 --lr_scheduler_type cosine --warmup_ratio 0.03 \
  --per_device_train_batch_size 1 --gradient_accumulation_steps "${GRAD_ACC:-2}" \
  --gradient_checkpointing "${GRAD_CKPT:-true}" --num_train_epochs "${EPOCHS:-2}" \
  --output_dir "$OUTPUT_DIR" --add_version false --save_steps "${SAVE_STEPS:-50}" --save_total_limit 2 \
  --logging_steps 1 --logging_nan_inf_filter false --include_num_input_tokens_seen true \
  --dataloader_num_workers 0 --dataset_num_proc 1 --external_plugins "$PWD/meter.py" \
  --callbacks smoke_meter --report_to none "${extra[@]}"
