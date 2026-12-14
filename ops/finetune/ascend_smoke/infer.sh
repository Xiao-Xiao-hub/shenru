#!/usr/bin/env bash
# 910B 真机已验证（2026-11-23，贵阳一 cn-southwest-2，modelarts.bm.npu.arm.1snt9b1，pytorch_2.10.0-cann_9.1.0-py_3.12-hce_2.0.2607.1-aarch64-snt9b）
set -eo pipefail
cd "${FT_WORK:-/home/ma-user/work/ft-smoke}"
source /usr/local/Ascend/ascend-toolkit/set_env.sh
source /usr/local/Ascend/nnal/atb/set_env.sh --cxx_abi=1
export HF_HUB_OFFLINE=1 ASCEND_RT_VISIBLE_DEVICES=0
: "${ADAPTER_PATH:?请指定训练存档目录}"
exec env/bin/python infer.py
