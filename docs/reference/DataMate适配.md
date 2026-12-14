# DataMate 适配实测

2026 年 11 月 22 日，在 16 GiB 内存的 Apple M4 上，DataMate 已完成法规入库、图谱抽取、图片预处理和自定义算子清洗。建议保留两项用途：用 GRAPH 给审阅人补充候选关系，用领域算子给 DataMate 数据集生成带出处和有效期的条款。作品继续使用已确认的 112 条义务做核查。拍照件预处理和通用切片的结果不足以支持改动现有流程。

## 部署与资源

采用 OrbStack 原生 `linux/arm64`，按官方 Docker Compose 部署。上游最近发布标签为 `v1.0.2`，本次采用 11 月 11 日的主线提交 `62dc7c9` 和官方 `latest` 镜像。容器内的 GRAPH 策略文件与该提交的 SHA-256 一致，LightRAG 为 `v1.4.10`。五个镜像均核实为 arm64，完整镜像摘要见实测记录。[官方部署说明](https://github.com/ModelEngine-Group/DataMate/blob/62dc7c9ce427ea65c2fe190432df242ec5de0e10/README.md) · 部署记录

官方 README 列出了运行依赖，未给整套 Compose 的内存下限。官方 Helm 配置给 Ray 头节点的内存请求为 2G、上限为 16G，工作节点的配置上限更高；这些是配额，不能相加当作常驻占用。本机 Docker 引擎可用 7.816 GiB，按任务分阶段启动服务。GRAPH 使用 LightRAG 的本地文件存储。未启动前端、独立 Milvus 及其 etcd/MinIO、Redis、Data Juicer、Deer Flow、Label Studio、MinerU 和 Kubernetes 集群。官方 MinerU Compose 配置要求昇腾 NPU 设备，本机没有该设备。[Compose 配置](https://github.com/ModelEngine-Group/DataMate/blob/62dc7c9ce427ea65c2fe190432df242ec5de0e10/deployment/docker/datamate/docker-compose.yml) · [Helm 资源配置](https://github.com/ModelEngine-Group/DataMate/blob/62dc7c9ce427ea65c2fe190432df242ec5de0e10/deployment/helm/datamate/values.yaml)

| 服务（镜像前缀均为 ghcr.io/modelengine-group/） | 用途 | 五服务运行时内存抽样 |
|---|---|---:|
| datamate-database | 保存数据集、模型配置和知识库登记 | 46.49 MiB |
| datamate-gateway | 提供 8080 端口，使用与 Nexent 相同的入口 | 540.80 MiB |
| datamate-backend | 数据集和文件上传 | 659.30 MiB |
| datamate-backend-python | 建图、检索、文件解析和清洗任务管理 | 456.80 MiB |
| datamate-runtime | 执行图片算子和法规切分算子 | 72.55 MiB |

从无 DataMate 镜像开始，拉取并启动前四个容器耗时 **82 秒**，单独增加执行器耗时 **145 秒**，计时截止于 Compose 返回。四服务空闲抽样约 1.30 GiB，建图时约 1.63 GiB，五服务抽样合计约 1.73 GiB。这些读数来自 `docker stats`，不含宿主机 OCR 和向量模型，也不代表峰值。测量结束执行了不带 `-v` 的 `docker compose down`，保留数据卷，随后停止 OrbStack 和本机模型接口。

## 拍照件与 E3 核查

在本机的 `eval/` 和 `data/` 中未找到 E3 留存的 JPG。按原 E3 生成方法选取一个合规包和前九个单缺陷包，共生成 109 张 JPG。两组读取同一批图像字节；审批表、气体检测记录、进入确认表均只给核查器照片，其余材料按 E3 使用。预处理在官方 arm64 执行器内依次调用透视校正、去阴影和去噪，使用算子默认值，再交给作品的 RapidOCR 1.4.4。模拟图片使用黑体字体 `STHeiti Medium.ttc`，重复的相同图片按字节缓存 OCR 结果。

字段正确率仅比较三类拍照表单：从对应电子原件解析出非空参考字段，单独解析图片后按字段路径和值精确比对，缺失计错。总结论与缺陷检出则使用完整材料包和原 E3 的义务级评分。加重组在前四套中各选一张照片施加透视、渐变阴影、模糊和 JPEG 压缩，配对时只处理这四张，其余材料完全相同。两组均为程序模拟。

| 输入与处理 | 正确字段 / 参考字段 | 字段正确率 | 总结论正确 | 缺陷查准 P | 缺陷查全 R |
|---|---:|---:|---:|---:|---:|
| 常规照片，原流程 | 1159 / 1169 | 99.14% | 10 / 10 | 1.0000 | 1.0000 |
| 常规照片，全部预处理 | 310 / 1169 | 26.52% | 1 / 10 | 0.0588 | 0.8667 |
| 加重模拟，原流程 | 429 / 459 | 93.46% | 3 / 4 | 0.2222 | 1.0000 |
| 加重模拟，仅劣化图预处理 | 449 / 459 | 97.82% | 3 / 4 | 0.3200 | 1.0000 |

加重组四张图片分别挽回 12、0、0、8 个字段，合计 **20 个**，没有新增字段错误。四套的总结论均未翻转。常规组 109 张图的输出尺寸全部发生变化。例如第一套审批表首页从 1814 × 1136 变为 1681 × 818。透视算子以最大外轮廓拟合纸面，生成件上突出的表格边框会成为裁剪边界；现有 OCR 又依靠表格上方的标题识别材料。这与误报大量增加相符。该试验只测了三个算子的串联效果，保留为独立实验脚本。逐套结论、字段错误和图像尺寸 · [图片算子入口](../../ops/datamate/image_operators.py)

## 文档版面与条款切片

选用 GB 46768—2025、应急管理部令第 13 号和北京市地方标准 DB11/T 852—2019。本机原始法规目录保存的是 Markdown 转写。另从资料清单登记的政府地址取回国标和地方标准原版 PDF，两份 SHA-256 均与清单一致。将五份输入分别交给容器内 DataMate 的 `load_and_split`，PDF 走 PyPDFLoader，Markdown 走 UnstructuredMarkdownLoader，再用默认的 500 字符、50 字符重叠切片。这次 PDF 比较覆盖实际页面文本读取与切片，未运行 MinerU 视觉模型。[国标原件](https://shxca.miit.gov.cn/cms_files/filemanager/514437242/attach/20264/84bd67eea06641599420589a27dc1764.pdf) · [地方标准原件](https://yjglj.beijing.gov.cn/attach/0/142dabe3c7864ee8a3cb6a240b8a1a05.pdf) · [DataMate 文档处理入口](https://github.com/ModelEngine-Group/DataMate/blob/62dc7c9ce427ea65c2fe190432df242ec5de0e10/runtime/datamate-python/app/module/rag/infra/document/processor.py)

以作品解析出的有正文的叶子条、款、项为分母。国标与部令使用入图所用的种子正文；地方标准没有已入图的基准，取转写件正文用同一个国标解析器生成参照。去除空白、统一全半角，允许有无本条编号。一整片恰好等于完整条文才计为起止一致；单片容纳完整正文另计。

| 文件 | DataMate 片数 | 起止一致 / 叶子条款 | 单片含完整条文 |
|---|---:|---:|---:|
| 国标 PDF | 30 | 0 / 108（0%） | 105 / 108 |
| 国标 Markdown | 39 | 0 / 108（0%） | 105 / 108 |
| 13 号令 Markdown | 16 | 0 / 38（0%） | 38 / 38 |
| 地方标准 PDF | 54 | 0 / 161（0%） | 158 / 161 |
| 地方标准 Markdown | 78 | 0 / 161（0%） | 158 / 161 |

国标 4.5.2 的 a–g 在两种输入上都是 **0/7** 独立成片。把下级数字列项也算入正文，a、b、c、d、f 可在单片中完整读到，e、g 各自无法在一片中读全。附录 C 表 C.1 的 **20/20** 种气体都保留了名称、质量浓度与换算值的顺序；PDF 的第 24 片包含全部 20 行。它们是文本，业务规则仍使用原有两张各 20 项的具名阈值表。通用切片适合检索一段上下文，正式引用继续使用作品的条款锚点。切片原文、逐条边界与表格核对

## GRAPH 候选关系与 E6

先上传国标和 13 号令的转写文本，单独建图。DataMate 的 GRAPH 文件处理器把整文交给 LightRAG，库内实际分为 10 和 4 个块。两份文件均完成后冻结 GraphML，共 **252 个实体、343 条关系**。快照固定后才加入地方标准进行检索，地方标准的关系未参与 E6。开发对照采用 `deepseek-flash`，向量使用本机 512 维 `BAAI/bge-small-zh-v1.5`。抽取输入为法规，义务清单在导出后才用于计数。实体与关系导出 · [DataMate 的 GRAPH 实现](https://github.com/ModelEngine-Group/DataMate/blob/62dc7c9ce427ea65c2fe190432df242ec5de0e10/runtime/datamate-python/app/module/rag/service/strategy/graph_strategy.py)

本次由整理者逐边阅读关系端点、描述和来源，按能否提示同一文件中某条已确认义务的具体动作、条件、阈值或必填栏目对齐。同一义务获多条边支持只计一次，同条款下不同义务分别计。这是**候选召回**，单边可能只覆盖一项要求的一部分。同主题的术语定义、标准引用和单纯的章节归属不计。对齐标签没有经过第二位领域专家复核。

| 文件或口径 | 命中 / 总数 | 比例 |
|---|---:|---:|
| 国标已确认义务 | 72 / 90 | 80.00% |
| 13 号令已确认义务 | 19 / 22 | 86.36% |
| 两份文件合计 | **91 / 112** | **81.25%** |
| 至少对齐一条义务的关系 | 182 / 343 | 53.06% |
| 作为义务候选多报的关系 | 161 / 343 | 46.94% |

**规则究竟漏了什么？** 按原 E6 精确条款号口径，GRAPH 命中了规则没有单列的 19 条义务，均来自国标。例如第 171 号关系给出了照明电压的三个限值，第 205 号给出了完工时确认解除隔离的要求。回查规则候选的原文和来源后，18 条已经并入父条款，剩下的 5.10.2 已拆为两个子项。本次在 112 条参照义务中，确认由 GRAPH 新发现、而规则候选完全未覆盖其条文的数量为 **0**。增益体现在将已收录条文中的具体要求单独提示给审阅人。逐义务映射及对应规则候选

多报的 161 条里包含真实的发布机关、监管职责、附录归属，也包含需要纠正的泛化。例如第 13 号关系把佩戴安全带写成通用要求，国标 5.12.2 对场景设有前提。另有 21 条参照义务未对齐，包括部令对高风险作业审批人资格的要求。建议只将关系作为人工复核队列的补充来源，通过确认后才能进入作品图谱。固定快照的对齐标签

## 检索接口与 Nexent 配置

用同一 GRAPH 库接收第三份法规后，三份文件状态均为 `PROCESSED`，国标、部令、地方标准分别有 10、4、19 个 LightRAG 块。按原顺序读取 E5 第二开发集的前十行，每次只向本机网关提交 `question`。阈值取 0.2，`topK` 取 3，关闭重排。首次探测时 DeepSeek 对 LightRAG 关键词请求的 `json_schema` 返回 400，网关返回 500。在实验用本机模型接口中，将该请求转为 JSON 对象模式，并用原 schema 校验返回值，再进行以下十次查询。建图结果沿用之前的快照。

| 题面序号 | HTTP 成功且正文非空 | 每题外层结果数 | 上下文内片段数 | 耗时 |
|---|---:|---:|---:|---:|
| 1–9 | 9 / 9 | 1 | 各 20 | 0.798–1.053 秒 |
| 10 | 1 / 1 | 1 | 17 | 1.015 秒 |
| 合计 | **10 / 10** | 共 10 | 共 197 | 中位 0.901 秒 |

请求和返回外壳与 Nexent 的客户端相容。列表入口为 `POST /api/knowledge-base/list`，请求的 `page`、`size` 对应分页；返回 `data.content[].id` 和 `name`。检索使用 `POST /api/knowledge-base/retrieve`，返回 `code="0"` 和结果数组。每项含 `id`、`knowledgeBaseId`、`knowledgeBaseName`、`score` 和 `entity`。本次每题都返回一个聚合对象，外层得分均为 1.0。其 `entity.text` 包含实体、关系和法规片段，`entity.metadata` 是序列化为字符串的 JSON，含 `entity_count`、`relationship_count`、`chunk_count` 和 `reference_files`。这里的成功率只衡量接口有无返回正文，没有读取标准答案或计算 E5 问答得分。十次请求及完整原始响应

| Nexent 工具文档参数 | 实际传递与本次值 |
|---|---|
| `server_url`、`verify_ssl` | 连接设置。本机实验使用 HTTP 网关；在 Windows 上填写后端可达的局域网地址。校验证书的开关仅对 HTTPS 生效。 |
| `query` | 工具执行时的题面，作为 HTTP 请求的 `query`。 |
| `index_names`、`kb_page`、`kb_page_size` | 页面按库名选择，后台保存库 ID。SDK 的 `forward` 对每个所选 ID 单独检索；空列表会返回未选库提示。分页属于列库流程，客户端从第 1 页起按 `size` 默认 20 遍历。 |
| `top_k`、`threshold` | SDK 发送 `topK: 3`、`threshold: 0.2`、`knowledgeBaseIds: [库ID]`。GRAPH 策略将 top-k 传给 LightRAG，返回一整份上下文；该版本的 GRAPH 实现未用传入的阈值过滤这些片段。 |
| `enable_rerank`、`rerank_model` | Nexent 侧的重排配置；SDK 构造器使用 `rerank` 和模型适配器。本次关闭，DataMate 请求体只含上述四个检索字段。 |

**Windows 接入步骤**

1. 在提供 DataMate 的主机上启动网关、数据库、后台服务和建库时使用的模型接口。记下 Nexent 后端可达的地址，如 `http://<Mac局域网地址>:8080`。Windows 和 DataMate 分居两机时，`localhost` 指向 Windows 自身。
2. 在 Nexent 的 DataMate 外部知识库连接中设置服务地址并测试连接。当前上游的连接测试读取租户配置 `DATAMATE_URL`，并检查 `MODEL_ENGINE_ENABLED=true`。同步或选择库名 `Shenru_66a416a039`；本次保留卷中的 ID 是 `c03cdada-7344-409f-97ce-c84de906054e`。重新建库后从列表读取新 ID。
3. 在智能体的工具配置 → 高级设置中启用 `datamate_search`，勾选该库。填写同一 `server_url`，设置 `top_k=3`、`threshold=0.2`，关闭重排。使用受信任的 HTTPS 服务时打开 `verify_ssl`。若手工填写 SDK 的 `index_names`，传库 ID 列表。
4. 在工具中输入任一题面，核对搜索正文。当前 SDK 的入口只把 `query` 作为调用参数，其余随工具配置进入。GRAPH 返回的元数据缺少 `file_name`、`original_file_id`、`absolute_directory_path`，工具按这些字段取标题、文件名并拼接下载链接；它还从 `entity.score` 读分数，而实测分数在外层。因此可检索正文，但下载链接、卡片标题和显示分数不能据此验收。Windows 端留待实际联调。

以上核对采用 Nexent 提交 `4b98b6c` 的工具文档和实现，Windows 端应对照其实际安装版本。[工具文档](https://github.com/ModelEngine-Group/nexent/blob/4b98b6cde11c895e4f982857417476d802bc2bd0/doc/docs/zh/user-guide/local-tools/search-tools.md) · [工具实现](https://github.com/ModelEngine-Group/nexent/blob/4b98b6cde11c895e4f982857417476d802bc2bd0/sdk/nexent/core/tools/datamate_search_tool.py) · [HTTP 客户端](https://github.com/ModelEngine-Group/nexent/blob/4b98b6cde11c895e4f982857417476d802bc2bd0/sdk/nexent/datamate/datamate_client.py) · [外部库连接实现](https://github.com/ModelEngine-Group/nexent/blob/4b98b6cde11c895e4f982857417476d802bc2bd0/backend/management/services/knowledge_base/providers/datamate.py)

## 本地领域算子

`RegulationClauseMapper` 复用作品的 `normparse.py` 和文件登记信息。给每个条款输出文档版本锚点、父编号、种类、原文、标题、生效日和失效日。无登记的文件会报错，防止把未知版本套用到某部法规。打包时从当前仓库读入解析器和许可证，运行时无需模型。

在本机 DataMate 算子市场注册后，通过清洗接口创建了独立目标数据集。平台报告 3/3 个文件均成功。读回产物并核对了锚点唯一性、父引用和日期。国标 158 个节点，生效日 2026-05-01；部令 63 个节点，生效日 2024-01-01；地方标准 226 个节点，文件清单登记生效日 2020-04-01。三份在本次登记中的失效日均为空。国标 4.5.2 下的七个直接子项可单独引用。这些计数包含章、条、款、项等各层级，故大于上文切片表的叶子分母。清洗任务和输出校验 · [领域算子示例格式](https://github.com/ModelEngine-Group/domain-specific-operators/tree/d48def68a37e3b9fdef41d057f6f928146d71018/skill_review_operator)

## 复现与离线模型

在隔离工作树根目录执行下列命令。示例中的 `DM_SRC` 指向已取到指定提交的官方 DataMate 仓库，`RAW` 指向有 `manifest.jsonl` 的法规目录，`GB_PDF`、`DB_PDF` 指向与清单摘要一致的两份 PDF。输出落在新建的实验目录。首次 Linux 镜像下载应选 `linux/arm64`，离线可在联网机用官方 `make download` 选择平台并导出镜像，再在目标机 `docker load`。保留与实验记录相同的镜像摘要、模型权重和 Python 依赖缓存。

```sh
orb start
export REGISTRY=ghcr.io/modelengine-group/ DOCKER_DEFAULT_PLATFORM=linux/arm64
# 由本机环境提供 DB_PASSWORD、JWT_SECRET。保留卷重启时使用与现有数据库一致的口令。
DM_COMPOSE="$DM_SRC/deployment/docker/datamate/docker-compose.yml"
docker compose -p ict-datamate -f "$DM_COMPOSE" up -d datamate-database datamate-backend datamate-backend-python datamate-gateway
docker compose -p ict-datamate -f "$DM_COMPOSE" up -d datamate-runtime
uv sync --frozen --extra dev --extra ocr --extra embed
uv pip install --python .venv/bin/python tiktoken jsonschema
OUT=$(mktemp -d)
export PYTHONPATH=. SHENRU_FORM_FONT='/System/Library/Fonts/STHeiti Medium.ttc'
.venv/bin/python ops/datamate/photos.py "$OUT/photos.json"
.venv/bin/python ops/datamate/documents.py "$RAW" "$OUT/documents.json" --gb-pdf "$GB_PDF" --db-pdf "$DB_PDF"
.venv/bin/python ops/datamate/package_operator.py "$OUT" "$RAW/manifest.jsonl"
```

使用 `$OUT/regulation_clauses.tar` 在本地算子市场上传、解析、创建，再选择法规数据集作输入、另建输出数据集并执行清洗。实验中通过同一套 HTTP 接口完成；若使用网页操作，可按需启动官方前端。若要恢复本次保留的实验卷而没有首次生成的临时数据库口令，可先只起 `datamate-database`，用容器本地的 `psql -U postgres -d datamate` 及交互命令 `\password postgres` 设置与新部署环境一致的口令，再启动其余服务。本次镜像的本地 Unix 套接字认证实测为 `trust`。

**运行时可换成本地模型（离线）。** 将支持 OpenAI 兼容聊天接口和 LightRAG 关键词 JSON 输出的本地模型部署在内网。向量接口使用已缓存的 `BAAI/bge-small-zh-v1.5`（512 维）；示例模型服务默认只开放向量接口，显式使用 `local_files_only=True`。首次离线前备好 FastEmbed 权重、ONNX 文件和 tiktoken 分词器缓存，DataMate 容器也需保留其分词器缓存。OrbStack 容器经 `host.docker.internal` 访问宿主模型。若改用不同的向量模型，另建知识库并重新索引全部文件。

1. 在宿主运行 `.venv/bin/python ops/datamate/model_endpoint.py`，本地向量模型地址为 `http://host.docker.internal:18741/v1`。在 DataMate 模型管理中分别添加 `EMBEDDING` 与 `CHAT`，填写各自可达的地址和实际模型名，记录模型配置 ID。只有开发对照使用 `--development-chat`，其上游固定为 `https://api.deepseek.com/v1` 的 `deepseek-flash`，凭据仅从进程环境读取。DataMate 中保存的是回环转接地址和占位值。
2. 创建类型为 `GRAPH` 的新库，`embeddingModel`、`chatModel` 分别填写上一步的**配置 ID**。下列命令会建立模型登记、上传三份法规并先处理国标和部令，其中 `LOCAL_CHAT_MODEL` 与 `LOCAL_CHAT_URL` 填本地实际配置，示例入口适用于不要求认证的本地服务。已验证的本次建图使用在线 Flash 和本地向量；全离线聊天模型的质量需单独复测。
3. 待两份处理完成后冻结图谱，再加入地方标准进行检索。新一轮抽取得到的关系序号可能变化，应重新做义务映射。仓库的对齐标签带快照摘要，只适用于此次导出。

```sh
.venv/bin/python ops/datamate/prepare_kb.py "$RAW" "$OUT/state.json" --chat "$LOCAL_CHAT_MODEL" --chat-url "$LOCAL_CHAT_URL"
.venv/bin/python ops/datamate/freeze_graph.py "$OUT/state.json" "$OUT/two-docs.graphml"
.venv/bin/python ops/datamate/graph.py "$OUT/two-docs.graphml" "$OUT"
KB_NAME=$(.venv/bin/python -c 'import json,sys;print(json.load(open(sys.argv[1]))["name"])' "$OUT/state.json")
.venv/bin/python ops/datamate/retrieve.py "$KB_NAME" "$OUT/retrieval.json"
docker compose -p ict-datamate -f "$DM_COMPOSE" down
orb stop
```

## 协议与验证

DataMate、LightRAG、Nexent 及官方领域算子示例采用 MIT。自定义包附带本作品的 Apache-2.0 许可证。MinerU 的条款为 Apache 2.0 加附加条款，其中含商业许可门槛和对外在线服务署名义务；本次未调用或分发 MinerU。模型权重分别按其自身许可准备。[DataMate](https://github.com/ModelEngine-Group/DataMate/blob/62dc7c9ce427ea65c2fe190432df242ec5de0e10/LICENSE) · [LightRAG](https://github.com/HKUDS/LightRAG/blob/main/LICENSE) · [Nexent](https://github.com/ModelEngine-Group/nexent/blob/4b98b6cde11c895e4f982857417476d802bc2bd0/LICENSE) · [领域算子示例](https://github.com/ModelEngine-Group/domain-specific-operators/blob/d48def68a37e3b9fdef41d057f6f928146d71018/LICENSE) · [MinerU 条款](https://github.com/opendatalab/MinerU/blob/master/LICENSE.md)

在本次工作树运行项目默认测试，**291 项通过**；单独启用 OCR 标记，**2 项通过**。两组均出现同一条来自 Starlette 测试客户端的弃用提示。实验脚本和结果独立存放，作品的默认拍照件流程、权威图谱和题库均沿用原版本。
