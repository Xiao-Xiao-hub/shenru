# 慎入在 ARM64 与 openEuler 上的适配验证

2026 年 11 月 22 日在 Apple M4（16 GiB）上，用 OrbStack 运行官方 openEuler 24.03 LTS SP4 容器。慎入从 13 份规范、124 件行政处罚案例和 124 份事故报告构建图谱，用规则核查作业材料，并通过三组 MCP 服务和本地网页提供结果。普通测试 291 项、OCR 实测 2 项均在断网的 ARM64 容器中通过。

ARM64 与模拟 AMD64 的 E1–E4 评分、逐案例结论全部一致。两边独立构建向量索引后，二十题的前十名顺序全部一致，200 个同位分数中有 64 个精确相等，最大绝对分差为 2.3842×10⁻⁷。宿主机和断网容器内的 MCP 调用均通过。

## 材料、镜像与复现

业务代码取自 `70be8d5`。种子、原始资料和题库使用同一份输入。ARM64 和 AMD64 均构建成功，也实际导出了含两种 Linux 架构的 OCI 归档。Python 为 3.13.4，Python 依赖按仓库的 `uv.lock` 安装。两边使用相同的简体中文字体、同一 BGE 小型中文 ONNX 模型和默认 CPU 推理后端。原始数据、模型、SQLite 数据库和镜像归档不随此分支提交。环境与输入摘要 · 双架构归档

从参赛数据包准备 `data/raw/`，在联网机器构建镜像并准备一次只读模型缓存。下列命令从仓库根目录执行。完整说明含缓存下载、校验、AMD64 对照、逐项比较和停机命令。[容器部署说明](../../ops/container/README.md)

```sh
orb start
export SHENRU_EMBED_CACHE="$HOME/.cache/shenru-embed"
docker buildx build --platform linux/arm64 --build-arg SOURCE_REVISION="$(git rev-parse HEAD)" \
  --load -f ops/container/Dockerfile -t shenru:openeuler .
out="$PWD/eval/results/arm64/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$out"
docker run --rm --platform linux/arm64 --network none \
  -v "$SHENRU_EMBED_CACHE:/models:ro" -v "$out:/app/eval/results" \
  shenru:openeuler python ops/container/verify.py
python3 ops/container/compare.py "$out"
docker compose -f ops/container/compose.yaml up -d --no-build --pull never
uv run --locked python ops/container/probe.py
docker compose -f ops/container/compose.yaml down
orb stop
```

## ARM64 实测与仓库基线

测试容器只有回环网卡。表中耗时从启动评测子进程计至退出，包括读入数据、建库或生成材料。仓库 E1–E4 旧结果没有记录 CPU 架构，E2 还保存了 Mac 工作区的绝对路径。因此下面分别给出仓库历史对照和本次明确指定 `linux/amd64` 的对照。所有对照保留原始结果、顺序、路径和耗时。ARM64 原始输出 · 与仓库逐字段对照

| 项目 | ARM64 结果 | 与仓库既有结果逐项比较 | 耗时 |
|---|---|---|---:|
| 普通测试 | 291 项通过，2 项 OCR 单独选择 | 按本次实际收集的测试数记录 | 28.336 秒 |
| OCR | 2 项通过，含拍照表单和仅含扫描图的 PDF | 拍照件 117 个字段读对 116 个，正确率 99.15% | 19.507 秒 |
| E1 违法情形认定 | 98 件历史案例、26 件测试案例，主方法查准率 0.543、查全率 0.758、F1 0.633 | 1,435 项中 52 个条款编号位置不同，均发生在两个关闭日期筛选的对照配置。调参、各配置的全部数值指标及主方法逐案例结果一致 | 33.424 秒 |
| E2 事故报告结构化 | 14 份开发报告、26 份测试报告，主方法测试集环节 F1 为 0.841 | 2,670 项有 5 处差异，分别是金标路径和 4 个并列频次的环节名称。逐报告结果及所有计数和评分一致 | 27.188 秒 |
| E3 作业材料核查 | 60 套作业、651 份文件、88 个缺陷实例，F1 和决策准确率均为 1.0，解析问题为 0 | 281 项中仅每套材料生成、解析耗时两项不同 | 11.334 秒 |
| E4 知识更新影响 | 60 个作业，7 次更新的选择性重算均与全量重算一致 | 110 项中仅 7 对重算耗时不同。各事件重算数量、结论变化、决策变化和一致性标志均一致 | 3.854 秒 |

E1 按分数排序，同分条款的初始顺序来自 Python 集合。同一 ARM64 镜像、同一案例 `PC.P0001`、同一对照配置，只改变哈希种子，两个版本的 59 号令第 27 条就在第 2、3 位互换，两条的分数同为 0.913。E2 从集合差累计误判类别，按频次取前六名，频次相同时插入顺序会改变展示顺序或入榜名称。本次两个架构均固定 `PYTHONHASHSEED=0`。同分复核

OCR 的十张拍照表单识别耗时 16.098 秒，进程峰值 RSS 为 364.75 MiB。唯一错字在危险因素栏，“缺氧窒息”读成“缺氧室息”。正确字段数和唯一错读的字段、文字均与 Windows 11 / Intel i9-13900HX 的既有实测相同。扫描 PDF 独立小样的三个字段也全部正确。[Intel OCR 对照记录](../作业材料解析.md) · OCR 原始记录

## 跨架构评测与向量检索

两种容器各自从相同输入建库，再用同一 Python 版本、依赖锁和哈希种子重跑评测。AMD64 由本机模拟，适用于比对输出。每个 JSON 字段均按类型和值比较，列表按位置比较。两种架构的逐字段、逐题差异 · AMD64 原始结果

| 项目 | 比较项 | 差异项 | 差异内容 |
|---|---:|---:|---|
| E1 | 1,435 | 0 | 全部字段相同 |
| E2 | 2,670 | 0 | 全部字段相同 |
| E3 | 281 | 2 | 仅耗时不同，全部评分及逐条作业结果相同 |
| E4 | 110 | 14 | 仅耗时不同，全部评分及逐条作业结果相同 |

向量检索使用题库 D001–D020 的原始题面。两边分别对图谱中的 112 个义务和 2,198 个条款重新生成索引，再对每题按余弦相似度排序。同分按节点编号排序。两份图谱的有序节点编号与文本摘要相同，镜像初始均无向量缓存表。原始记录保留前十名的节点编号和浮点分数。语料与初始状态核对

| 二十题检索对照 | 实测 |
|---|---:|
| 首位节点一致 | 20/20 题 |
| 前十名节点集合一致 | 20/20 题 |
| 前十名顺序完全一致 | 20/20 题 |
| 同位节点 | 200/200 个位置 |
| 两边前十名共有节点，按题合计 | 200/200 个 |
| 共有节点的原始分数精确相等 | 64/200 个 |
| 共有节点最大绝对分差 | 2.38418579e-07 |

同一模型文件与同一题面在 CPU 推理阶段已经出现差异。单独编码 D001，两边的 512 个输出分量中有 19 个精确相等，最大分量绝对差为 1.15484e-07。这说明在计算相似度、排序之前，两边的推理输出已有微小差别。本次未将差异进一步定位到某个 ONNX 算子或 CPU 指令。从空向量表到二十题查询结束，ARM64 用时 69.992 秒，模拟 AMD64 用时 114.177 秒。AMD64 冷索引在采用 Rosetta 的独立断网容器中执行。E1–E4 使用同一镜像，在备用模拟路径上执行。ARM64 前十名与得分 · AMD64 前十名与得分 · D001 单题编码复核

为区分文档编码与查询计算的影响，还让两个架构读取同一份含 2,310 条向量的 SQLite 快照。此轮仅重新编码查询并计算相似度，二十题前十名的顺序全部相同，共有节点最大绝对分差为 3.57628e-07。此外，Rosetta 下按原始批大小重新编码首批 64 个义务节点，与 ARM64 已存文档向量的最大分量绝对差为 1.49012e-07。固定索引的逐题对照 · 首批文档重编码

## 服务、内存与镜像大小

宿主机依次连接三个 SSE 端点完成 MCP 握手并列出工具。在 8902 端口，以“监护人员可以进入有限空间参与作业吗”为题，传入 `queries=["监护人员不得进入有限空间参与作业"]`，返回内容含 GB 46768—2025 第 6.3.1、6.3.4 条及 13 号令第 15 条等依据。在 8903 端口，`job_check("DEMO-SEWAGE-GAS")` 对硫化氢超限演示作业返回“不得作业”。8900 查看端首页返回 HTTP 200，并含“慎入”标题。宿主机请求与回执

宿主机联调使用映射到 `127.0.0.1` 的普通桥接网络。另起一个 `--network none` 容器，在仅有 `lo` 的环境中启动同一组服务，挂载同一图谱与模型，使用回环客户端复核四个端口，所得回执与宿主机联调逐字段相同。本机 Docker 29 在 `internal: true` 桥接网络上没有实际发布端口，故保留了两次独立验证。断网启动与检索模式 · 断网容器回执

| 测量对象 | 实测值 | 口径 |
|---|---:|---|
| ARM64 / AMD64 镜像 | 1,406,106,242 / 1,493,540,276 字节 | Docker 镜像检查接口报告的大小，另挂载约 91 MiB 的向量缓存 |
| ARM64 断网验证容器 | 1,632,071,680 字节 | 普通测试至二十题检索全过程的 cgroup 峰值，含缓存 |
| MCP 服务 | 1,660,035,072 字节 | 三组服务共用进程，首次向量建索引并完成宿主机调用后的 cgroup 峰值 |
| 离线查看端 | 40,120,320 字节 | 同轮宿主机访问后的 cgroup 峰值 |

宿主机联调后，`docker stats --no-stream` 采样为 MCP 1.528 GiB，查看端 33.2 MiB。采样值、cgroup 峰值和 OCR 进程 RSS 的统计范围不同。本机还同时运行了模拟架构任务，单次耗时仅用于复核。服务内存采样 · ARM64 环境与耗时

## Nexent v2.8.5 镜像

逐个读取发布标签的 OCI 清单，按操作系统与 CPU 架构核对。主程序、数据处理、网页、MCP 和默认部署依赖均列出 Linux ARM64。可选监控环境的 Quay MinIO 标签返回 HTTP 401，无法从该仓库证实其架构。以下是清单核验，本机未启动整套 Nexent。[官方镜像变量](https://github.com/ModelEngine-Group/nexent/blob/v2.8.5/deploy/env/image-source.general.env) · [各部署组合](https://github.com/ModelEngine-Group/nexent/tree/v2.8.5/deploy/docker/compose) · 实查标签、平台与摘要

| 用途 | 镜像标签 | linux/arm64 | linux/amd64 |
|---|---|---|---|
| 平台 | `nexent/nexent:v2.8.5` | 有 | 有 |
| 平台 | `nexent/nexent-data-process:v2.8.5` | 有 | 有 |
| 平台 | `nexent/nexent-web:v2.8.5` | 有 | 有 |
| 平台 | `nexent/nexent-mcp:v2.8.5` | 有 | 有 |
| 沙箱或终端 | `nexent/nexent-sandbox:v2.8.5` | 有 | 有 |
| 沙箱或终端 | `nexent/nexent-ubuntu-terminal:v2.8.5` | 有 | 有 |
| 基础依赖 | `docker.elastic.co/elasticsearch/elasticsearch:8.17.4` | 有 | 有 |
| 基础依赖 | `postgres:15-alpine` | 有 | 有 |
| 基础依赖 | `redis:alpine` | 有 | 有 |
| 基础依赖 | `nexent/minio:RELEASE.2023-12-20T01-00-02Z` | 有 | 有 |
| 基础依赖 | `nginx:alpine` | 有 | 有 |
| Supabase | `kong:2.8.1` | 有 | 有 |
| Supabase | `supabase/gotrue:v2.170.0` | 有 | 有 |
| Supabase | `supabase/postgres:15.8.1.060` | 有 | 有 |
| 开发配置 | `nexent/nexent-data-process:latest` | 有 | 有 |
| 可选监控 | `otel/opentelemetry-collector-contrib:0.151.0` | 有 | 有 |
| 可选监控 | `arizephoenix/phoenix:15` | 有 | 有 |
| 可选监控 | `grafana/tempo:2.10.5` | 有 | 有 |
| 可选监控 | `grafana/grafana:12.4` | 有 | 有 |
| 可选监控 | `openzipkin/zipkin:latest` | 有 | 有 |
| 可选监控 | `langfuse/langfuse-worker:3` | 有 | 有 |
| 可选监控 | `langfuse/langfuse:3` | 有 | 有 |
| 可选监控 | `clickhouse/clickhouse-server:26.3-alpine` | 有 | 有 |
| 可选监控 | `quay.io/minio/minio:RELEASE.2023-12-20T01-00-02Z` | 未核实（401） | 未核实（401） |
| 独立 CAS 模拟示例 | `nexent/cas-mock:latest` | 未核实（404） | 未核实（404） |

CAS 示例的 Compose 另提供本地源码构建入口。监控组合还复用 Redis 与 PostgreSQL 的上述标签。对 `latest`、`alpine` 等可变标签，表内结论对应记录时间和清单摘要。复核任一标签可执行 `docker buildx imagetools inspect <镜像:标签>`。[CAS 示例部署文件](https://github.com/ModelEngine-Group/nexent/blob/v2.8.5/deploy/cas-mock/docker-compose.yml)

## 适配改动与验证边界

- 首次 `orb start` 停在创建虚拟机，macOS 显示 Rosetta 安装窗口。临时关闭该选项后，ARM64 原生运行，AMD64 通过备用模拟完成构建和 E1–E4。首次 AMD64 冷索引在约 42 分钟后随 OrbStack 停机被中断，虚拟机日志记录了停机请求，未记录是谁发起。随后确认本机 Rosetta 已可用，恢复默认配置，在新断网容器中从空索引重跑二十题。两套镜像都使用官方 openEuler 基础镜像。首次索引停机日志 · [OrbStack 的 Rosetta 设置](https://docs.orbstack.dev/settings#use-rosetta-to-run-intel-code)
- 构建阶段的 `shenru.demo` 依赖评测包中的材料生成器。调整复制顺序，并将 E2 的开发集编号文件及 Nexent 配置脚本计算摘要所需的原提示词一同装入镜像。
- 唯一一处容器目录外的代码改动在 `ops/nexent/setup.py`。Git 工作区继续通过 `git rev-parse HEAD` 记录提交号。容器和分发压缩包没有 Git 元数据时，读取构建传入的 `SHENRU_SOURCE_REVISION`，缺省记录为空。此处只影响运行环境回执。业务逻辑、题库、评分脚本及阈值均保持原样。[配置脚本](../../ops/nexent/setup.py)
- 本轮验证的是 Apple M4 上的 ARM64 Linux 容器。尚未在鲲鹏处理器或运行 openEuler 内核的物理服务器上测量性能。Nexent 部分只检查了镜像清单。整个平台启动、运行时兼容性和压力测试仍待验证。
