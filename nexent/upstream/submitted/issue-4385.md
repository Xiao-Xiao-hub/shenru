### Nexent Version

v2.8.5 (also reproduced in code on `develop` at 4b98b6c)

### Problem Description

When a CodeAgent calls an MCP tool with positional arguments, the call fails even though the value maps unambiguously to the tool's only (or first) declared input. Small local models (8–9B, served through Ollama) frequently write calls such as:

```python
cite("GB46768-2025#5.9.1.c")
```

instead of `cite(anchor_id="GB46768-2025#5.9.1.c")`. `MCPAdaptTool` only accepts keyword arguments, so the call is rejected. The error the model then receives is a long traceback (about 3,000 characters in our runs) whose only useful information is the last line, and it does not say which parameter names are expected. In our runs the model kept retrying the same positional call until it ran out of steps.

### Reproduction Steps

1. Register any MCP server whose tool has a single required string input (for example `anchor_id`).
2. Bind the tool to an agent and use a small local model (we used `qwen3:8b` and `qwen3.5:9b` via Ollama's OpenAI-compatible API).
3. Ask a question that leads the model to write `tool("value")` in its `<code>` block.
4. Observe that the tool call fails at the MCP adapter, and that the memory step contains the full traceback rather than an actionable hint.

### Additional Information

Expected behavior: positional values for an `MCPAdaptTool` are mapped to the declared input names in order (only when unambiguous; conflicting or excess arguments should still fail as before), and when a tool call does fail, the model receives a short message with the tool name, its parameter names and a keyword-argument example, while the full traceback stays in the execution log.

A fix with regression tests is in a pull request that will reference this issue.

---

中文简述：小模型调用 MCP 工具时常不写参数名（`cite("…")`），适配器只接受关键字参数而直接失败，返回给模型的是约 3000 字的堆栈，没有告诉它该怎么改，模型会原样重试到步数用完。建议：在无歧义时把位置参数按声明顺序对上参数名；失败时只给模型一句带参数名和示例的提示，完整堆栈留在日志里。
