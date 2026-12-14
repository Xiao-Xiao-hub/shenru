# Nexent v2.8.5 工具调用稳健性补丁

本次交付用于“慎入”通过 Nexent CodeAgent 调用 MCP 工具的场景。补丁只改善工具参数兼容和错误反馈，不改变模型执行模式，不改提示词，不调用模型，不上线。验收范围是单元测试、真实适配器的受控调用和热替换脚本预演；不将这些结果当作真实模型九题复测或线上验收。

## 交付与基线

- Nexent 独立工作区为 `<仓库目录>`，本地分支为 `shenru/tool-call-robustness`。
- 基线标签为 `v2.8.5`，提交为 `628b53d66c875094eb6fa1ed3b2dff6590bad9e5`。
- 邮件补丁位于本仓库 `nexent/patches/`，另有原样导出目录 `<工作目录>\exports\nexent-patches\`。
- 交付仓库工作区为 `<仓库目录>`，分支为 `wp/nexent-patch`。只推送此分支到 私有研发仓库，没有向 Nexent 远端 push，也没有创建 issue、PR 或公开 fork。
- 脚本为 `ops/nexent/apply_patch.ps1`。本次仅执行 `-WhatIf`，没有真正替换或重启容器。
- 提交作者使用 GitHub noreply 邮箱，通过 `git -c user.name=... -c user.email=... commit` 设置，避免改动共享仓库的持久身份配置。

最终提交、补丁哈希、测试输出和容器运行时间见本文末尾的交付证据以及 `nexent/patches/evidence/`。

## 问题与原始证据

原始记录为 `<仓库目录>\nexent\transcripts\round3\02.json`。本次只读取，没有改动此目录。

该记录的 `events` 数组以零为起点计数，第 101、168、235 项均为 `warning`，每条内容长 3025 个字符。对应动作是 `print(cite("GB46768-2025#5.9.1.c"))`，错误末行是：

```text
RuntimeError: Local tool bridge request failed: tool cite does not support multiple positional arguments or combined positional and keyword arguments
```

警告包含 `Cell In[4]`、`_nexent_call_host_tool` 和多层 urllib 调用栈。重复记录说明模型再次提交了相同的失败调用。该证据证明参数形态不兼容和反馈冗长，不能据此保证补丁后真实模型一定完成所有问题。

定向查阅了现有开源依赖 [mcpadapt 的 SmolAgents 适配器](https://github.com/grll/mcpadapt/blob/main/src/mcpadapt/smolagents_adapter.py)，并以运行容器中实际安装的 `mcpadapt 0.1.19`、`smolagents 1.23.0` 源码为实现依据，没有引入额外框架。在线主分支会变化，本补丁只针对上述实际版本验证。

## 实际调用链与改动一

`managed_mcp.py` 的 `ManagedMCPToolCollection` 使用 `mcptools` 建立连接，再由 `SmolAgentsAdapter.adapt` 生成 `MCPAdaptTool`，最后包装为托管调用并组成 `ToolCollection`。适配器的 `forward(*args, **kwargs)` 只接受关键字调用或一个完整参数字典；单个字符串位置参数也会被拒绝，报错中的“multiple”容易让读者误解。

`nexent_agent.py` 创建 MCP 工具后应用工具参数与用户上下文。`_nexent_execute_on_host` 同时标记 local、builtin 和 mcp 工具，因此本补丁不使用此标记识别 MCP。`tool_user_context.py` 会隐藏模型不应填写的身份字段，在执行时注入可信上下文。

CodeAgent 已在 `core_agent.py::_wrap_tool_for_observer` 包装实际工具的 `forward`。本地解释器调用此工具；沙箱中的代理通过 `_ToolBridge._invoke_tool` 回到宿主，最终也调用同一个工具。因此在这里转换参数，能同时覆盖两条执行路径，并直接复用现有观察事件，而无需修改第三方依赖或工具加载流程。

新增 `_is_mcpadapt_tool` 检查实例 MRO 中类的模块是否为 `mcpadapt.smolagents_adapter`、类名是否为 `MCPAdaptTool`。这个身份在 managed/user-context 等实例方法包装之后仍然存在。单纯查看 `forward` 是否有 `*args` 无法判断语义，`_nexent_execute_on_host` 也不能可靠区分工具来源；类身份是本版本更窄的判断依据。

新增 `_normalize_mcp_call_arguments` 按模型可见 `tool.inputs` 字典顺序，将可接受的位置参数映射成关键字。先转换，后发工具事件，再调用原始 `forward`，让成功调用的界面参数与实际参数一致。冲突调用仍显示原位置值，避免被同名关键字值覆盖。MCP 的完整 Mapping 参数对象在界面中按其键值展示。

保持不变的行为如下：

- 一个 Mapping 位置参数且没有关键字参数时原样透传；转换层保留该对象身份，不擅自变成普通关键字调用。下游适配器原本是否接受某种 Mapping 子类，仍由下游决定。
- 位置参数超过声明个数、位置参数与关键字参数重名时，不转换，原 `forward` 的异常类型和文字保持原样。
- 无 `inputs`、`inputs` 不是字典或空字典无法容纳位置参数时，不转换。
- 真实签名的本地 Python 工具不转换，包括只能按位置传参的函数；宿主执行标记不改变这一判断。
- 用户上下文仍通过原包装器注入，不把隐藏字段恢复到模型参数说明。

## 改动二：模型短提示与排错详情分开

错误进入模型上下文的边界是 `CoreAgent._step_stream` 执行代码后的异常处理。这里原先直接以 `str(e)` 构造 `AgentExecutionError`；循环把它保存到 `ActionStep.error`，后续上下文将错误作为该步的观察内容，`nexent_agent.py` 也用它发 `warning`。

补丁仍只改两个产品模块：

1. `core_agent.py` 的工具包装器给原异常附上工具名后原样重新抛出。`_tool_failure_hint` 识别直接工具异常，以及本地解释器保留的异常链。只有外层错误确实包含该工具异常的末尾描述时才缩短，防止把捕获工具错误后新发生的普通 Python 错误误标为工具错误。
2. `sandbox.py` 的代理在桥接错误文字中加入 `[工具名]`。HTTP 失败、传输失败和带 error 的返回体均包含名字，不新增事件字段，不改变桥接 JSON 的字段结构。宿主异常经过远程序列化丢失 Python 属性时，仍可识别工具。
3. `_step_stream` 对识别出的工具错误，构造“原错误末行、声明参数及必填/可选、关键字重试示例”的提示，然后才创建模型记忆里的 `AgentExecutionError`。非工具 Python 错误继续走原处理。

中文示例为 `工具 cite 调用失败：bad anchor。该工具的参数：anchor_id (必填)。请使用关键字参数重试，例如 cite(anchor_id=...)。`。语言使用已有 `CoreAgent.lang`，`zh` 输出中文，其余使用英文；没有新增语言配置，也没有修改 `core/prompts/zh` 或 `en` 模板。参数的可选性沿用 smolagents 工具 schema 的 `nullable` 约定。

完整执行异常通过 `traceback.format_exc()` 保留，经过现有输出检查后写入 `model_call` 日志和现有 `EXECUTION_LOGS` 界面事件，不赋给 `memory_step.observations` 或模型错误文本。原桥接处理器仍记录宿主工具异常的完整日志。前端已有 `attachExecutionLogsToTool` 将详情挂到工具结果，`tool-fallback.tsx` 使用可展开组件展示结果，因此无需增加事件协议或改前端。实际浏览器的展开交互没有在本次上线验证。

原有部分 stdout 仍作为观察保留。超时、取消和工具输入拒绝继续优先走原有处理，不变成普通重试提示。

## 容器与 SDK 位置

以下结果来自只读的 `docker exec <容器> python -c "import nexent, os; print(os.path.dirname(nexent.__file__))"` 及启动命令检查。

| 容器 | SDK 安装位置 | 本补丁是否默认替换、重启 |
| --- | --- | --- |
| nexent-runtime | `/opt/backend/.venv/lib/python3.11/site-packages/nexent` | 是，但本次只预演 |
| nexent-config | 同上 | 否 |
| nexent-northbound | 同上 | 否 |
| nexent-mcp | 同上 | 否 |
| nexent-data-process | 同上 | 否 |
| nexent-runtime-sandbox | `/usr/local/lib/python3.11/site-packages/nexent` | 否 |
| nexent-web | 没有可执行的 Python；未发现 Python SDK 执行路径 | 否 |

`nexent-runtime` 启动 `backend/runtime_service.py`，加载 `apps.runtime_app` 的智能体运行路由，后续执行 Nexent 智能体。沙箱容器启动的是 Jupyter kernel gateway，执行由 runtime 生成并发送的代理代码；修复代理生成器需要替换 runtime 中的 `sandbox.py`，不是直接修改沙箱容器中的同名模块。其余容器虽安装 SDK，但不是这条智能体执行路径，不为了包文件一致而重启它们。

脚本每次执行都实时查询目标容器的 SDK 位置，不把以上探测路径硬编码为写入目的地。默认只选择 `nexent-runtime`；另一个部署有独立 runtime 副本时，可显式传入 `-ContainerName`。本次没有验证其他部署拓扑。

## 如何套用与还原

邮件补丁可用 `git am` 套到以指定基线建立的新工作区。不要在当前部署源码树或另一个会话的工作区内操作。例如：

```powershell
git -C <工作目录>\nexent worktree add <仓库目录> -b review/tool-call-robustness v2.8.5
$patch = Get-ChildItem <工作目录>\exports\nexent-patches\*.patch
git -C <仓库目录> -c user.name=<作者> -c user.email=<作者邮箱> am $patch.FullName
```

本机已有交付的补丁工作区，无需重复套用。先预演：

```powershell
pwsh -NoProfile -File <仓库目录>\ops\nexent\apply_patch.ps1 -WhatIf
```

`-WhatIf` 会检查源码提交和改动范围、读取容器运行状态及安装位置，打印每个备份来源、备份路径、替换来源和容器目标，以及需要重启的容器。它不会创建备份目录、复制文件或重启容器。

将来选择实际应用时，运行相同命令但去掉 `-WhatIf`。脚本先完成所有原文件备份，再写入容器，最后只重启目标容器。备份位于 `<工作目录>\run\nexent-patch-backup\<时间戳>\`，含原文件、原文件 SHA256、容器安装路径和补丁提交的 `manifest.json`。本次没有执行这一步。

恢复必须明确指定当次备份，先预演再操作：

```powershell
pwsh -NoProfile -File .\ops\nexent\apply_patch.ps1 -Revert -BackupPath <工作目录>\run\nexent-patch-backup\<时间戳> -WhatIf
# 以下命令是以后人工决定还原时使用，本次未执行。
pwsh -NoProfile -File .\ops\nexent\apply_patch.ps1 -Revert -BackupPath <工作目录>\run\nexent-patch-backup\<时间戳>
```

恢复前会校验备份哈希和当前 SDK 安装路径，然后还原清单中的原文件并只重启这些容器。若替换或重启中途失败，脚本保留备份并报告还原位置，不宣称自动恢复成功。热替换不更新镜像，容器重建会丢失容器内修改；这正是临时验证补丁的操作方式，不是镜像发布方案。实际重启可能中断运行中的智能体任务，应在以后选定的操作时机执行。

## 测试方式与范围

使用任务允许的方式 (a)：运行当前使用的 runtime 镜像的一次性容器，挂载独立工作区，不挂载 Docker socket，不连接生产数据库，不调用 Ollama 或任何模型。镜像 ID 为 `sha256:70ae71199ab47e9b401a6536f5add2d1fc9403e67fd3876cbc509ffefd860e85`。Python 为镜像中的 `/opt/backend/.venv/bin/python`（3.11），pytest 已安装，无需额外安装依赖。

每次只有一个 pytest 进程和一个一次性测试容器，使用 `--memory 1g --cpus 1` 控制资源；没有 xdist 并行。统一命令形式为：

```powershell
docker run --rm --memory 1g --cpus 1 --entrypoint python `
  -v <仓库目录>:/work -w /work `
  ccr.ccs.tencentyun.com/nexent-hub/nexent:v2.8.5 `
  -m pytest -c test/pytest.ini <测试文件列表> -q --tb=short -p no:cacheprovider
```

新增 `test_core_agent_tool_call_robustness.py` 沿用现有 CoreAgent 夹具，检查单个/多个位置参数、无冲突混用、冲突和超量时的原异常、Mapping 对象身份、缺失或不合法的 inputs、本地真实签名不受影响、重复包装、中文/英文提示、非工具错误保持原样，以及实际 `_step_stream` 写入模型观察与发出界面详情的区别。

新增 `test_tool_call_bridge_robustness.py` 使用真实 mcpadapt 和本地 Python 解释器，验证参数转换与隐藏用户上下文的配合、原生冲突错误、真实解释器异常链、生成代理经 `_invoke_tool` 往返调用，以及 HTTP/传输/错误返回体三种失败。测试在外部网络边界使用受控替身，不启动真实 MCP 服务或 Jupyter；原有桥接生命周期测试另外覆盖桥接生命周期。

CoreAgent 的既有测试在模块级注册依赖模拟对象，真实适配器测试不能和这组模拟夹具混在同一个 pytest 进程内。两组分别顺序运行，均为单进程。原有测试范围为 `test_core_agent.py`、`test_core_agent_planning.py`、`test_core_agent_final_answer_stream.py`，以及本目录下全部 `test_sandbox*.py`。

正式 D1-D5 边界已评估：现有 `AGENT-CALLABLE-D3-001` 需要真实智能体、模型及远端调用，`AGENT-HISTORY-D3-001` 检查真实运行历史；本次任务明确禁止模型调用和上线，因此没有运行这些用例，也没有将 UT 当作正式 D3 通过。按限定范围，不新增登记体系、SPEC 文件或测试编排流程，分析与证据统一保存在本文。

## 已知限制

- 识别依赖 mcpadapt 0.1.19 的类身份和 smolagents 的 schema 约定；升级依赖或更换适配器后需要重新核实。未识别工具保留原执行方式，不猜测其参数语义。
- 原观察包装只覆盖发出工具事件的可见工具；平台内部设置 `emit_tool_event=False` 的工具不在本次转换范围。当前 MCP 工具走可见工具包装路径。
- 工具输入名的排列来自字典声明顺序，这沿用现有观察函数的约定，不能替代 MCP 服务自身的语义校验。
- 新代理能识别桥接失败的工具名。未重建的旧代理代码没有这一标记，仍保留原错误文本；实际应用后应创建新的智能体运行验证。
- 日志中保留完整执行异常，界面沿用现有详情挂载逻辑。并行调用时的详情关联仍遵循现有工具事件逻辑；本次未做浏览器及并行模型实测。
- 工具超时/取消/输入拒绝原有专用处理不变；本次没有改变这些行为。
- 未实际执行热替换、重启和还原，没有验证重启后的服务健康状态，也没有进行原九题的真实模型复测。

## 上游建议草稿（未发送）

### 中文标题

改善 CodeAgent 对 MCP 位置参数的兼容，并向模型提供简短工具错误提示

### 中文正文

在 Nexent v2.8.5 和 mcpadapt 0.1.19 下，小模型可能生成 `cite("anchor")`。MCPAdaptTool 拒绝字符串位置参数，但 `cite(anchor_id="anchor")` 可以正常调用。沙箱桥接会把失败扩展成长调用栈，模型可能原样重复调用。

建议在本地解释器与沙箱宿主桥接共享的工具 forward 包装边界，按模型可见 inputs 的声明顺序，将有效位置参数映射为关键字参数，并仅对明确识别的 MCP 适配器生效。一个 Mapping 参数原样透传；冲突、超量、缺少 schema 的调用保留原行为；本地 Python 工具保留真实签名语义。

建议让工具错误进入模型观察时仅包含最后一条错误、参数名和关键字调用示例，同时在日志及现有执行详情中保留完整异常。普通 Python 错误、取消、超时及输入拒绝继续走原处理。候选实现只修改两个产品模块，并附参数边界、真实适配器、本地解释器及桥接代理测试。实际模型和部署效果仍需要独立验证。

### 英文标题（英文草稿）

Normalize MCP positional arguments for CodeAgent and provide concise actionable tool errors

### 英文正文（英文草稿）

With Nexent v2.8.5 and mcpadapt 0.1.19, a small model may emit `cite("anchor")`. MCPAdaptTool rejects this positional string while `cite(anchor_id="anchor")` works. The sandbox bridge expands the failure into a long traceback, after which the model may repeat the same call.

Consider normalizing valid positional arguments in the shared host-side forward wrapper, using the declaration order of model-visible inputs and restricting the behavior to identified MCP adapter instances. Preserve a single Mapping argument, conflicting or excess arguments, missing schemas, and native Python tool signatures.

For identified tool failures, the next model observation should contain the final error line, declared parameter names, and a keyword-call example. Retain full execution details in logs and the existing expandable UI output. Keep ordinary Python errors, cancellation, timeouts, and input refusals on their existing paths. The candidate changes two product modules and adds argument-boundary, real-adapter, local-interpreter, and generated-proxy tests. Live-model and deployment validation remain separate.

## 最终交付证据

Nexent 本地补丁提交为 `2d4d0e02b4fa8988d2360a7f6a4d4ca2f09ac679`。导出文件为 `0001-MCP.patch`，导出目录与交付目录的文件 SHA256 相同，均为 `D634C3F492CFB5FD4F7C92E9353A1CA5AE7E9D0788354A1826A9167288234FEA`。用指向独立临时索引的 `git read-tree v2.8.5` 和 `git apply --cached --check` 验证可直接套用；另用补丁工作区的 `git apply --reverse --check` 验证反向匹配。两项只检查，没有改动源码工作区。

实际测试输出的最后几行如下，完整日志保留在 `nexent/patches/evidence/`：

```text
# new-core-tests-final.txt
25 passed in 3.70s
# new-bridge-tests-final.txt
10 passed in 9.20s
# existing-core-tests.txt
6 failed, 204 passed in 9.15s
# existing-sandbox-tests.txt
1 failed, 436 passed, 5 skipped in 52.32s
# baseline-core-tests.txt：挂载未修改 v2.8.5 的两个源码文件
6 failed, 204 passed in 7.36s
# baseline-hardlink-test.txt：挂载未修改 v2.8.5 的 sandbox.py
1 failed in 1.66s
```

新增 35 项全部通过。原有相关测试合计 640 项通过、7 项失败、5 项跳过。以下失败均在未修改基线上复现，没有纳入本次修复：

| 原有失败用例 | 实际错误与基线结果 |
| --- | --- |
| `test_final_verification_skips_llm_for_greeting` | `_VerificationResult() takes no arguments`；基线相同 |
| `test_final_verification_pass_message_explains_reason` | 同上 |
| `test_verification_feedback_does_not_count_as_tool_error` | 同上 |
| `test_llm_verifier_ignores_non_required_evidence_and_tool_error_failures` | 同上 |
| `test_managed_agent_call_injects_only_dynamic_workspace_paths` | 委派任务渲染返回 MagicMock 而不是预期文本；基线相同 |
| `test_call_forwards_metadata_to_sub_agent_run` | 同上 |
| `test_rejects_damaged_existing_identity[hardlink]` | `os.link` 从 `/root/tls-tests-...` 到 Windows 挂载的 `/work/.pytest-tmp/...`，报 `Invalid cross-device link`；基线相同 |

前六项属于 `test_core_agent.py`。5 项跳过是原 `test_sandbox.py` 中需要 Docker daemon 的集成用例；一次性测试容器未挂 Docker socket，不能据此宣称这些集成检查通过。CoreAgent 两个新增流测试最初因现有模拟依赖没有提供真实异常类型而失败，补齐新增测试自己的异常夹具后通过；未修改原测试或绕过产品分支。

新增测试之外只运行了上述被改模块的原有测试。`scripts/check_copyright.py` 对四个修改/新增 Python 文件检查通过，`git diff --check` 通过。最终源码差异为：

```text
 sdk/nexent/core/agents/core_agent.py               |  87 +++++++++-
 sdk/nexent/core/agents/sandbox.py                  |   6 +-
 .../agents/test_core_agent_tool_call_robustness.py | 177 +++++++++++++++++++++
 .../agents/test_tool_call_bridge_robustness.py     | 127 +++++++++++++++
 4 files changed, 392 insertions(+), 5 deletions(-)
```

`apply_patch.ps1 -WhatIf` 实际输出列出了 `nexent-runtime` 下的 `core_agent.py` 与 `sandbox.py`，目标安装根目录为 `/opt/backend/.venv/lib/python3.11/site-packages/nexent`，预演备份目录为 `<工作目录>\run\nexent-patch-backup\20261117-185942-710\`。最后两行是：

```text
备份清单：<工作目录>\run\nexent-patch-backup\20261117-185942-710\manifest.json
预演结束：未创建备份、未写入容器、未重启容器。
```

随后以 `Test-Path` 确认该预演备份目录不存在。`-Revert -WhatIf` 使用 `<工作目录>\run\nexent-patch-evidence\revert-fixture` 中明确标注的测试清单和基线文件，验证了备份哈希、SDK 实时路径及两条还原计划；该夹具不是容器真实备份，未用于实际还原。PowerShell 语法解析也通过。

任务开始时读取的 15 个既有容器的 `Name|Id|StartedAt|RestartCount` 已从工具回执保存到 `containers-before.txt`，结束复查保存为 `containers-after.txt`。逐行比较完全相同，包括原本重启计数为 3 的 data-process 和为 9 的 auth 容器，它们的计数没有增加。`docker ps` 结束时的部分原始输出为：

```text
nexent-runtime-sandbox\tUp 2 hours
nexent-config\tUp 2 hours
nexent-runtime\tUp 2 hours
nexent-northbound\tUp 2 hours
nexent-mcp\tUp 2 hours
nexent-data-process\tUp 2 hours
nexent-web\tUp 2 hours
```

`nexent-runtime` 的启动时间前后均为 `2026-11-17T08:30:37.645434179Z`，`nexent-runtime-sandbox` 前后均为 `2026-11-17T09:20:08.164750688Z`。完整 15 个容器的 `docker ps` 输出见 `docker-ps-after.txt`。现有部署源码树保留任务开始前的五项部署文件修改，本次没有改动它们。
