#!/usr/bin/env bash
# 依据官方文档编写，未在真机运行。仅在指定 Notebook 环境执行。
set -euo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
: "${DATA_DIR:?指定含训练数据与逐行来源的审核成品目录}"
: "${MODEL:?指定魔搭基座本地目录}"
out=${OUTPUT:-output/smoke-50}
mkdir -p "$out"
export FT_METER_PATH="$out/steps.jsonl"
[[ ! -e "$FT_METER_PATH" ]] || { echo "请使用新的冒烟输出目录" >&2; exit 1; }
meta="$DATA_DIR/provenance.jsonl"
[[ -f "$meta" ]] || meta="$DATA_DIR/accepted.jsonl"
mean=$(python - "$meta" <<'PY'
import json, sys
from collections import Counter
v=Counter()
for line in open(sys.argv[1]):
    r=json.loads(line)
    if r.get("split","train") == "train":
        v[r["id"]]+=r["tokens"]
if not v:
    raise SystemExit("没有通过评审的成品")
print(sum(v.values())/len(v))
PY
)
python "$dir/train.py" --smoke --model "$MODEL" --data-dir "$DATA_DIR" --output "$out" --run
python "$dir/smoke_meter.py" "$FT_METER_PATH" --mean-tokens "$mean"
