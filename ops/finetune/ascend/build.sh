#!/usr/bin/env bash
# 910B 真机已验证（2026-11-23，贵阳一，单卡 910B4；本阶段使用保留的 ModelArts 工作盘）。
# 在 ModelArts 工作盘构建 CPU 量化和验证工具。
set -euo pipefail
cd "${FT_WORK:-/home/ma-user/work/ft-v0}"
revision=7d9b931df9bb7c689f067a7fed23e7f5253951f6
if [[ ! -e llama-src/CMakeLists.txt ]]; then
  mkdir -p llama-src
  curl -fsSL --connect-timeout 12 --max-time 160 "https://codeload.github.com/ggml-org/llama.cpp/tar.gz/$revision" -o llama-src.tar.gz
  tar -xzf llama-src.tar.gz --strip-components=1 -C llama-src
fi
cmake -S llama-src -B llama-src/build -DCMAKE_BUILD_TYPE=Release -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_SERVER=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DGGML_NATIVE=OFF
cmake --build llama-src/build --target llama-quantize llama-completion -j "${BUILD_JOBS:-5}"
