#!/usr/bin/env bash
# 910B 真机已验证（2026-11-23 至 24 日，贵阳一 910B4 Notebook 的 ARM CPU）：merge、convert、quantize、gguf 的两步、verify。
# ollama 阶段已在 Windows（Ollama 0.34.3）上用 v0 验证：上游布局的 GGUF 先经 gguf_to_ollama.py 改写再导入。
# https://huggingface.co/docs/peft/developer_guides/lora
# https://github.com/ggml-org/llama.cpp/tree/7d9b931df9bb7c689f067a7fed23e7f5253951f6
# https://docs.ollama.com/import
set -euo pipefail
stage=${1:-help}
out=${EXPORT_DIR:-"$PWD/export-shenru"}
intermediate=${INTERMEDIATE_DIR:-$out}
mkdir -p "$out" "$intermediate"
case "$stage" in
  merge|resave)
    : "${MODEL:?基座目录}"
    adapter=""
    if [[ "$stage" == merge ]]; then
      adapter=${ADAPTER:?训练所得 LoRA 目录}
    fi
    python - "$MODEL" "$adapter" "$intermediate/merged" <<'PY'
import sys, torch
from pathlib import Path
from peft import PeftModel
from transformers import AutoProcessor, Qwen3_5ForConditionalGeneration
base, adapter, target=sys.argv[1:]
if Path(target).exists(): raise SystemExit("请选择新的合并输出目录")
model=Qwen3_5ForConditionalGeneration.from_pretrained(base,dtype=torch.bfloat16,device_map="cpu")
if adapter:
    model=PeftModel.from_pretrained(model,adapter).merge_and_unload(safe_merge=True)
model.save_pretrained(target,safe_serialization=True)
AutoProcessor.from_pretrained(base).save_pretrained(target)
PY
    ;;
  convert)
    : "${LLAMA_CPP:?指定 llama.cpp 源码目录}"
    [[ ! -e "$intermediate/model-f16.gguf" ]]
    python "$LLAMA_CPP/convert_hf_to_gguf.py" "$intermediate/merged" --no-mtp --outfile "$intermediate/model-f16.gguf" --outtype f16
    ;;
  quantize)
    : "${LLAMA_CPP:?指定 llama.cpp 源码目录}"
    [[ -s "$intermediate/model-f16.gguf" && ! -e "$out/model-Q4_K_M.gguf" ]]
    "$LLAMA_CPP/build/bin/llama-quantize" "$intermediate/model-f16.gguf" "$out/model-Q4_K_M.gguf" Q4_K_M "${CPU_THREADS:-8}"
    ;;
  gguf)
    bash "$0" convert
    bash "$0" quantize
    ;;
  verify)
    : "${LLAMA_CPP:?指定 llama.cpp 源码目录}"
    prompt=$'<|im_start|>user\n请用一句中文说明作业前为什么要核对清单。<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n'
    "$LLAMA_CPP/build/bin/llama-completion" -m "$out/model-Q4_K_M.gguf" -p "$prompt" -c 512 -n 48 -t "${CPU_THREADS:-8}" --temp 0 --no-conversation --no-display-prompt --no-warmup --simple-io
    ;;
  ollama)
    # 在装有 Ollama 0.34.3、官方 9B 和 24k 参照别名的 Windows 主机运行。
    # 先拆开两组量化投影，再复用官方模板、解析器、投影仪和参数建立两个标签。
    # OLLAMA_HOST 可指向独立端口。导入命令本身只创建并回读模型。
    python "$(dirname "$0")/gguf_to_ollama.py" "$out/model-Q4_K_M.gguf" "${OLLAMA_NAME:-shenru-sft:q4_k_m}"
    ;;
  *) echo "分阶段调用：export.sh merge | resave | convert | quantize | gguf | verify | ollama"; exit 2 ;;
esac
