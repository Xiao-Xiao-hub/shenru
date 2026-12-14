# 0001 测试说明与原始结果

## 执行环境

- 日期：2026-11-22
- 代码：GitHub `ModelEngine-Group/nexent` 官方 `main` 的浅克隆，`628b53d66c875094eb6fa1ed3b2dff6590bad9e5`
- 补丁：`nexent/patches/0001-MCP.patch`
- 并行度：未启用并行测试
- 运行模型：未运行模型、未访问平台运行时

## 已执行

| 检查 | 结果 | 原始记录 |
| --- | --- | --- |
| `git apply --check --whitespace=error` | 通过 | `../../evidence/platform/upstream/official-main-and-apply.txt` |
| `git apply --whitespace=error` | 通过 | 同上 |
| `git diff --check` | 通过 | 同上 |
| runtime 容器：core 套件独立进程（v2.8.5） | 25 passed | `../../evidence/platform/upstream/pytest-0001-core-runtime-container.txt` |
| runtime 容器：真实 MCP bridge 独立进程（v2.8.5） | 10 passed, 12.27s | `../../evidence/platform/upstream/pytest-0001-bridge-runtime-container.txt` |
| runtime 容器：迁移 core 套件（develop `4b98b6c`） | 25 passed, 4.98s | `../../evidence/platform/upstream/pytest-develop-core.txt` |
| runtime 容器：迁移真实 MCP bridge（develop `4b98b6c`） | 10 passed, 3.56s | `../../evidence/platform/upstream/pytest-develop-bridge.txt` |
| 两个回归文件一起运行 | collection 失败（既有 core fixture 模块 stub 污染 `smolagents`） | `../../evidence/platform/upstream/pytest-0001-runtime-container.txt` |

## 阻塞详情

宿主 Python 缺少依赖，故改用正在运行的 Nexent v2.8.5 runtime 镜像中的 `/opt/backend/.venv`（`mcpadapt 0.1.19`、`smolagents 1.23.0`、`mcp 1.29.1`）。每次均为 `docker run --rm --network none`，只读挂载源码，未启动服务、未使用 GPU、未并发执行。

两份文件同进程收集失败并非产品代码失败：`test_core_agent_tool_call_robustness.py` 的 fixture 建立了模块 stub，随后 bridge 文件从该 stub 导入 `smolagents.utils` 时缺少 `_is_package_available`。各自独立进程运行均通过，总计 35 passed。

`develop` 是官方默认分支且已重构文件路径。最终可提交补丁为 `0001-MCP-develop.patch`：包含两个生产文件和两份迁移测试；在 `4b98b6c` 的隔离工作树中通过 `git diff --check` 及反向应用检查。不得把 v2.8.5 的 35 passed 误写为 develop 证据；develop 自身已有独立的 25 + 10 通过记录。

## 默认分支复现命令

```bash
python -m pytest -q test/sdk/core/agents/test_core_agent_tool_call_robustness.py
python -m pytest -q test/sdk/core/agents/test_tool_call_bridge_robustness.py
python scripts/check_copyright.py --files \
  sdk/nexent/core/agents/cores/smolagents/core_agent.py \
  sdk/nexent/core/agents/sandbox/execution.py \
  test/sdk/core/agents/test_core_agent_tool_call_robustness.py \
  test/sdk/core/agents/test_tool_call_bridge_robustness.py
```
