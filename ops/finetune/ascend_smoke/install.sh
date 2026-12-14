#!/usr/bin/env bash
# 910B 真机已验证（2026-11-23，贵阳一 cn-southwest-2，modelarts.bm.npu.arm.1snt9b1，pytorch_2.10.0-cann_9.1.0-py_3.12-hce_2.0.2607.1-aarch64-snt9b）
set -eo pipefail
source /usr/local/Ascend/ascend-toolkit/set_env.sh
source /usr/local/Ascend/nnal/atb/set_env.sh --cxx_abi=1
set -u
work=${FT_WORK:-/home/ma-user/work/ft-smoke}
cd "$work"
base=/home/ma-user/anaconda3/envs/PyTorch-2.10.0/bin/python
"$base" -m venv --system-site-packages env
source env/bin/activate
export TMPDIR="$work/tmp" PIP_CACHE_DIR="$work/pip-cache"
mkdir -p "$TMPDIR"
# 固定镜像的二进制接口，FLA 使用带 CANN 9.1 / Triton-Ascend 3.2.2 修正的提交。
cat > constraints.txt <<'EOF'
torch==2.10.0
torch-npu==2.10.0.post4
torchvision==0.25.0
numpy==1.26.4
opencv-python-headless==4.11.0.86
EOF
export PIP_CONSTRAINT="$work/constraints.txt" PIP_INDEX_URL=https://repo.huaweicloud.com/repository/pypi/simple
python -m pip install 'ms-swift==4.4.2' 'transformers==5.12.1' qwen-vl-utils
python -m pip install --index-url https://mirrors.huaweicloud.com/ascend/repos/pypi --no-deps triton-ascend==3.2.2
rev=ca3b610b8f59fa7af3c08670c292511e0e0ebc32
if [[ ! -s "fla-$rev.tar.gz" ]]; then
  curl -fL "https://codeload.github.com/fla-org/flash-linear-attention/tar.gz/$rev" -o "fla-$rev.tar.gz"
fi
python -m pip install --no-deps "fla-$rev.tar.gz"
python -m pip list --format=freeze > versions.txt
python -c 'import torch,torch_npu; from fla.ops.gated_delta_rule import chunk_gated_delta_rule; print(torch.__version__, torch_npu.__version__, torch.npu.is_available())'
