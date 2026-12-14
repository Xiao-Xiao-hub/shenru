# 在 ModelArts Notebook 上运行慎入的对话模型

Notebook 负责推理，本机运行慎入或 Nexent。先在 Notebook 上看到模型实际生成的正文，再接本机或容器。以下硬件、软件和费用来自 2026-11-22 的单卡实测。华为云的入门教程可用于熟悉控制台，其示例模型是 Qwen3-8B；本项目的 Qwen3.5-9B 使用下面指定的版本。[原始实测](../../docs/reference/昇腾真机推理实测.md) · [华为云 Notebook 入门](https://support.huaweicloud.com/qs-modelarts/modelarts_06_0034.html)

## 1. 创建实例

在华为云控制台选择“西南－贵阳一”，进入 ModelArts 的“开发环境 → Notebook”，创建按需计费实例，选择公共资源池。对照以下记录选规格，提交前查看本次价格。

| 选项 | 2026-11-22 的配置 |
|---|---|
| 计算规格 | `modelarts.bm.npu.arm.1snt9b1`，1 张 910B4，24 个 ARM vCPU、192 GB 内存 |
| 镜像 | `pytorch_2.10.0-cann_9.1.0-py_3.12-hce_2.0.2607.1-aarch64-snt9b` |
| 工作盘 | 50 GB 托管 EVS，工作目录 `/home/ma-user/work` |
| 自动停止 | 2 小时。实测首次因可用区容量不足创建失败，删除失败实例后以同规格创建成功。 |

如需使用第 4 步的 SSH 接法，创建时开启“SSH 远程开发”，选择密钥对，私钥留在本机。实例达到“运行中”后，打开 JupyterLab，从启动页打开 Terminal。使用 Notebook 单元格时选择 `pytorch-2.10.0` 内核，默认 Python 3.9 内核没有预装 PyTorch。[华为云 SSH 远程开发](https://support.huaweicloud.com/devtool-modelarts/devtool-modelarts_0021.html)

## 2. 安装、下载和启动

在 JupyterLab 的工作盘文件浏览器上传 `serve_vllm_ascend_910b.sh` 到 `/home/ma-user/work/`。在终端运行下面两行，核对卡型、HBM 与环境，然后执行安装页第 1、2 步。下载目标为魔搭的 `Qwen/Qwen3.5-9B`。启动脚本留在前台，后续操作另开终端。[910B 完整安装命令](install_910b.md) · [BF16 启动脚本](serve_vllm_ascend_910b.sh)

```bash
npu-smi info
/home/ma-user/anaconda3/envs/PyTorch-2.10.0/bin/python -c 'import sys, torch, torch_npu; print(sys.version, torch.__version__, torch_npu.__version__)'
```

## 3. 在 Notebook 本机验证

在第二个 Notebook 终端执行。第一条返回的模型 ID 应为 `ascend-qwen35-9b`；第二条的 `choices[0].message.content` 应有正文。实测 FP16 在生成阶段才报错，因此这两项需要分别检查。

```bash
curl -fsS http://127.0.0.1:8000/v1/models
curl -fsS http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"ascend-qwen35-9b","messages":[{"role":"user","content":"请回复就绪"}],"temperature":0,"max_tokens":64,"chat_template_kwargs":{"enable_thinking":false}}'
```

## 4. 接到 Mac 和 Nexent

历史实测经已鉴权的 ModelArts HTTPS 入口和回环转发接入，匿名访问入口返回 302。长请求曾断连，随后在 Notebook 内走回环续跑。下面给出基于华为云 SSH 远程开发的另一种接法，适用于允许 TCP 端口转发的实例；这条 SSH 命令未在该次实例运行。接入回执 · [远程开发地址说明](https://support.huaweicloud.com/devtool-modelarts/devtool-modelarts_0021.html)

1. 在实例详情的“基本信息”复制 SSH 远程开发的域名、用户名和端口。把下面的示例值换成控制台值，私钥路径换成创建时保存的位置。在运行客户端的 Mac 上执行，并保持终端开启。
2. 在 Mac 的另一个终端执行模型列表检查。得到模型 ID 后，本机应用的基址为 `http://127.0.0.1:18457/v1`。如果 SSH 提示端口转发被禁止，可在 Notebook 内按第 3 步验证，远程 Nexent 需要可用的鉴权转发通道。
3. Docker Desktop 中的 Nexent 通过 `http://host.docker.internal:18457/v1` 访问宿主机转发端口。在 Nexent 所在宿主机建立隧道，从 Nexent 容器检查同一模型名，再按登记手册配置。容器的 `127.0.0.1` 指向容器自身。[Nexent 登记步骤](nexent_backend.md)

```bash
# Mac 终端一，替换路径、域名和端口
ssh_key="$HOME/.ssh/modelarts.pem"
ssh_host='替换为实例的SSH域名'
ssh_port='替换为控制台端口'
chmod 600 "$ssh_key"
ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 \
  -L 127.0.0.1:18457:127.0.0.1:8000 -i "$ssh_key" -p "$ssh_port" "ma-user@$ssh_host"

# Mac 终端二
curl -fsS http://127.0.0.1:18457/v1/models
docker exec nexent-runtime python -c "import json,urllib.request; print([m['id'] for m in json.load(urllib.request.urlopen('http://host.docker.internal:18457/v1/models'))['data']])"
```

## 5. 回收并核对费用

先把需要的输出从工作盘下载到本机。结束本机隧道与 Notebook 中的服务。在该区域的 Notebook 列表点击“停止”，等状态变为“已停止”后删除该实例及随实例管理的工作盘。刷新列表，按实例名或 ID 确认已消失。如另外创建了独立云硬盘、SFS 或 OBS，分别去对应服务核对保留资源的费用。自动停止只结束计算。[华为云停止收费说明](https://support.huaweicloud.com/price-modelarts/modelarts_05_0109.html)

实测回收后区域内实例数为 0。在费用中心按资源 ID 核对：成功实例计算现金支出 **23.90 元**，托管盘 **0.08 元**，合计 **23.98 元**；首次创建失败的实例没有账单。这是该次账单金额。回收记录 · 当月实例账单
