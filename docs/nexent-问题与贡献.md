# Nexent 集成问题与贡献候选

> **状态与提交更新说明**：第 1～17 节整理于 **2026-11-17～11-21**（其中第 2 节为运行协议说明，其余 16 项为平台问题），后续批量评测（11-22）与整机阻断外网实测（11-24）新增第 18、19 两项，合计 **18 项平台问题**（与《开发设计文档》1.4.4 节表格逐行对应）。**2026-11-22 已向官方仓库 `ModelEngine-Group/nexent` 提交贡献**：工具调用补丁为合并请求 [#4386](https://github.com/ModelEngine-Group/nexent/pull/4386)（关联问题 #4385，35 项新增单测见 `nexent/patches/evidence/`）；另提交 4 个问题单并在最新 `develop` 分支逐项复核，保留仍存在的 **#4387**（对应第 4 节）与 **#4390**（对应第 12 节），撤回已被官方修复或影响极小的 2 项，留档见 `nexent/upstream/submitted/`。

本记录针对本机 v2.8.5。初始整理时未改动运行中的 Nexent 产品源码；现象中的真实返回与静态源码推断分别标注。

## 1. 读取全局模型配置不能原样写回

- 现象：`GET /config/load_config` 的模型名字段是 `name`，`POST /config/save_config` 的 `SingleModelConfig` 却要求 `modelName`；直接往返返回 HTTP 422。应用图标同样从嵌套 `app.icon.type` 读出，但要以 `app.iconType` 写入。
- 复现：在已配置模型的租户读取配置，保持内容不变提交到保存接口。
- 位置：`backend/management/services/configuration/tenant/service.py` 的 `build_model_config`、`build_app_config`，以及 `backend/consts/model.py` 的 `SingleModelConfig`、`AppConfig`。
- 影响：自动化集成无法把读取结果直接当保存格式，容易遗漏默认模型或收到大量字段缺失错误。
- 本项目处理：配置脚本显式转换字段，保留其他模型槽位。
- 建议：提供对称的读写 DTO，或在请求模型中添加兼容别名；OpenAPI 加完整往返示例和契约测试。

## 2. 运行时协议与函数调用模型测试不能直接对应

- 现象：Agent 实际运行时构造 `CoreAgent(CodeAgent)`；Agent 配置没有可选的 `ToolCallingAgent`。平台要求 `<code>...</code>` 与 `<final_answer>...</final_answer>`，普通 Markdown Python 代码块只是展示内容。
- 复现：查看 Agent 保存 schema 和 `NexentAgent` 的构造路径，再对照模型选型报告使用的原生 `tool_calls` 或旧 `end_code` 协议。
- 位置：`sdk/nexent/core/agents/nexent_agent.py`、`core_agent.py`、`output_protocol.py`、`sdk/nexent/core/prompts/zh/agent/agent_manager.yaml`。
- 影响：原生函数调用准确率高，不代表在平台内可执行；旧格式样例会造成错误判断。
- 本项目处理：以真实 `/agent/run` 轨迹为验收，不使用原生模型测试代替。
- 建议：文档明确各版本实际协议；提供小模型协议自检，或增加经过验证的函数调用运行模式。

## 3. 自定义 Ollama 模型的关闭思考参数被能力目录过滤

- 现象：本地模型别名无内置能力匹配时，顶层 `extra_params.reasoning_effort=none` 在模型回读中消失。API 返回的能力建议是 `match_kind=none`。
- 复现：添加未知名称的 OpenAI 兼容模型，设置上述参数，调用 `/model/list` 并检查 `extra_params`；随后检查最终推理请求。
- 位置：`backend/management/services/model/reasoning.py:normalize_reasoning_params`、`backend/agents/create_agent_info.py:_build_extra_body`、`backend/management/services/model/run_controls.py`。
- 影响：用户以为已关闭思考，但真实模型可能仍生成推理内容，增加延迟和输出预算消耗。
- 本项目处理：使用现有 `extra_params.__custom__.reasoning_effort=none` 请求体透传通道；具体行为仍需运行轨迹验证。
- 建议：为 Ollama 增加能力探测和配置覆盖，界面明确展示参数被删除/归一化的原因，以及最终生效参数。

## 4. MCP 注册、列工具与智能体工具目录同步是不同步骤

- 现象：三组服务注册成功且 `/mcp/tools` 能列工具，`/tool/list` 仍没有这些工具；执行 `/tool/scan_tool` 后才进入可绑定目录。
- 复现：注册新 MCP 后先后读取两个列表。
- 位置：`backend/management/services/mcp/registration.py`、`backend/management/services/tool/configuration.py:update_tool_list`。
- 影响：接口集成者容易把“连接成功”理解为“可给 Agent 使用”。
- 本项目处理：脚本显式同步并核对合并后 16 个业务工具，绑定时要求总计 17 个工具（含知识库检索）。
- 建议：注册响应中返回同步状态，或提供原子的注册、发现、同步流程；文档列明完整步骤。

## 5. Agent 导出不是完整离线应用包

- 现象：平台能导出 `agent.json` 与内嵌 Skill ZIP；MCP 服务代码、模型权重和知识库源文件不在导出包内。导出/导入路径没有完整传递每个 Agent 的 Skill `config_values`。
- 复现：通过 `/agent/export` 导出含技能的智能体并解压；按 `/agent/import` schema 导入后回读工具、技能、提示词和实例参数。
- 位置：`backend/management/services/agent/transfer.py`、`backend/consts/model.py:AgentImportRequest`。
- 影响：跨机器使用仍需先配置模型、服务与知识库，不能宣称只导入 ZIP 即可完成所有依赖部署。
- 本项目处理：交付配置脚本、服务启停脚本及导出包；临时导入验证智能体保留，不删除任何对象。
- 建议：附依赖清单、版本及哈希、可替换地址，导入前检查缺失依赖；补齐 Skill 实例配置往返测试。

## 6. 入库向量请求没有继承模型配置的超时

- 现象：首份 Markdown 已解析为 9 块，转发向量时超时，返回 `FORWARD_FAILED`。模型配置为 900 秒，实际向量 SDK 默认按 5、10、15、20 秒重试；预热后这些文件已成功入库。
- 复现：在本地向量模型尚未加载时处理文档，对照模型设置和配置服务日志。共享模型换模会放大冷启动延迟，但不改变此处参数没有传递的事实。
- 位置：`sdk/nexent/core/models/embedding_model.py` 的 `OpenAICompatibleEmbedding` 与 `get_embeddings`；`sdk/nexent/vector_database/elasticsearch_core.py` 的调用路径没有显式传入模型超时。
- 影响：健康检查可通过，首次入库仍可能失败；用户难以从界面设置推断实际超时。
- 建议：统一传递并展示最终请求超时，将加载等待与推理超时分别记录；保留失败文档可恢复处理。本次只串行预热并复用原文件重试，没有改平台源码。

## 7. 默认 fast 解析策略不支持图片，上传后才返回失败

- 现象：`visual-002-img01.jpg` 与 `visual-008-img01.png` 均 `PROCESS_FAILED`、0 分块，平台明确返回 `The fast strategy is not available for image files.`。原始回执在 `nexent/evidence/knowledge-files.json`，分别记录 6.544 秒和 7.025 秒；以保存的实际回执为准。
- 复现：用 `/file/upload` 上传 jpg/png，再以 `chunking_strategy=basic` 调用 `/file/process`，轮询知识库文件状态。
- 位置：`sdk/nexent/data_process/unstructured_processor.py:UnstructuredProcessor.__init__` 将 `strategy` 统一默认为 `fast`，随后不区分图片类型传给 `unstructured.partition.auto.partition`；调用链在 `backend/data_process/parser_runtime.py`。
- 影响：图片可上传但无法入库；配置了视觉模型也不等于该解析路径自动调用视觉模型。
- 本项目处理：按补充说明跳过全部图片，不重复尝试、不删除失败对象。跳过原文件：`<工作目录>\data\raw\regulations\visual-002\img\img01.jpg`、`<工作目录>\data\raw\regulations\visual-008\img\img01.png`。文本和两份 PDF 的已有成功结果继续复用。
- 建议：按 MIME/文件类型选择图片可用策略，离线 OCR 依赖不足时在处理前明确提示；在任务详情展示解析器与最终策略，补充图片上传到检索的集成测试。

## 8. 会话接口省略可选 history 时触发 HTTP 500

- 现象：基线九题均在推理前以 HTTP 500 失败，日志为 `'NoneType' object is not iterable`，原始请求与响应保留在 `nexent/transcripts/baseline/`。
- 复现：创建空会话后，调用 `/agent/run`，指定 `is_debug=false`，省略 `history`。
- 位置：`backend/consts/model.py:AgentRequest.history` 默认 `None`；`backend/management/services/conversation/service.py:save_conversation_user` 遍历 `getattr(request, "history", [])`，字段存在且为 `None` 时不会使用默认列表。
- 影响：符合请求 schema 的新会话调用失败；调试模式跳过用户消息持久化，无法覆盖此问题。
- 本项目处理：请求显式传 `history=[]`、`minio_files=[]`，保持每题独立会话。没有修改平台源码。
- 建议：持久化入口用 `request.history or []`，或请求 schema 使用列表默认工厂，并增加省略/null/空列表三种契约测试。

## 9. 过长工具结果在 passthrough 模式下可导致失去问题后仍标记完成

- 现象：首轮第 3、4 题模型自行选 `job_check(detail="all")`；第 3 题上下文估算达到 31427 token，而模型上下文为 16384、有效输入上限 12288。经历多次警告后返回与原问题无关的 `ask_user` 代码文本，会话仍为 `completed`。
- 复现：绑定本项目全部工具及提示词，在 passthrough 模式对 DEMO-SEWAGE-GAS 请求全量核查明细。证据为 `nexent/transcripts/round1/03.json`、`04.json` 及原始 SSE。
- 位置：`sdk/nexent/core/agents/context/policy.py` 的 passthrough / adaptive_compact 选择，`core_agent.py` 的上下文与最终回答处理，`backend/management/services/agent/execution.py` 的终态持久化。
- 影响：HTTP 200、会话 completed 都不等于业务任务成功。此现象与模型选取全量明细、上下文策略共同相关，不能归结为所有模式下必现的缺陷。
- 本项目处理方向：常规核查显式使用 `detail="problems"`，保留全量原始失败记录；评测按答案与工具证据判断，绝不把 completed 当成题目通过。
- 建议：超预算时可选择已有压缩模式；无法恢复时返回明确的预算失败终态，避免把未执行的工具代码当最终业务回答；界面显示有效输入预算及过长工具结果来源。

## 10. SSE 最终回答需要重分类和重试回滚投影

- 现象：第 1 题的最终答案先通过 `model_output_thinking` 分片发送，随后 `final_answer` 的 content 为空，附 `reclassify_step=true`、`answer_phase=complete`；只拼接 final_answer.content 会错误得到空答案。
- 复现：对照首轮第 1 题原始 SSE 和会话回读。原记录未改写，派生投影与后续记录脚本修正分开保留。
- 位置：`frontend/lib/finalAnswerProjection.ts`、`sdk/nexent/core/utils/observer.py`、`backend/management/services/agent/execution.py`。
- 影响：独立 API 客户端难以正确复现网页显示结果，重试失败的分片也可能被误算进回答。
- 本项目处理：`run_checks.project_final_answer` 对齐前端投影，支持同一步重分类、complete 替换、delta 累加及 rollback，另有行为测试。
- 建议：公开完整 SSE 契约和最小消费示例；说明哪些是业务失败、哪些只是恢复警告，并提供持久化答案核验方式。

## 11. 新浏览器首次打开模型页时默认槽位显示为空

- 现象：独立浏览器登录后首次进入 `/zh/models`，模型库已有三项，但顶部显示“已配置 0/10”；同会话 `/api/config/load_config` 实际返回三个默认模型 ID。刷新页面后正确显示“已配置 3/10”。首次和刷新后截图均保留。
- 复现：清空该站点的浏览器本地存储，用已配置模型的账号登录并首次打开模型页，再刷新一次。配置 API 不需要改动。
- 位置：`frontend/hooks/useConfig.ts` 的 `loadConfigFromStorage` 在空存储时仍返回默认对象；`frontend/app/[locale]/models/components/modelConfig.tsx` 的 `initialLoadDoneRef` 在默认对象阶段就锁定首次加载，之后配置异步到达不会再次初始化槽位。
- 影响：页面可能让用户误以为默认模型未配置，影响验收和排障。
- 本项目处理：读取真实配置回执并正常刷新浏览器，未注入伪造配置或修改平台代码。证据为 `docs/screenshots/nexent-models-first-load.png`、`nexent-models.png`、`nexent-models-readback.json`。
- 建议：等待服务端配置首次成功加载后再设置初始化标志，或让槽位直接由最新配置派生；增加空 localStorage 的首次加载测试。

## 12. 协议失败的会话也会持久化为 completed

- 现象：round2 前三题达到 12 步后，返回“模型连续未遵循 Agent 输出协议，本次运行已安全终止”，但会话回读的 assistant.status 仍为 completed；不能作为业务成功指标。
- 复现：读取 round2/01.json 的 max_steps_reached、最终回答、conversation_readback 三处；另外两题亦保留原始证据。
- 位置：`sdk/nexent/core/agents/core_agent.py`、`output_protocol.py` 的协议恢复与终止；`backend/management/services/agent/execution.py` 的会话终态持久化。
- 影响：只检查 HTTP 200 和 completed 的批处理客户端会报假成功。模型重复调用的成因尚不能仅由这些状态断定，未将其归结为单一平台缺陷。
- 本项目处理：ask.py 显式识别 max_steps_reached 和协议终止，返回 success=false、非零退出码；原始最终回答保留。相关行为测试已通过。
- 建议：流和持久化终态提供一致的 failure_reason / protocol_failed，让客户端无需匹配中文提示；说明 completed 只代表执行结束时，应另给业务失败字段。

## 13. 新会话仍有默认记忆，且回答后抽取可能与下一次调用重叠

- 现象：round3 第 6 题是新 conversation，history 为空；准备阶段仍触发 search_memory，返回第 1 题的监护人内容，模型随即把“同样情况”解释成监护人兼任作业人。用户所指原本是第 5 题的警示标志。
- 复现：对照 round3/06.json 的 request.history、首次 execution_logs 和 kg_search 参数；不要把“新会话”当作“没有跨会话记忆”。
- 位置：`backend/agents/create_agent_info.py` 的固定 search_memory 准备阶段；`backend/management/services/agent/execution.py` 1109–1180 行在回答结束后 create_task 执行 FA 记忆抽取；`backend/apps/memory_config_app.py` 的用户开关。
- 影响：独立验收被历史输出污染；批处理只等待 SSE 结束仍可能与后台记忆模型作业重叠。本次未删除记忆或修改产品实现。
- 处理：仅关闭本项目账号 MEMORY_SWITCH；记录关闭前后配置，并等前轮最后一次抽取日志完成，再开展后续模型作业。
- 建议：文档明确会话、用户记忆和后台抽取的生命周期；提供单次运行禁用记忆及后台任务完成/取消状态，方便确定性验收和低资源串行调度。

## 14. 北向 A2A 服务卡默认地址和鉴权声明与容器内调用条件不一致

- 现象：同租户的调度智能体成功发现服务卡。初始卡给出的接口是 localhost，并且没有声明北向调用实际要求的 Bearer 鉴权。纠正地址后，会话 934 留下了子智能体开始、结束和调用标识，但业务返回只有 Internal error。北向服务在对应时间记录了 401。
- 复现：在试验副本勾选 A2A、发布，从平台调度智能体发现其服务卡，再在独立容器中通过该卡调用同一服务。
- 位置：v2.8.5 的 backend/management/services/agent/a2a/service.py 构造服务卡，backend/apps/northbound_app.py 验证北向凭据。
- 影响：页面显示“已发现”仍不能证明下游拿到了答案，错误消息也不能区分地址和鉴权问题。
- 处理：在试验副本覆写可达的北向接口地址和 Bearer 声明，刷新发现结果，并在平台设置中为试验账号绑定凭据。
- 建议：发布前检查从调用端看到的地址，并按实际北向鉴权方式生成安全声明。原件见 初次发现 和 凭据绑定回读。

## 15. 评估工作台缺少整场运行的停止入口

- 现象：在 120 题评估执行期间，宿主机提交内存越过 92% 后，公开 API 只提供单次智能体运行的停止入口。单题接收停止请求后仍需等待该题收尾，整场评估保留运行状态。
- 复现：对已发布的智能体启动多题评估，查看评估操作及该版本配置和运行时的 OpenAPI 路由。
- 位置：backend/apps/agent_evaluation_app.py、backend/management/services/evaluation/execution.py 和 backend/apps/agent_app.py 的 stop 接口。
- 影响：共享机器出现资源压力时，操作者难以立即释放 GPU 给其他作业，也难以区分已经判分与中止的题目。
- 处理：记录逐题状态、Windows 内存采样和停止回执，等待平台收尾。运行标识与实测进度见 评估记录。
- 建议：增加运行级取消，允许保留已经回答的题目、导出部分报告，并把后续题目标为未执行。

## 16. 离线构建成功的镜像归档可能缺少实际层

- 现象：官方构建脚本返回 0，生成 13 个镜像 tar 和全包校验表。Supabase PostgreSQL 15.8.1.060 的归档只有 76,800 字节，manifest 能列出该镜像，但引用的配置和 48 条 layer 条目在 tar 内缺失。
- 复现：保留正在运行的 v2.8.5 环境，用官方脚本导出 amd64 包。打开各 tar 的 manifest.json，逐一对照 Config、Layers 和实际成员。
- 位置：`deploy/offline/build_offline_package.sh` 调用 Docker 镜像导出，同时为生成的文件按内容计算校验值。
- 影响：文件摘要可用于识别传输损坏，无法发现导出时就仅含清单的归档。该 tar 单独交付时缺少恢复数据库镜像所需内容。
- 处理：保留首包，另建交付目录并对每个引用做内容核验。首次镜像成员审计
- 建议：构建完成前检查目标架构及全部配置和层是否可在离线文件中取得，缺失时指出镜像、成员名称和摘要。

## 17. 工作台把评审输出格式错误计入业务答案未通过

- 现象：验证集任务 38 的 H008、H025 均已正常作答，平台评审原因记为 JSON 解析失败，分数为 0、状态为 fail。两条原答按项目既有脚本复评均通过。
- 复现：在该任务逐题查看评审原因，将这两题的回答、评审分数及 pass_status 与自有结果对照。独立调用评审模型时，是否再次生成同一格式错误取决于模型输出。
- 位置：`backend/management/services/evaluation/scoring.py` 的评分解析分支捕捉 JSON 解析异常并返回 0.0。
- 影响：总通过率混入评审器本身的格式故障。本轮 4 道分歧中有 2 道属于这一情况。
- 处理：保留平台原始 41/60，并列同批复评 45/60，逐题列出分歧原因。同批对照
- 建议：单独记录“评审失败”，保留原回答并支持只重新评审故障题。

## 18. 单账号会话上限 1000 条触发 HTTP 429 且无用量或原因提示

- 现象：批量问答评测累计创建会话达到 `MAX_CONVERSATIONS_PER_USER`（默认 1000）后，`PUT /conversation/create` 返回 HTTP 429，界面与返回信息均未区分“会话配额已满”与“请求频率受限”。
- 复现：同一账号连续新建超过 1000 个独立会话后再次创建会话。
- 位置：`backend/consts/` 与会话管理服务中的 `MAX_CONVERSATIONS_PER_USER` 配额检查。
- 影响：自动化评测或长期运行到阈值后突然无法新建会话，排障时易误判为限流。
- 处理：本作品部署环境将该上限调至 5000，并在运行记录中核对生效值。
- 建议：在 429 响应体和前端界面明确返回当前会话数、配额上限及归档/清理入口。

## 19. 平台冷启动向公网下载中文停用词表，离线环境每次等待超时

- 现象：阻断外网冷启动 Nexent 时，`nexent-data-process` 启动日志记录尝试访问 `raw.githubusercontent.com` 下载中文停用词表，约 10 秒连接超时后报错继续启动（见 `nexent/evidence/offline-v12/停用词下载核对.json`）。
- 复现：在隔绝公网环境下重启 `nexent-data-process` 容器并观察启动日志与出站 SYN 记录。
- 影响：已有索引检索与智能体问答不受影响，但离线环境每次冷启动多等待约 10 秒超时并产生错误日志。
- 建议：将中文停用词表随镜像内置打包，优先读取本地文件，消除离线冷启动外联尝试。

## 模型质量边界，不能全部归因于平台缺陷

round4 第 3 题已经得到正确 job_check 结果，但回答把一氧化碳 1 ppm 写成超过 25 ppm，还将“需现场确认”转述为已发生的缺失或违规。第 2 题追加了未由工具取证的 GBZ 2.1-2019 附录 C / PC-STEL 说明。这些属于本轮模型生成的事实错误；流程走通并不证明答案可靠。保留原始工具返回和最终回答作为贡献素材，建议评测分别统计调用路径、证据覆盖与事实一致性。未以改判据、改工具结果或手工编辑会话记录掩盖问题。

最终 round5 第 3 题再次复现同一 CO 比较错误；第 9 题正确识别超限及跨材料矛盾，但增加了无依据缺项。导入副本第 1 题的工具返回 13 号令有效期“2024-01-01 至今”，回答却写成“2024-12-31 失效”。这些记录进一步说明导出导入结构完整与运行终态成功不等于问答正确。两轮逐题判读见 `nexent/transcripts/assessment.json` 和 `汇总.md`（当时第 5 轮阶段尚未提交上游，2026-11-22 正式提交记录见文首说明）。
