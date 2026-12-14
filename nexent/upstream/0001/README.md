# 0001：MCP 工具位置参数与错误提示

本目录是仅本地的上游贡献准备材料，未 fork、未推送、未创建 Issue 或 PR。

## 候选 PR

- 建议目标分支：`develop`。2026-11-22 以 `git ls-remote --symref` 核验官方 HEAD 指向 `develop`（`4b98b6c`）；提交前仍应再次同步。
- 建议提交信息：`🐛 fix MCP positional tool calls and concise retry hints`
- 补丁来源：`../../patches/0001-MCP.patch`，原始提交基点为 v2.8.5 的 `628b53d`。
- 默认分支补丁修改 `sdk/nexent/core/agents/cores/smolagents/core_agent.py` 与 `sdk/nexent/core/agents/sandbox/execution.py`，另加两个回归测试文件。v2.8.5 原版对应 `core_agent.py` 与 `sandbox.py`。

## 已完成的本地验证

2026-11-22 使用 GitHub 官方远端查询：`HEAD -> develop=4b98b6cde11c895e4f982857417476d802bc2bd0`，`main=628b53d66c875094eb6fa1ed3b2dff6590bad9e5`。在官方 `main` 浅克隆中，以下命令均成功：

```powershell
git apply --check --whitespace=error ..\\..\\..\\patches\\0001-MCP.patch
git apply --whitespace=error ..\\..\\..\\patches\\0001-MCP.patch
git diff --check
python -m pytest test/sdk/core/agents/test_core_agent_tool_call_robustness.py -q
```

真实 SDK 依赖验证使用现有 v2.8.5 runtime 镜像的一次性、无网络容器，源码只读挂载；两个套件必须分开启动 Python 进程，结果为 core 25 passed、真实 MCP bridge 10 passed。原始命令输出在 `../../evidence/platform/upstream/`。

默认分支 `develop` 已文件重构；最终贡献入口是 `0001-MCP-develop.patch`，包含生产代码与两份迁移后的回归测试。该补丁在 `4b98b6c` 检出中通过 `git diff --check` 与反向应用检查；两套迁移回归以独立进程串行通过（core 25 passed、真实 MCP bridge 10 passed）。

## 上游规则摘录

新增或修改的 Python 文件必须包含版权头，提交信息遵循类型图标惯例。PR 写明改动、测试和关联问题，受保护分支需要 Code Owner 审查、至少两项批准及 CI 通过。[上游贡献指南](https://github.com/ModelEngine-Group/nexent/blob/4b98b6cde11c895e4f982857417476d802bc2bd0/CONTRIBUTING.md)

指南要求贡献者阅读协议。官方页面列出贡献者应接受的两项条件，涉及许可日后调整及贡献代码用于商业用途。所查指南、许可页和该提交的公开工作流均未列出单独签署 CLA 的步骤。提交人须自行确认接受条款，个人签署状态未核验。[上游许可与贡献条款](https://modelengine-group.github.io/nexent/en/license)

参见 [中文 PR 正文](pr-body.zh-CN.md)、[English PR body](pr-body.en.md) 与 [测试说明](test-plan.md)。
