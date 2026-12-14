#!/usr/bin/env bash
# 910B 真机已验证（2026-11-23 至 24 日，贵阳一，单卡 910B4；本阶段使用保留的 ModelArts 工作盘）。
# 单卡 910B4，使用保留工作盘上的 ms-swift 环境。
set -eo pipefail
source /usr/local/Ascend/ascend-toolkit/set_env.sh
source /usr/local/Ascend/nnal/atb/set_env.sh --cxx_abi=1
set -u
cd "${FT_WORK:-/home/ma-user/work/ft-v1}"
base=${SMOKE_WORK:-/home/ma-user/work/ft-smoke}
source "$base/env/bin/activate"
export HF_HUB_OFFLINE=1 WANDB_DISABLED=true ASCEND_RT_VISIBLE_DEVICES=0 OMP_NUM_THREADS=4
export PYTORCH_NPU_ALLOC_CONF=expandable_segments:True
export METER_DIR=${OUTPUT_DIR:-$PWD/train}
data=${DATA_PATH:-$PWD/train.swift.jsonl}
val=${VAL_PATH:-$PWD/val.swift.jsonl}
acc=${GRAD_ACC:-8}
export EARLY_STOP_PATIENCE=${EARLY_STOP_PATIENCE:-2}
plugins=("$base/meter.py")
callbacks=(smoke_meter)
thinking=(--enable_thinking false)
if [[ ${V2_DATA:-0} == 1 ]]; then
  thinking=(--enable_thinking true --preserve_thinking false --add_non_thinking_prefix true)
  plugins+=("$PWD/v2_swift.py")
  if [[ ${V2_SMOKE:-0} == 1 ]]; then
    plugins+=("$PWD/v2_smoke_meter.py")
    callbacks+=(v2_batch_audit)
  fi
fi
if (( EARLY_STOP_PATIENCE > 0 )); then
  plugins+=("$PWD/early_stop.py")
  callbacks+=(after_first_epoch)
fi
every=${EVAL_STEPS:-$(python -c 'import math,sys; print(max(1,round(math.ceil(sum(1 for _ in open(sys.argv[1]))/int(sys.argv[2]))/3)))' "$data" "$acc")}
resume=()
sample_file="$METER_DIR/hbm.csv"
start_file="$METER_DIR/start.utc"
if [[ -n ${RESUME_FROM:-} ]]; then
  test "${V2_DATA:-0}" = 1
  test -s "$METER_DIR/end.utc"
  python "$PWD/v2_resume.py"
  resume=(--resume_from_checkpoint "$RESUME_FROM" --resume_only_model false)
  callbacks+=(v2_resume_audit)
  plugins+=("$PWD/v2_resume.py")
  sample_file="$METER_DIR/hbm-resume.csv"
  start_file="$METER_DIR/resume-start.utc"
else
  mkdir "$METER_DIR"
fi
python "$base/sample.py" "$sample_file" &
sampler=$!
trap 'kill "$sampler" 2>/dev/null || true; wait "$sampler" 2>/dev/null || true' EXIT
date -u +%FT%TZ > "$start_file"
swift sft --model "$base/model" --model_type qwen3_5 --tuner_type lora \
  --dataset "$data" --val_dataset "$val" --split_dataset_ratio 0 --max_length 8192 \
  --lora_rank 16 --lora_alpha 32 --lora_dropout 0.05 --target_modules all-linear \
  --freeze_vit true --freeze_aligner true --loss_scale default+ignore_empty_think "${thinking[@]}" \
  --torch_dtype bfloat16 --bf16 true --attn_impl sdpa --gradient_checkpointing true \
  --per_device_train_batch_size 1 --gradient_accumulation_steps "$acc" --num_train_epochs "${EPOCHS:-3}" \
  --learning_rate 1e-4 --lr_scheduler_type cosine --warmup_ratio 0.05 --seed 20261123 \
  --eval_strategy steps --eval_steps "$every" --per_device_eval_batch_size 1 --prediction_loss_only true \
  --save_strategy steps --save_steps "$every" --save_total_limit 0 --output_dir "$METER_DIR" --add_version false \
  --logging_steps 1 --logging_nan_inf_filter false --include_num_input_tokens_seen true \
  --dataloader_num_workers 0 --dataset_num_proc 1 --metric_for_best_model eval_loss --greater_is_better false --external_plugins "${plugins[@]}" \
  --callbacks "${callbacks[@]}" --report_to none "${resume[@]}"
date -u +%FT%TZ > "$METER_DIR/end.utc"
