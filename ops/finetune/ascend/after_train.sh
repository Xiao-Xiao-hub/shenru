#!/usr/bin/env bash
# 910B 真机已验证（2026-11-23 至 24 日，贵阳一，单卡 910B4；本阶段使用保留的 ModelArts 工作盘）。
# 训练结束后分别执行 compare 和 export，两者共享同一个验证损失最低的存档。
set -eo pipefail
source /usr/local/Ascend/ascend-toolkit/set_env.sh
source /usr/local/Ascend/nnal/atb/set_env.sh --cxx_abi=1
set -u
cd "${FT_WORK:-/home/ma-user/work/ft-v1}"
source "${SMOKE_WORK:-/home/ma-user/work/ft-smoke}/env/bin/activate"
export MODEL=${MODEL:-/home/ma-user/work/ft-smoke/model}
export HF_HUB_OFFLINE=1 OMP_NUM_THREADS=4
export PYTORCH_NPU_ALLOC_CONF=expandable_segments:True
train=${OUTPUT_DIR:-$PWD/train}
test -s "$train/end.utc"
case "$1" in
  select)
    python choose_checkpoint.py "$train" > selection.tmp
    mv selection.tmp selection.json
    exit ;;
esac
step=$(python -c 'import json; print(json.load(open("selection.json"))["step"])')
export ADAPTER="$train/checkpoint-$step"
export LLAMA_CPP=${LLAMA_CPP:-$PWD/llama-src} EXPORT_DIR=${EXPORT_DIR:-$PWD/export}
case "$1" in
  compare)
    python compare.py "$MODEL" "$ADAPTER" "${COMPARE_PATH:-${VAL_PATH:-$PWD/val.swift.jsonl}}" ;;
  export)
    mkdir -p "$EXPORT_DIR"
    for stage in merge convert quantize verify; do
      # 每个阶段单独留存输出。只跳过已成功且记录了耗时的阶段。
      [[ -f "$EXPORT_DIR/$stage.seconds" ]] && continue
      begin=$(date +%s)
      bash export.sh "$stage" > "$EXPORT_DIR/$stage.stdout" 2> "$EXPORT_DIR/$stage.stderr"
      if [[ "$stage" == verify ]]; then
        python -c 'import sys,re; s=open(sys.argv[1]).read(); assert re.search("[\u4e00-\u9fff]", s) and "\ufffd" not in s' "$EXPORT_DIR/$stage.stdout"
      fi
      echo "$(($(date +%s)-begin))" > "$EXPORT_DIR/$stage.seconds"
      echo "$stage $(cat "$EXPORT_DIR/$stage.seconds") 秒"
    done
    python pack.py "$ADAPTER" "$train" "$EXPORT_DIR" ;;
  *) exit 2 ;;
esac
