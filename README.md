# 慎入（ShenRu）：有限空间作业合规助手

「慎入」帮工贸企业和应急管理部门处理**有限空间作业**（污水池、窨井、储罐、管道等）的合规问题：

- **作业材料核查**：读入审批表、气体检测记录、进入确认表等材料（docx / xlsx / 拍照件），逐条对照当天有效的法规和国家标准，给出“可作业 / 需补证 / 不得作业 / 无法判断”，并指出缺什么、依据哪一条。
- **违法情形认定**：给一段检查发现或事故经过，找出行为发生时有效的条款、对应罚则和相似的处罚案例。
- **法规问答与知识更新**：回答有限空间作业的法规问题，每个说法都附条款原文出处；新规定或人工纠错先成为待确认变更，确认前可以预览哪些已有结论会受影响。

背后是一张带版本的“法规条款—义务—证据—案例”知识图谱（整理自安全生产法、应急管理部 13 号令、GB 46768—2025 等 13 份规范性文件，以及公开的行政处罚文书和事故调查报告）。结论由规则引擎计算，大模型只负责读懂材料、组织回答，所以每个结论都能一步步追到条款原文和材料位置。整套系统可以在一台 12 GB 显存的电脑上离线运行。

> 结论只作材料核查、认定建议和培训辅助。现场能否进入、气体环境判断和应急指挥由专业人员负责，处罚决定由执法机关作出。

## 三种用法

### ① Windows 一键包（普通用户，不用装任何东西）

**电脑要求**

- 64 位 Windows 10 或 11，内存 16 GB 以上，存放的磁盘至少留 35 GB 空间（NTFS 或 exFAT，不要用 FAT32 格式的 U 盘或移动硬盘）。
- 有 8 GB 以上显存的 NVIDIA 显卡时回答比较流畅（12 GB 更好）。没有独立显卡也能用，会自动改用 CPU 计算，但每次回答要等很久。
- 使用时不需要联网。

**下载**：打开本仓库 Releases 页面，在最新版本里下载以下全部文件，放进同一个新建的空文件夹：

| 文件 | 说明 |
|---|---|
| `ShenRu-Windows-x64.zip.001`、`.002`…… | 程序分卷，**每一卷都要下**，缺一卷就无法解压 |
| `ShenRu-merge-and-extract.bat` | 合并分卷并解压（页面上显示为“合并并解压.bat”） |
| `ShenRu-usage-zh.txt` | 详细使用说明 |
| `SHA256SUMS.txt` | 校验值，用来确认文件下载完整（可选） |

**使用**

1. 双击 `ShenRu-merge-and-extract.bat`（合并并解压），等窗口显示 `Done.`（文件较大，需要几分钟）。
2. 打开解压出来的 `ShenRu-Windows-x64` 文件夹，双击 **`启动慎入.bat`**。第一次启动要加载模型，稍等片刻，浏览器会自动打开对话页面（默认地址 `http://127.0.0.1:8910`）。使用期间不要关闭启动时弹出的黑色窗口。
3. 直接用中文提问，或在「作业核查」里上传审批表、气体检测记录等材料。包里带了一套演示材料（文件夹「污水池清淤-0603」）可以先试。
4. 用完双击 **`停止慎入.bat`**，关闭程序和模型。

**常见问题**

- **合并或解压失败**：先确认所有分卷都已下载完、文件名没有被浏览器改成“(1)”之类；可以用 Windows 自带的 `certutil -hashfile 文件名 SHA256` 算出校验值，和 `SHA256SUMS.txt` 对比，不一致的那卷重新下载。也可以用 7-Zip 直接打开 `.001` 解压。提示目标文件夹已存在时，换一个空文件夹重新放好再合并。
- **提示空间不足或单个文件太大**：换到剩余空间 35 GB 以上、NTFS 格式的磁盘（FAT32 不能存放超过 4 GB 的文件）。
- **浏览器没有自动打开**：手动访问 `http://127.0.0.1:8910`。8910 端口被其他程序占用时会自动换一个端口，以黑色窗口里显示的网址为准。
- **提示 11435 端口被占用**：通常是已经启动过一次，先双击 `停止慎入.bat` 再重新启动。
- **回答很慢**：没有 NVIDIA 显卡或显存不足时由 CPU 计算，属于正常现象；上传材料做核查不依赖大模型，速度不受影响。
- **出错时看日志**：程序日志在 `logs\app.log`，模型日志在 `logs\ollama.log`。上传的材料保存在 `materials` 文件夹，核查记录在 `data\shenru.db`。

### ② 从源码运行（开发者）

需要 [uv](https://docs.astral.sh/uv/)（管理 Python 3.12 与依赖）。对话功能还需要 [Ollama](https://ollama.com/) 和本地模型。

```bash
# 1. 安装依赖
uv sync --all-extras --python 3.12

# 2. 构建知识图谱（读 data/seed/ 和随仓库提供的 data/raw/，约 1 分钟）
uv run python -m shenru.build --db data/shenru.db

# 3. 登记 4 套人工构造的演示作业，打印核查结论
uv run python -m shenru.demo --db data/shenru.db

# 4. 准备本地对话模型：下载 qwen3.5:9b，再建一个上下文 24576、温度 0 的别名
ollama pull qwen3.5:9b
printf 'FROM qwen3.5:9b\nPARAMETER num_ctx 24576\nPARAMETER temperature 0\n' > Modelfile.shenru
ollama create shenru-nexent-qwen35:9b-24k -f Modelfile.shenru
```

然后任选一种方式使用：

- **单机版**（浏览器里对话、上传材料，不需要 Nexent、Docker 或 MCP 服务）：

  ```bash
  uv run --extra embed --extra ocr python -m shenru.app --db data/shenru.db --port 8910 --materials data/jobs
  ```

  打开 `http://127.0.0.1:8910`。默认连接本机 Ollama 的 `http://127.0.0.1:11434/v1` 和模型 `shenru-nexent-qwen35:9b-24k`，可用 `--llm-base`、`--model` 换成已有的接口和模型。模型没启动时仍可上传材料核查、查看报告。

- **证据查看端 + MCP 服务**（接入自己的智能体或客户端）：

  ```bash
  uv run python -m shenru.web --db data/shenru.db --port 8900      # 查看端：http://127.0.0.1:8900
  uv run python -m shenru.mcp.server --db data/shenru.db --host 127.0.0.1 --base-port 8901 \
      --viewer-base http://127.0.0.1:8900 --materials data/jobs   # 8901 资产、8902 图谱、8903 决策
  ```

Windows 一键包可以自己构建：在 Windows x64 上准备 Python 3.12、uv 和 Ollama 里的 `qwen3.5:9b-q4_K_M`，运行
`python ops/bundle/build_windows.py --source <源码目录> --out <空输出目录> --ollama-models <Ollama 模型目录> --split-size 1900m`。

运行测试：`uv run --extra dev --extra embed --extra ocr pytest -q`。

复现评测（都在本机离线完成）：

| 评测 | 命令 |
|---|---|
| E1 违法情形认定 | `uv run python -m eval.e1_violation --split 2024-01-01` |
| E2 事故报告结构化 | `uv run python -m eval.e2_incidents` |
| E3 作业材料核查 | `uv run python -m eval.e3_files --n 60` |
| E4 知识更新影响 | `uv run python -m eval.e4_evolution` |

结果写在 `eval/results/`。仓库里的 `eval/results/` 只保留各次正式运行的指标摘要（`*.summary.json`）和汇总文档，逐题明细不随仓库提供。评测设计和完整成绩见 [开发设计文档](docs/开发设计文档.md) 与 [技术详述](docs/技术详述（完整版）.md)。

### ③ 接入 Nexent 智能体平台

「慎入」是为华为 [ModelEngine Nexent](https://github.com/ModelEngine-Group/nexent) 平台设计的智能体：三组 MCP 服务提供检索、计算和回写，5 个 Skill 规定调用顺序。

1. 按 Nexent 官方文档部署 v2.8.5，在 Ollama 里准备 `qwen3.5:9b` 和 `qwen3-embedding:0.6b`。
2. 按上面第②种用法建库并启动 MCP 服务（让 Nexent 容器能访问到：`--host 0.0.0.0`，平台里填 `http://host.docker.internal:8901/sse` 等）。
3. 二选一：
   - **导入配置包**：在 Nexent 智能体管理页导入 [`nexent/export/shenru-final-v13.zip`](nexent/export/)，导入前后的检查见同目录 README；
   - **脚本一键配置**：在仓库外建一个环境文件，写入平台超级管理员的 `NEXENT_SUPER_ADMIN_EMAIL` 和 `NEXENT_SUPER_ADMIN_PASSWORD`，然后运行
     `uv run --extra nexent python ops/nexent/setup.py --env-file <环境文件>`。脚本按顺序配置租户、模型、MCP 服务、Skill、知识库和智能体，可重复执行。
4. 平台知识库要上传两份应急管理部手册 PDF（本仓库不附带，见下文“数据”）。

完整步骤和踩过的坑见 [Nexent 集成记录](docs/nexent-集成记录.md)；我们对 Nexent 工具调用稳健性的补丁和已提交上游的问题见 [补丁说明](docs/nexent-补丁说明.md)、[问题与贡献](docs/nexent-问题与贡献.md)。

## 硬件要求

| 用途 | 建议配置 |
|---|---|
| 只建库、核查、认定、跑 E1–E4 | 任意 64 位电脑，8 GB 内存，约 2 GB 磁盘；不需要显卡 |
| 本地对话（Qwen3.5 9B，Q4 量化约 6.6 GB） | 8 GB 以上显存的 NVIDIA 显卡较流畅（12 GB 更好）、16 GB 以上内存；没有独立显卡会改用 CPU，能跑但回答很慢 |
| 再加 Nexent 平台 | 32 GB 内存，Docker，预留 30 GB 以上磁盘 |

已验证的环境：Windows 11 + 12 GB 显存笔记本、macOS（Apple 芯片）、鲲鹏 920 + openEuler（容器）、昇腾 910B（vLLM-Ascend 推理）。昇腾、鲲鹏、openGauss 等华为平台的适配说明见 `ops/ascend/`、`ops/container/` 和 `docs/reference/`。

## 数据

- `data/seed/`：整理好的法规正文、GB 46768—2025 转写文本、义务库、本体与演示作业。
- `data/raw/`：公开的行政处罚文书（124 件）、事故调查报告（124 份，仅文本）、法规与通报正文。事故报告和处罚文书里的自然人姓名已替换为“姓+某”，身份证号、手机号、个人住址已清除；评测用的事故报告金标做了同样的替换，保证评测可复现。
- 两份应急管理部手册 PDF 不随仓库提供。只有在 Nexent 平台知识库里需要它们：从应急管理部网站（应急厅函〔2020〕299 号附件，<https://www.mem.gov.cn/gk/tzgg/tz/202010/t20201030_371153.shtml>）下载附件《有限空间作业安全指导手册》和《有限空间作业安全4个专题系列折页》，分别放到 `data/raw/regulations/manual-2020-299/att1.pdf` 和 `data/raw/regulations/leaflets-2020-299/att1.pdf`。
- `data/eval/`：自编评测题集与金标。

数据来源、脱敏方式和权利声明见 [DATA_NOTICE.md](DATA_NOTICE.md)。

## 许可证

本项目代码、规则、提示词与自编数据以 [Apache License 2.0](LICENSE) 发布。法规、标准、文书等公开资料的权利归原发布机关，见 [DATA_NOTICE.md](DATA_NOTICE.md)。第三方 Python 依赖、模型与外部组件的许可证见 [第三方依赖与协议](docs/第三方依赖与协议.md)：默认依赖中没有 GPL / AGPL 的 Python 包；`ocr` 等可选依赖的二进制安装包里附带了一些 GPL / LGPL 的第三方库（如 opencv-python 附带的 FFmpeg），详见清单。本仓库不分发模型权重和容器镜像。

## 背景

本项目是华为 ICT 大赛创新赛赛题三（基于 ModelEngine Nexent 打造可进化决策智能体）的参赛作品，赛后整理公开。`docs/` 下保留了开发过程中的设计文档和各项实测报告，其中的成绩与路径以写作时的环境为准。
