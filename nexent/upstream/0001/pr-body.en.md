## Title

🐛 Fix positional MCP tool calls and provide concise retry hints

## Target branch

The official default branch is `develop` (verified as `4b98b6c` on 2026-11-22). The original patch applies to v2.8.5/main; develop has moved the relevant files. `0001-MCP-develop.patch` is the single applicable patch and includes both production code and migrated tests.

## Summary

When generated CodeAgent code calls an `MCPAdaptTool` with positional values, map those values to the input names declared by the adapter. The normalization is limited to `mcpadapt.smolagents_adapter.MCPAdaptTool`; local Python tools, mapping arguments, and conflicting or excessive arguments retain their existing behavior.

This also keeps observer arguments aligned with the effective invocation, includes the tool name in local bridge failures, and gives the model a short parameter-aware retry hint only for identified tool failures. Full tracebacks remain execution-log detail rather than memory-step error text.

## Motivation

MCP schemas use named fields, while generated proxy code can emit `tool("value")`. That form previously failed at the adapter and left the model with a long, non-actionable error. The change preserves native exception behavior for invalid and non-MCP calls while making a recoverable MCP failure actionable.

## Tests

- Applied cleanly to a fresh shallow clone of official `main` at `628b53d` with `git apply --check --whitespace=error`; `git diff --check` also passed.
- A one-shot, network-isolated runtime container with real SDK dependencies ran the suites serially: core **25 passed** and real MCP bridge **10 passed**.
- Collecting both files in one Python process fails because an existing core fixture stubs modules and contaminates `smolagents`; the suites were therefore run in isolated Python processes. The migrated develop suites also passed: core 25 passed and real MCP bridge 10 passed.

```bash
python -m pytest -q test/sdk/core/agents/test_core_agent_tool_call_robustness.py
python -m pytest -q test/sdk/core/agents/test_tool_call_bridge_robustness.py
```

## Compatibility

No API, data migration, or configuration-format change. The behavior change is restricted to MCP adapter positional calls and their error presentation.

## Pre-submission checklist

- [x] Port both suites to `develop@4b98b6c` and run each in its own process
- [x] Verify the upstream copyright headers in all four changed files
- [ ] Confirm Contributor Agreement status
- [ ] Link an issue if maintainers request one
