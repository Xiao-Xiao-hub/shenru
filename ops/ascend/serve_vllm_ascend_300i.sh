#!/usr/bin/env bash
# 依据官方文档编写，未在真机运行
# 在 Atlas 300I Duo 的 quay.io/ascend/vllm-ascend:v0.23.0-310p 容器内运行。
# 文档 §4.1 给出镜像和设备挂载，§5 的 9B 示例给出下面的推理参数。
# https://docs.vllm.ai/projects/ascend/en/v0.23.0/_sources/tutorials/models/Qwen3.5-Dense.md
set -eu
# 官方 9B 示例从魔搭读取模型，也可用 MODEL_PATH 指向已挂载的权重目录。
export VLLM_USE_MODELSCOPE=True
args=(
    "${MODEL_PATH:-Qwen/Qwen3.5-9B}"
    --host 127.0.0.1 --port "${PORT:-1025}" --served-model-name "${SERVED_MODEL_NAME:-qwen3.5}"  # 官方回环地址与服务名
    --tensor-parallel-size 1      # Duo 支持 TP=1/2，单设备用 1
    --dtype float16 --mamba-ssm-cache-dtype float16  # 310P 的权重与状态缓存都使用 FP16
    --max-model-len 16384 --max-num-seqs 32 --gpu-memory-utilization 0.90  # 官方 9B 示例的上下文、并发、HBM 比例
    --trust-remote-code           # 官方 Qwen 权重的加载参数
    --speculative-config '{"method":"qwen3_5_mtp","num_speculative_tokens":1}'  # 官方 MTP 配置
    --compilation-config '{"cudagraph_mode":"FULL_DECODE_ONLY","cudagraph_capture_sizes":[2,4,8,16]}'  # 官方单设备图配置
    --additional-config '{"ascend_compilation_config":{"enable_npugraph_ex":false}}'  # 官方 310P 图编译选项
    # 同一模型的解析器取自 Qwen 模型卡与本项目 910B 工具调用记录，在 310P 上未实测。
    # https://huggingface.co/Qwen/Qwen3.5-9B
    --reasoning-parser qwen3 --enable-auto-tool-choice --tool-call-parser qwen3_coder
)
exec vllm serve "${args[@]}"
