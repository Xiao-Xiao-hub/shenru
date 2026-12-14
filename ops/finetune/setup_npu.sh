#!/usr/bin/env bash
# 依据官方文档编写，未在真机运行。请在 ModelArts 的 Bash 终端调用。
# 镜像版本来自 ops/ascend/install_910b.md。训练框架依赖的组合差异见 modelarts_finetune.md。
set -eo pipefail
route=${1:-swift}
[[ "$route" == swift || "$route" == factory ]] || { echo "用法：bash setup_npu.sh swift|factory"; exit 2; }
source /usr/local/Ascend/ascend-toolkit/set_env.sh
source /usr/local/Ascend/nnal/atb/set_env.sh --cxx_abi=1
set -u
work=${FT_WORK:-/home/ma-user/work/finetune}
mkdir -p "$work"
cd "$work"
py=/home/ma-user/anaconda3/envs/PyTorch-2.10.0/bin/python
"$py" -m venv --system-site-packages "env-$route"
source "env-$route/bin/activate"
python - <<'PY' > "$route-image-constraints.txt"
from importlib.metadata import version, PackageNotFoundError
import sys,torch,torch_npu
assert sys.version_info[:2]==(3,12) and torch.__version__.split("+")[0]=="2.10.0"
assert torch_npu.__version__.split("+")[0]=="2.10.0.post4" and torch.npu.is_available()
for name in ("torch","torch-npu","torchvision","torchaudio","triton-ascend"):
    try: print(f"{name}=={version(name)}")
    except PackageNotFoundError: pass
PY
export PIP_CONSTRAINT="$PWD/$route-image-constraints.txt"
if [[ "$route" == swift ]]; then
  # https://github.com/modelscope/ms-swift/blob/v4.4.0/docs/source_en/BestPractices/NPU-support.md
  python -m pip install 'ms-swift==4.4.0' 'transformers==5.2.0' 'qwen-vl-utils>=0.0.14' modelscope decorator
  [[ -d MindSpeed ]] || git clone --depth 1 --branch core_r0.16.0 https://gitcode.com/Ascend/MindSpeed.git
  python -m pip install ./MindSpeed
  # 此镜像推理记录使用昇腾 Triton 3.2.2；训练补丁的官方对齐环境为 3.2.1，组合待实测。
  python -m pip install triton-ascend==3.2.2 --extra-index-url https://mirrors.huaweicloud.com/ascend/repos/pypi
  python - <<'PY'
from swift.model import npu_patcher
from swift.model.chunk_gated_delta_rule import chunk_gated_delta_rule
from swift.model.npu_patch.model import patch_qwen3_5_chunk_gated_delta_rule_with_mindspeed
patch_qwen3_5_chunk_gated_delta_rule_with_mindspeed()
from transformers.models.qwen3_5 import modeling_qwen3_5 as q
assert q.chunk_gated_delta_rule is chunk_gated_delta_rule
PY
else
  # https://github.com/hiyouga/LlamaFactory/blob/v0.9.5/requirements/npu.txt
  # 该文件固定 torch 2.7.1。按镜像约束安装框架，避免解析器替换镜像的 torch。
  python -m pip install 'llamafactory @ git+https://github.com/hiyouga/LlamaFactory.git@v0.9.5' 'transformers==5.2.0' decorator
  llamafactory-cli env
fi
python -m pip check
python -m pip freeze > "$route-freeze.txt"
