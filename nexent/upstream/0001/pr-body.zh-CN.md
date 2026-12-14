## 标题

🐛 修复 MCP 工具位置参数调用，并提供简洁的重试提示

## 目标分支

官方默认分支 `develop`（2026-11-22 核验为 `4b98b6c`）。原 v2.8.5 补丁适用于 `main`/v2.8.5；`develop` 已文件重构，随附单一可应用补丁 `0001-MCP-develop.patch`，含生产代码和迁移后的测试。

## 改动说明

当模型在 CodeAgent 代码中以位置参数调用 `MCPAdaptTool` 时，将位置参数按适配器声明的输入字段名转换为关键字参数。仅对 `mcpadapt.smolagents_adapter.MCPAdaptTool` 生效；本地 Python 工具、映射参数和冲突/超额参数保持原有行为。

同时：

- 让 observer 记录的工具参数与实际调用参数一致；
- 给本地工具桥接失败带上工具名；
- 仅在可确认的工具失败场景向模型提供参数清单和关键字重试示例；
- 将完整 traceback 保留在执行日志，不写入记忆步骤的简短错误文本。

## 原因与影响

MCP 工具的 schema 是具名字段，而代码代理可能产生 `tool("value")` 形式。此前该形式在适配器处失败，模型只能看到较长且缺少可行动提示的错误。改动保持非 MCP 工具和无效调用的异常语义，减少工具失败后的无效重试。

## 测试

- 在官方 `main` 的干净浅克隆（`628b53d`）中，原补丁通过 `git apply --check --whitespace=error` 和 `git diff --check`。
- 一次性、无网络的 runtime 容器以真实 SDK 依赖串行运行：core 套件 25 passed；真实 MCP bridge 套件 10 passed。
- 两份文件同时收集会受既有 core fixture 的模块 stub 污染而失败，故以两个独立 Python 进程串行执行；详见测试说明。`develop` 迁移后同样获得 core 25 passed、真实 MCP bridge 10 passed。

```bash
python -m pytest -q test/sdk/core/agents/test_core_agent_tool_call_robustness.py
python -m pytest -q test/sdk/core/agents/test_tool_call_bridge_robustness.py
```

## 兼容性与范围

无 API、数据迁移或配置格式变更。改动只影响 MCP adapter 的位置参数调用路径及其错误提示。

## 提交前检查

- [x] 已在 `develop@4b98b6c` 迁移并验证两组回归测试
- [x] 四个改动文件通过上游版权头检查
- [ ] 核验 Contributor Agreement 状态
- [ ] 关联或创建对应问题（如维护者要求）
