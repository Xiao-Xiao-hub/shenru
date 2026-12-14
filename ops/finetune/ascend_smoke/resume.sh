#!/usr/bin/env bash
# 910B 真机已验证（2026-11-23，贵阳一 cn-southwest-2，modelarts.bm.npu.arm.1snt9b1，pytorch_2.10.0-cann_9.1.0-py_3.12-hce_2.0.2607.1-aarch64-snt9b）
set -eu
: "${RESUME_FROM:?请指定包含 optimizer.pt 和 trainer_state.json 的存档}"
: "${OUTPUT_DIR:?请为续训指定新输出目录}"
exec bash "$(dirname "$0")/train.sh"
