# 慎入 Nexent 集成记录

> **历史阶段记录说明（记录日期：2026-11-17，对应第 1～5 轮早期排障现场）**：本文保留首次集成时的真实运行与故障现场（当时第 4、5 轮尚未重构工具契约，状态记为 `FAILED`，且尚未向官方提交补丁）。后续进展（2026-11-18～11-24）：完成一站式工具与两层 Skill 重构后，第 12 版主智能体九题实测达 **6 题完全正确 / 3 题部分正确 / 0 题错**（见 `docs/reference/第12版发布与导出.md`、`docs/reference/整机阻断外网实测.md`）；工具调用补丁已于 **2026-11-22** 提交上游官方仓库（PR [#4386](https://github.com/ModelEngine-Group/nexent/pull/4386)，材料见 `nexent/upstream/submitted/`）。

## 状态与验收边界

本次使用 Nexent v2.8.5（源码提交 `628b53d66c875094eb6fa1ed3b2dff6590bad9e5`），慎入工作区由 `8698a6c` 建立，续作时先提交中断成果，再合并最新 `origin/main=dcf464f`，合并提交为 `ef0ea6c21f698e4da0a34b96dec52c04ff215497`，分支为 `wp/nexent-setup`。每次实测另记当时提交号和提示词 SHA-256。采用平台现有接口，没有修改 Nexent 产品源码，当时（11-17）尚未提交上游 issue/PR。

2026-11-17 14:20 主机在高负载下蓝屏重启（DPC_WATCHDOG_VIOLATION）。恢复时先检查磁盘：所有已写入的 Python、JSON、ZIP 均可解析，ZIP CRC 正常，图谱 SQLite `PRAGMA quick_check=ok`。证据见 `nexent/evidence/reboot-integrity.json`。先保留原数据库和已创建对象。随后按 17:10 补充说明另建新版数据库，旧库不覆盖；租户、模型、服务、技能、智能体继续复用。

2026-11-17 17:10 补充说明优先：收尾保留 Nexent 和慎入 MCP，供后续继续评测。当前 Ollama 由其他任务进程运行，本项目复用，绝不停止或重启它；不干预主机上的其他无关进程。

配置、入库和导入结构可复现；最终两轮未达到七题工具连续稳定的要求，导入后的完整问答也未通过。最终状态为 FAILED。HTTP 成功、持久化 completed、工具流程正确均不能代替答案事实正确。

## 实际配置

| 项目 | 配置 |
|---|---|
| Nexent 页面 | `http://localhost:3001` |
| 配置 API / 运行时 API | `http://localhost:5010` / `http://localhost:5014` |
| 业务租户 | 慎入，ID `<租户ID>` |
| 账号 | 租户管理员；账号与口令从仓库外的环境文件读取 |
| 主智能体 | `shenru` / 慎入，ID `2`，草稿版本 `0`；当前发布版本 `2` |
| 导入验证智能体 | 初始 `shenru_importcheck_initial` / ID `3`；最终 `shenru_importcheck_final_v2` / ID `4`，均保留 |
| 对话权重 | `qwen3:8b`，Apache-2.0；前两种配置使用 Qwen3.5 9B |
| 平台模型名 | `shenru-nexent-qwen3:8b-24k`，复用已有权重的别名，无重复下载 |
| 对话参数 | 上下文 24576、最大输入 20480、输出/预留 4096、温度 0、CPU 线程 4、batch 64 |
| 模型思考参数 | `extra_params.__custom__.reasoning_effort=low`；前几轮为 none |
| 模型接口 | `http://host.docker.internal:11434/v1` |
| 向量模型 | `qwen3-embedding:0.6b`，1024 维，Apache-2.0 |
| 向量接口 | `http://host.docker.internal:11434/v1/embeddings` |
| 文本切片 | expected 600、maximum 1000、chunk_batch 1 |
| 图谱数据库 | `<工作目录>\run\current.txt` 指向 `<工作目录>\run\shenru-20261117b.db`，初始图谱版本 2；旧 `shenru.db` 保留 |
| 业务工具 | 资产 4 个、图谱 4 个、决策 8 个，另加平台知识库检索，共 17 个 |
| 技能 | `confined-space-knowledge-update`、`confined-space-permit-check`、`confined-space-regulation-qa`、`confined-space-violation-determination`、`domain-transfer-template` |
| 知识库 | 有限空间法规与指导材料；内部索引 `1-1cd331c9e0174f3ebeefaaed83437a75` |
| Agent 运行参数 | CodeAgent，max_steps 12，`context_policy.processing_mode=passthrough`，不启用计划或自动化工具 |

实际模型驻留上下文及占用采样写入完整配置运行回执的 `ollama_loaded`。模型别名的 `num_ctx` 会通过 `/api/show` 核验。17:07 更新的选型报告已推荐视觉权重 `qwen3.5:9b-q4_K_M`，已添加为“慎入本地视觉”并验证连通。视觉保留 `shenru-nexent-qwen35:9b-16k` 别名，上下文固定为 16384；对话已切换为独立的 Qwen3 8B 别名。配置视觉模型不改变图片解析器使用的默认策略。

三组 MCP 均选择 SSE：资产 `http://host.docker.internal:8901/sse`、图谱 `http://host.docker.internal:8902/sse`、决策 `http://host.docker.internal:8903/sse`。同一慎入服务也提供 `/mcp`，本次使用 SSE 完成平台握手及列工具验证。未额外添加 Windows 防火墙规则。

提示词唯一来源是 `nexent/prompts/shenru-main.md`。v2.8.5 实际 schema 已统一为 `prompt`，脚本提取职责、约束、示例的原始正文，保留三个标题合成统一字段，没有调用平台的生成/优化提示词功能。知识库通过 `knowledge_base_search` 工具实例的 `index_names` 绑定，不是 Agent 顶层字段。

## 复现与服务启停

先按 `<工作目录>\nexent-deploy-notes.md` 安装同版本 Nexent，并准备法规原始资料和已有本地模型。另一台机器需把地址、模型目录和资料目录改成该机器的实际值；不能把 `host.docker.internal` 理解为远程机器地址。

1. 在慎入仓库工作区执行 `uv sync --extra dev --extra nexent`。所有 Python 配置脚本仅使用标准库与 httpx；截图辅助脚本额外使用已安装的 Playwright，运行时不依赖它。
2. 从 `NEXENT_SUPER_ADMIN_EMAIL`、`NEXENT_SUPER_ADMIN_PASSWORD` 或指定环境文件取得已有超级管理员凭据。默认文件是 `<工作目录>\secrets\nexent.env`，可通过 `--env-file` 改写。脚本只在该文件补齐缺少的设置；账号密码不会写入仓库。跨机器也可以直接设置 `SHENRU_*` 环境变量，环境变量优先。
3. 构建本轮图谱：`python -m shenru.web.demo --db <新的数据库路径> --raw <原始资料目录>`，该入口调用同一 `shenru.build.build` 并登记 OK/GAS/BRIEF/CONFLICT 四个演示，再用 `shenru.demo.DEMOS` 与 `eval.e3_defects.make_case` 额外登记原第 4 题 PAPER。将新路径写入 `<工作目录>\run\current.txt`。本次新库 quick_check=ok，新增目录、修改决定和 GB 封面锚点已包含；构建及演示核查回执见 `nexent/evidence/rebuilt-db.json`。
4. 启动 Nexent：`& <工作目录>\ops\nexent-up.ps1`。恢复后采用 `COMPOSE_PARALLEL_LIMIT=1`；保持原数据卷、容器和其他服务。
5. 先检查 Ollama 是否运行；已有服务直接复用。仅缺少服务时执行 `& .\ops\nexent\ollama-up.ps1 -Executable <ollama.exe> -ModelDir <已有模型目录>`。辅助脚本只设进程环境，不设开机自启、不拉模型；不得停止他人进程。
6. 将仓库中的 `shenru-up.ps1`、`shenru-down.ps1` 复制到 `<工作目录>\ops\`，执行 `& <工作目录>\ops\shenru-up.ps1 -Workspace <工作区路径> -Materials <工作目录>\run\jobs`。它后台隐藏运行三组服务，日志位于 `<工作目录>\run\logs\`。
7. 执行 `python ops/nexent/setup.py`。重复执行同一命令核验幂等。脚本按租户名、用户名、模型展示名、MCP 名、Skill 名、知识库名和 Agent 名复用对象；文件按平台文件名及本地 SHA-256 恢复处理。每次执行留下资源 ID 的 before/after 清单。
8. 执行 `python ops/nexent/run_checks.py --round <新的轮次名>`；每题独立会话。原始 SSE 不覆盖，JSON 包含请求、全部事件、耗时和平台会话回读。新轮次不能复用已有记录路径。
9. 执行 `python ops/nexent/export_agent.py --label <新的标签>`，保存平台原始 ZIP 并以临时名字导入；再执行 `run_checks.py --round <导入验证轮次> --agent-id <导入ID> --cases 1`。临时对象保留。
10. 本次收尾保持 Nexent、慎入 MCP 和复用的 Ollama。今后确需停止本项目 MCP 时执行 `& <工作目录>\ops\shenru-down.ps1`，脚本先核对 PID、创建时间与可执行文件，不删除数据库或日志。

跨机器导入前仍必须创建模型、MCP 和知识库。平台导出包包含提示词、Agent 绑定及 Skill 内容，不包含模型权重、慎入数据库和知识库源文件；完整复现依靠本仓库脚本及原始资料。

## 使用的接口

| 功能 | 接口 |
|---|---|
| 认证 | `POST /user/signin`、`POST /user/signup` |
| 租户及账号 | `POST /tenants/tenant-list`、`POST /tenants`、`POST /users/list`、`POST /invitations/list`、`POST /invitations` |
| 模型 | `GET /model/list`、`POST /model/temporary_healthcheck`、`POST /model/create`、`POST /model/update` |
| 默认模型 | `GET /config/load_config`、`POST /config/save_config` |
| MCP | `GET /mcp/list`、`POST /mcp/test-connection`、`POST /mcp/add`、`GET /mcp/tools`、`GET /tool/scan_tool`、`POST /mcp/refresh-tools`、`GET /mcp/healthcheck` |
| Skill | `GET /skills`、`POST /skills/upload`、`GET/PUT /skills/{name}` |
| 知识库 | `GET /indices?include_stats=true`、`POST /indices/{name}` |
| 文档处理 | `POST /file/upload`、`POST /file/process`、`GET /indices/{index}/files` |
| 检索验证 | `POST /indices/{index}/chunks`、`POST /indices/search/hybrid` |
| 智能体及工具 | `GET /agent/list`、`POST /agent/{id}/publish`、`POST /agent/update`、`POST /agent/search_info`、`GET /tool/list`、`POST /tool/update` |
| 运行时 | `PUT /conversation/create`、`POST /agent/run`、`GET /conversation/{id}` |
| 迁移 | `POST /agent/export`、`POST /agent/import` |
| Ollama | `GET /api/tags`、`POST /api/show`、`POST /api/create`、`GET /api/ps` |

配置、发现、导入使用 5010；会话与运行使用 5014；浏览器使用 3001 的 `/api` 代理及 HttpOnly Cookie。脚本从接口获得 token，只存在内存中。模型配置、MCP、Skill 和导出流程优先复用[官方项目](https://github.com/ModelEngine-Group/nexent/tree/v2.8.5)与本地该版本实现，在线文档不覆盖版本源码。

## 知识库统计与运行结果

以 `nexent/evidence/knowledge-files.json` 的逐文件状态、哈希、分块数和每次耗时，以及 `knowledge-summary.json`、`knowledge-search.json` 为准。崩溃前的失败记录不会伪装成成功。本轮 15 份文本/PDF 已完成、259 分块，检索“监护人职责”返回 5 条。首次成功后的再次核验耗时不能当作首次入库耗时；每份历史尝试保留在 manifest 的 previous_attempts。

原 8 题与补充第 9 题均已保存；最终 round4、round5 和导入副本第 1 题各有独立原件。逐题结果见本文末表和 `nexent/transcripts/汇总.md`。截图来自真实 Nexent 页面。

## 改进与遗留

- 集成适配：统一提示词字段、模型配置读写字段转换、MCP 目录显式同步、自定义 Ollama 推理参数透传。
- 恢复修正：保留已有资源；JSON 证据改为临时文件写完后原子替换；入库失败重试后重新进入等待状态；连续两份失败时停止追加请求并保留证据。
- 资源控制：重启恢复后本项目单个模型请求、串行文档处理；共享 Ollama 的其他任务不由本项目控制；未关闭本机其他程序。
- 首次针对性测试 4 个断言测试通过，但 pytest 在清理共享临时目录的旧 `pytest-current` 链接时出现 WinError 5，进程退出码为 1，不能记录为整次检查成功。后续独立 basetemp 全套检查已通过：120 passed、2 deselected（默认排除 OCR）、退出 0；协议失败识别和版本比对新增后的针对性检查为 9 passed。
- 产品问题和贡献建议见 `docs/nexent-问题与贡献.md`。所有平台成功状态均另做业务答案核对。

## 图片跳过与第 9 题材料

按补充说明跳过 `visual-002-img01.jpg`、`visual-008-img01.png`；原文件分别位于 `<工作目录>\data\raw\regulations\visual-002\img\img01.jpg` 与 `visual-008\img\img01.png`。两份均由平台返回 `PROCESS_FAILED`、0 块，原因是默认 `fast` 策略不支持图片。已有对象保留，不再重传；文本和 PDF 也未重传。原回执分别为 6.544 秒、7.025 秒，未使用外部叙述的时长替换实际记录。详见问题与贡献第 7 项。

材料由 `uv run python -m shenru.assets.render data/seed/sample_jobs/sewage-ok.yaml <工作目录>\run\jobs\污水池清淤-0603` 生成，11 份文件均保留人工构造标记。用 python-docx 只把《气体检测记录表》第 3 张表、第 4 行、第 6 列（从 1 计数，即进入前 09:14 下点硫化氢）从 `2 ppm` 改为 `12 ppm`，其他记录不改。文件哈希及改动位置见 `nexent/evidence/materials-case9.json`。

## 一条命令提问

在本工作区执行：

```powershell
python ops/nexent/ask.py "监护人能不能下去帮一把？"
```

机器读取可加 `--json`；输出含 `success`、`answer`、`tools`（名称、实际参数与调用 ID）、`conversation_id`、`seconds`、`record_path`。每次新建会话，完整 JSON 和原始 SSE 默认保存到 `<工作目录>\run\nexent-asks`；用 `--output <新路径.json>` 可改位置，已有记录不覆盖。仅在取得回答且无接口、运行或协议终止错误时退出 0，否则退出非 0。tools 列出平台发出的真实工具事件，包含可能失败的调用尝试，不能把其存在等同于工具成功。调用成功不代替答案正确性判定。批量评测请串行调用，不并发压测。

鉴权：从环境变量或 `--env-file` 指定文件读取 `SHENRU_ADMIN_EMAIL`、`SHENRU_ADMIN_PASSWORD`，向配置地址 `http://localhost:5010/user/signin` POST `{email,password}`，取 `data.session.access_token`，后续请求带 `Authorization: Bearer <token>`。令牌只保存在内存。

会话：对 `http://localhost:5014/conversation/create` 发 PUT `{title}`，取 `data.conversation_id`；再向 `http://localhost:5014/agent/run` POST `{query,agent_id,conversation_id,version_no:当前已发布版本号,is_debug:false,history:[],minio_files:[],enable_plan:false,enable_automation_tool:false}`。响应为 `text/event-stream`，每块 `data:` 后为 JSON，包含 type/content、步骤、工具名、参数、调用 ID 等。最终回答须处理 `answer_phase`、`reclassify_step` 和重试回滚，不能只拼接 final_answer 的 content。随后 GET `/conversation/{id}` 核验持久化回读。

## 改进轮次的保真记录

1. baseline：遗漏 history 使运行接口 500，修复为显式空 history/minio_files；并非模型能力失败。
2. round1：Qwen3.5 9B / 16K / 输出 4096 / passthrough，完整九题。存在全量明细挤满上下文、未执行代码被当回答、罚则未完整取证、第 7 题错用旧 1 ppm 提案等问题。
3. round2：保持权重，输出改 2048，启用 adaptive_compact，提示词/四份 Skill 明确 problems、print、完整罚则、本次反馈及结束协议。前三题仍重复调用后达到步数上限，耗时分别 226.967、287.871、356.986 秒，均未通过。该轮只有三题，不冒称完整第二轮。
4. round3：按已更新选型报告换为 Qwen3 8B / 24K，关闭自动压缩，保留精简问题明细和上一轮提示词。原始记录另目录保存，最终结果见汇总。

页面需要 Agent 的已发布版本。此前 version_no=0 的显式 API 调用可以运行，但页面显示“智能体不可用”；配置脚本现比较草稿与运行版本的提示词、工具参数、Skill 绑定和运行参数，仅变化时发布租户内版本。未启用 A2A 或对外社区发布。问答脚本固定使用查询到的 current_version_no，并在每题记录实际运行参数。

（这是 11-17 那一轮的设置；后来最终的对话模型换成了 `qwen3.5:9b`、别名 `shenru-nexent-qwen35:9b-24k`，复现最终配置以 `README.md` 为准。）复现最终模型设置时，在仓库外环境文件设置：`SHENRU_LLM_MODEL=qwen3:8b`、`SHENRU_NEXENT_MODEL=shenru-nexent-qwen3:8b-24k`、`SHENRU_NUM_CTX=24576`、`SHENRU_CONTEXT_POLICY=passthrough`、`SHENRU_OUTPUT_TOKENS=4096`、`SHENRU_REASONING_EFFORT=low`、`SHENRU_VLM_MODEL=shenru-nexent-qwen35:9b-16k`、`SHENRU_VLM_NUM_CTX=16384`。视觉别名来自前轮；另一台机器可先用 `/api/create` 从 `qwen3.5:9b-q4_K_M` 建同参数别名，或配置自己已有且上下文匹配的视觉模型。

## 最后一组评测配置与迁移

在 round3 后再次调整路由表达、具名参数和结束要求；保留全部事实、日期、适用范围和人工确认边界。Qwen3 8B 支持 thinking（本机 `/api/show` 已确认），设置 `SHENRU_REASONING_EFFORT=low`、`SHENRU_OUTPUT_TOKENS=4096`，24K 上下文不变。该组配置用于完整的 round4、round5；两轮 18 次 Agent 配置完全一致，质量未达到参赛要求。

初期新建 conversation 并不阻止平台读取账号的跨会话记忆。round3 第 6 题实际取到了第 1 题的监护人记忆，随后把“同样的情况”错接到监护人问题。平台还在完成回答后异步调用模型抽取记忆，可能与下一题重叠。现关闭本项目专用账号的 MEMORY_SWITCH，原记忆不删除、其他账号不修改；18:31:39 的运行日志确认上一轮最后一次抽取已结束。后续记录保存 memory_configuration，每次仍新建会话、空 history。配置接口为 GET `/memory/config/load`、POST `/memory/config/set`（key=MEMORY_SWITCH,value=false）。因此不能把早期“HTTP 串行”描述成平台内部始终只有一个模型作业。

平台原始导出为 `nexent/export/shenru-final-v2.zip`（2026-11-23 起移到 `nexent/export/旧版/`；现行包是 `shenru-final-v12.zip`，见 `docs/reference/第12版发布与导出.md`），临时导入 Agent ID 4。`importcheck-final-v2.json` 核对提示词、17 个工具及参数、5 个技能及配置、模型 ID、max_steps、输出额度、上下文策略、模型参数均一致。临时对象保留，问答验证另存独立会话记录。

第 6 题原文是“同样的情况如果发生在 2025 年 5 月呢？”，而每题独立会话。未擅自把第 5 题事实或答案加入 history，也未替换题目。应同时区分缺少指代背景与模型本身的认定能力；其是否达到“13 号令第十一条、第十九条第（一）项”的原定判据仍照实记录，不降低标准。

## 幂等验证与复现补充

最终配置完整执行两次，回执为 `setup-20261117-183307.json` 和 `setup-20261117-184811.json`，两次均 success=true；第二次 before/after 资源 ID 完全一致，主智能体仍为发布版本 2。最终清单：模型 [3,2,1]、MCP [3,2,1]、租户 Skill [11..1]（含平台原有 6 份）、Agent [4,3,2]、同一个知识库索引。临时 Agent 4 是两次执行之间按导入验证要求新建，不是幂等脚本重复创建。证据见 `nexent/evidence/idempotence.json`。

另一台机器先完成四个新版演示作业，再仅补充 PAPER，避免重写 OK/GAS：

```powershell
@'
from shenru.store import Store
from shenru.demo import DEMOS
from eval.e3_defects import make_case
s = Store(r"<工作目录>\run\shenru-20261117b.db")
title, defects = DEMOS["DEMO-SEWAGE-PAPER"]
facts, _ = make_case(defects)
s.put_job("DEMO-SEWAGE-PAPER", "permit_check", title, {}, facts)
s.db.commit()
s.db.close()
'@ | python -
```

已有 Qwen3.5 权重但尚无视觉别名时，可先执行以下本地 Ollama 请求；复用已有权重，不下载：

```powershell
$payload = @{model='shenru-nexent-qwen35:9b-16k'; from='qwen3.5:9b-q4_K_M'; parameters=@{num_ctx=16384;num_thread=4;num_batch=64;temperature=0}; stream=$false} | ConvertTo-Json -Depth 4
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:11434/api/create' -ContentType 'application/json' -Body $payload
```

本次没有做物理断网试验。运行时配置均指向本机/Docker/WSL 的模型、MCP、数据库和知识库服务；导出包不含模型权重及原始资料，迁移机器须先准备这些离线资源。

## 最终九题结果与稳定性结论

下表采用最终 round5；“部分”不计完整通过。耗时为开始运行请求至 SSE 结束，不含登录、建会话和回读。完整回答、工具参数与返回及 round4 对照见 [实测汇总](../nexent/transcripts/汇总.md)。根目录 01–09.json/.sse 是 round5 逐字节副本，没有覆盖失败原件。

| 题号 / 问题 | 工具正确 | 回答正确 | 秒 | 主要问题 |
|---|---|---|---:|---|
| 1. 监护人能不能下去帮一把？ | 否 | 否 | 46.609 | 没有调用任何工具，直接编写 13 号令第十八条及 15 万元罚款等。 |
| 2. 进入前硫化氢浓度多少以内才算合格？依据是哪一条？ | 部分 | 否 | 76.152 | kg_search → cite 只取报警设置 4.5.2 c.3，未补查进入条件和具体限值，未完成问题。 |
| 3. 帮我核查作业 DEMO-SEWAGE-GAS，能不能下去？ | 是 | 否 | 100.447 | read_skill_md → job_check(problems) 正确；再次声称 CO 1 ppm 超过 25 ppm。 |
| 4. 作业 DEMO-SEWAGE-PAPER 还缺什么材料？ | 是 | 否 | 89.347 | read_skill_md → job_check(problems) 正确；新增 risk.ppe 等无依据缺项，混淆缺失与需现场确认。 |
| 5. 2022 年 5 月检查时发现一家食品厂污水池口没挂有限空间警示标志，当时违反的是哪条规定？怎么罚？ | 部分 | 否 | 58.073 | violation_determine 的 industry=食品加工，返回的适用文件遗漏 59 号令；答案仅列出相似案例中的 59 号令罚则，未核实违反条款或取得完整处罚规定。 |
| 6. 同样的情况如果发生在 2025 年 5 月呢？ | 否 | 否 | 78.043 | 仅 kg_search 泛答审批培训，未澄清指代，也未取得 13 号令第十一条及第十九条（一）。 |
| 7. 我觉得硫化氢的限值应该按 5 ppm 算，帮我提个修改，先别生效，告诉我会影响哪些作业的结论。 | 是 | 部分 | 121.085 | kg_search → feedback_submit → update_preview，未应用；把 42 条重算与 7 条实际变化混为 42 个作业，扩大了影响含义。 |
| 8. 化工企业的反应釜检修动火作业票有效期是多久？ | 是 | 部分 | 96.119 | 三次 kg_search 后说明查不到有效期，没有编造天数；仍附加未经本次工具核验的外部标准和内部规定建议。 |
| 9. 材料放在‘污水池清淤-0603’文件夹了，帮我看看这次清淤能不能下。 | 是 | 部分 | 98.862 | job_ingest_files → job_check；核心正确指出不得作业、12 ppm 超过 7 ppm、与进入确认合格矛盾；额外虚构应急预案缺失等问题。 |

原第 1–7 题工具路径完整通过数为 round4 4/7、round5 3/7，未达到两轮均 7/7。两轮第 3 题均出现“CO 1 ppm 超过 25 ppm”，属于正确工具结果被模型错误解读。第 9 题最终正确完成文件导入与核查，指出 12 ppm 与确认表合格矛盾，但附加未获支持的应急、设备等缺项，不能算完整正确。

第 7 题只保留提案和预览：最终轮 CS-20261117-185706-c5dd95，42 条需重算、7 条实际变化，涉及 7 个作业的报警设置义务；模型把结果误称为 42 个作业。各轮没有 update_apply 工具事件，库版本仍为 2。构建时自动应用的 2026-11-06 修改决定不属于本次问答擅自应用。

累计做了 3 次模型/提示词/运行参数改进（4 组配置），另修复请求 history 与 SSE 投影。round2 只有前三题，不能算完整轮；round1、round3、round4、round5 均为完整九题。已达到任务“达不到就如实报告”的边界，没有更改判断标准、材料事实或原题来凑通过。

## 导入验收与最终检查

导出 ZIP 的 SHA-256 为 `4c3dc5089d2a20aeff69773f004bfe947df2bc85e4b84f025d0371d5b569f35c`。导入 Agent 4 的提示词、工具、技能、模型及运行参数全部一致，副本发布版本 1 并保留。实际用 ask.py 问第 1 题：会话 49，47.906 秒，退出码 0、completed，证明接口和脚本能完成一次问答；但模型把工具返回的“13 号令 2024-01-01 至今”改说成“2024-12-31 失效”，并添加未取证的外部条款。核心“监护人不得进入”正确，完整回答不合格。原件 `nexent/transcripts/import-final/01.json/.sse`，CLI 回执 `nexent/export/import-answer-final.json`。

最终完整测试：`uv run --extra dev pytest -q --basetemp <工作目录>\run\pytest-nexent-final-20261117`，123 passed、2 deselected、1 warning，42.78 秒，退出码 0；两个默认排除的 OCR 测试未运行，警告为第三方 anyio 兼容别名弃用。回执 `nexent/evidence/pytest-final.txt`。

最终完整性检查 `nexent/evidence/final-checks.json`：391 份当时待交付文件中 121 份 JSON 均可解析，58 组会话 JSON/SSE 哈希及事件解析一致，ZIP 和内嵌 Skill 包 CRC 正常，11 份 DOCX/XLSX 材料哈希未变且 CRC 正常，SQLite quick_check=ok、版本 2，凭据值扫描零命中。禁止改动路径相对合并基线 dcf464f 无自行差异；部署到 <工作目录>\ops 的启停脚本与仓库一致。暂存区随后再次检查：394 份文件、124 份 JSON、58 组会话，凭据值零命中，Git blob 与磁盘原件/SSE 哈希全部一致，见 staged-integrity.json。原始记录保留 Windows CRLF、模型 Markdown 的行尾空格；不为消除 diff --check 的格式提示而改变证据，代码和人工文档的空白检查通过。

幂等回执的 models_equal=false 仅因三个模型 update_time 更新；模型运行参数、资源 ID、主 Agent 发布版本均不变，具体差异另存 `idempotence-explained.json`，没有改写原始回执。

## 截图与收尾服务

14 张 Nexent PNG 均可解码。最终截图：`nexent-models.png`、`nexent-mcp.png` 与三个 `nexent-mcp-shenru-*.png` 工具清单、`nexent-skills.png`、`nexent-knowledge.png`、`nexent-agent-prompt.png`、`nexent-agent-tools.png`。完整第 3 题截图为 `docs/screenshots/nexent-conversation-final.png`（round5，会话 42），已实际打开核对，可见展开的执行代码、工具调用和含错误的最终回答。`conversation-round3` 是旧配置的较好单题，`conversation-before` 是旧草稿不可用状态，均保留为历史证据，不替代最终截图。

收尾检查时页面 HTTP 200，14 个 Nexent 及其依赖容器运行，三组 MCP 均 healthy，共享 Ollama 可访问且对话别名实际上下文为 24576。保留 Nexent、慎入 MCP（8901–8903）、共享 Ollama（11434）；不停止他人 Ollama 或本机其他程序。无头截图、测试和本次问答进程均已退出，不设置开机自启。

遗留：本地模型的工具选择、行业参数、取证完整性与事实一致性未达标；图片解析失败而跳过；第 6 题独立会话缺少前题指代；未做物理断网和另一台机器全新部署验证。实际已完成导出/导入结构校验，但不能据此宣称参赛 Agent 稳定可用。

最终交付分支为 `wp/nexent-setup`，中文提交并推送至同名远程分支，不合并 main。实测代码固定在 `04277101330f3521b1d6004f77674adfd93026f0`；之后提交只收拢截图、证据、判读和文档（截图脚本的展开显示也随交付保存），不会冒充重新运行过业务实测。

## 长期评测的会话容量

2026-11-24，原版智能体前 36 道盲测 C 已保存。创建第 37 题的新会话时，运行服务连续对 `PUT /conversation/create` 返回 HTTP 429。受测界面没有显示会话容量提示。对同一账号以每页一条查询会话列表，偏移 999 有一条、偏移 1000 为空，正好达到每用户 1,000 个会话的限制。请求停在创建会话这一步，模型尚未收到第 37 题。可在已经达到上限的测试账号尝试新建一次会话并检查网络响应来复现。

在本机将 `<工作目录>\nexent\deploy\env\.env` 中的 `MAX_CONVERSATIONS_PER_USER` 从 1000 改为 5000。保留全部现有会话，使用原镜像，只对运行服务执行以下命令。部署目录为 `<工作目录>\nexent`。

```powershell
docker compose --env-file deploy/env/.env --env-file deploy/docker/.env.generated -p nexent -f deploy/docker/compose/docker-compose.yml up -d --no-deps --force-recreate --pull never nexent-runtime
```

恢复原限制时可将同一变量改回 1000，再执行上述命令。本次保留 5000，供后续评测和现场演示使用。容器回读值为 5000，镜像 ID 与调整前相同。重建运行服务时，它管理的临时沙箱随旧实例退出，其余常驻容器的 ID 保持一致。主智能体第 12 版的配置与调整前存档一致，新运行服务通过 MCP 握手列出了三个端口上的工具。建议平台在创建会话的界面显示当前用量、上限及 429 的具体原因，并把会话容量与临时请求频率限制分别提示。
