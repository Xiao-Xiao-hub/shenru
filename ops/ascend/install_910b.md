# 910B 安装与排障

本页复原 2026-11-22 在 ModelArts 单卡 910B4 上跑通的文本推理环境。使用 A2 版 vLLM-Ascend 0.23.0，镜像预置 CANN 9.1.0、Python 3.12.3、PyTorch 2.10.0 和 torch_npu 2.10.0.post4。Notebook 镜像名与开机步骤见 [ModelArts 操作手册](modelarts_notebook.md)。[原始安装记录](../../docs/reference/昇腾真机推理实测.md#部署与排障)

## 1. 在 Notebook 终端安装

以下整段在同一个 Bash 终端执行。两个虚拟环境位于工作盘，继承镜像的 PyTorch 环境，分别用于推理和下载。wheel 链接选择 910B、aarch64、cp312 变体，保存时采用 pip 接受的标准文件名。

```bash
mkdir -p /home/ma-user/work/ict-eval
cd /home/ma-user/work/ict-eval
PY=/home/ma-user/anaconda3/envs/PyTorch-2.10.0/bin/python
"$PY" -m venv --system-site-packages engine
"$PY" -m venv --system-site-packages download
download/bin/python -m pip install modelscope

export PATH="$PWD/engine/bin:$PATH"
export VLLM_TARGET_DEVICE=empty SETUPTOOLS_SCM_PRETEND_VERSION=0.23.0
index=https://mirrors.huaweicloud.com/ascend/repos/pypi
wheel=vllm_ascend-0.23.0-cp312-cp312-manylinux_2_34_aarch64
curl -fL "$index/variant/vllm-ascend/$wheel-910b.whl" -o "$wheel.whl"
curl -fL https://files.pythonhosted.org/packages/68/c6/c4dc766b09e93de278693502612de0beba822983d4f609830406ead65cc9/vllm-0.23.0.tar.gz -o vllm.tar.gz
tar -xzf vllm.tar.gz
engine/bin/python -m pip install -U pip uv 'setuptools>=77,<81' setuptools-scm setuptools-rust wheel cmake ninja
engine/bin/python -m pip install --no-build-isolation --no-deps ./vllm-0.23.0
curl -fsSL --max-time 50 -o nanobind-2.9.2-py3-none-any.whl https://repo.huaweicloud.com/repository/pypi/packages/05/20/f8944f162df48a20f8f533f4e4faed63891aa368ceca8cc8b32d4c785ed4/nanobind-2.9.2-py3-none-any.whl || curl -fsSL --max-time 50 -o nanobind-2.9.2-py3-none-any.whl https://files.pythonhosted.org/packages/05/20/f8944f162df48a20f8f533f4e4faed63891aa368ceca8cc8b32d4c785ed4/nanobind-2.9.2-py3-none-any.whl
echo "c37957ffd5eac7eda349cff3622ecd32e5ee1244ecc912c99b5bc8188bafd16e  nanobind-2.9.2-py3-none-any.whl" | sha256sum -c -
engine/bin/python -m pip install --no-index --no-deps ./nanobind-2.9.2-py3-none-any.whl
export CMAKE_ARGS="-DPython_EXECUTABLE=$PWD/engine/bin/python -Dnanobind_DIR=$(engine/bin/python -m nanobind --cmake_dir)"
echo 'opencv-python-headless==4.11.0.86' > overrides.txt
engine/bin/uv pip install --python engine/bin/python --no-build-isolation \
  --default-index https://repo.huaweicloud.com/repository/pypi/simple \
  --index "$index" --index-strategy unsafe-best-match --override overrides.txt \
  -r vllm-0.23.0/requirements/common.txt "./$wheel.whl"
engine/bin/python -m pip install --force-reinstall --no-deps --index-url "$index" triton-ascend==3.2.2
```

## 2. 下载权重并启动

在同一工作目录执行下载。实测原始权重含四个分片，共 19,306,310,880 字节。将本目录的启动脚本上传到工作盘后执行。脚本可以从任意目录调用，默认读取下列命令写入的模型目录。权重记录 · [启动脚本](serve_vllm_ascend_910b.sh)

```bash
cd /home/ma-user/work/ict-eval
download/bin/python -c "from modelscope import snapshot_download; snapshot_download('Qwen/Qwen3.5-9B', local_dir='model', max_workers=8)"
bash /home/ma-user/work/serve_vllm_ascend_910b.sh
```

另开终端访问 `http://127.0.0.1:8000/v1/models`，再按手册发一条短聊天。默认服务名为 `ascend-qwen35-9b`。用 `WORK_DIR` 选择含有 engine 的工作目录，`MODEL_PATH`、`PORT`、`SERVED_MODEL_NAME` 分别覆盖权重路径、端口和服务名。标准启动使用单并发，历史评测最后一段另以 `MAX_NUM_SEQS=8` 启动。[真机复现记录](../../docs/reference/昇腾真机推理实测.md#直连评测的复现方法)

## 安装或启动失败时

| 现象 | 实测原因与处理 |
|---|---|
| pip 丢弃 0.23.0 构建候选 | `VLLM_TARGET_DEVICE=empty` 生成的版本含 `+empty`。从上面固定的源码包解压，在本地目录构建，设备实现交给 Ascend 插件。 |
| 依赖解析在 NumPy、OpenCV 处失败 | triton-ascend 3.2.2 固定 NumPy 1.26.4，OpenCV 4.13 要求 NumPy 2。文本推理环境用 overrides.txt 将 opencv-python-headless 固定为 4.11.0.86。 |
| 构建 arctic-inference 找不到 nanobind | 先装经 SHA-256 校验的 nanobind 2.9.2，再通过 CMAKE_ARGS 指定 Python 和 nanobind 的 CMake 目录。 |
| 引擎退出并报告找不到 libatb.so | 在启动服务的同一 shell 依次加载 CANN 和 NNAL 的 ATB 环境，后者使用 `--cxx_abi=1`。启动脚本已包含这两步。 |
| Triton 无法载入昇腾扩展 | 按安装段最后一行单独重装 triton-ascend，再在已加载昇腾环境的终端执行 `engine/bin/python -c "from vllm.triton_utils import HAS_TRITON; print(HAS_TRITON)"`，实测为 True。 |
| FP16 模型列表返回 200，聊天时出现 EZ1001 | 此版 910B 环境的 aclnnRecurrentGatedDeltaRule 只接受 BF16 的 query 张量。服务启动参数使用 `--dtype bfloat16`，以实际返回的聊天正文验证生成路径。 |

安装日志节选 · 启动与算子报错 · [vLLM-Ascend 0.23.0 安装文档](https://docs.vllm.ai/projects/ascend/en/v0.23.0/installation.html)
