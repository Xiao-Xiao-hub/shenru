#!/usr/bin/env bash
# 910B 真机已验证（2026-11-22，华为云 ModelArts）
# Qwen3.5-9B、vLLM / vLLM-Ascend 0.23.0。安装步骤见 install_910b.md。
set -e
work_dir=${WORK_DIR:-/home/ma-user/work/ict-eval}
# 厂商的环境脚本会读取可选的环境变量，加载后再启用 nounset。
# shellcheck disable=SC1091
source /usr/local/Ascend/ascend-toolkit/set_env.sh
# shellcheck disable=SC1091
source /usr/local/Ascend/nnal/atb/set_env.sh --cxx_abi=1
set -u
export PATH="$work_dir/engine/bin:$PATH"
export VLLM_WORKER_MULTIPROC_METHOD=spawn OMP_NUM_THREADS=1
exec "$work_dir/engine/bin/python" -m vllm.entrypoints.openai.api_server \
    --model "${MODEL_PATH:-$work_dir/model}" --served-model-name "${SERVED_MODEL_NAME:-ascend-qwen35-9b}" \
    --host 127.0.0.1 --port "${PORT:-8000}" --dtype bfloat16 --tensor-parallel-size 1 \
    --max-model-len 24576 --max-num-seqs "${MAX_NUM_SEQS:-1}" --max-num-batched-tokens 1024 \
    --gpu-memory-utilization 0.85 --enforce-eager --language-model-only \
    --reasoning-parser qwen3 --enable-auto-tool-choice --tool-call-parser qwen3_coder
