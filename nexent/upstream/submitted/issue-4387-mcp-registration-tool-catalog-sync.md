### Improvement Description

On Nexent v2.8.5, registering an MCP server and successfully listing it through the MCP endpoint does not by itself make its tools appear in the agent-bindable tool catalog. A separate tool scan/synchronization step is required.

This makes API integrations easy to misread: “connection succeeded” can be interpreted as “an agent can use the tools,” although `/tool/list` remains incomplete until synchronization finishes.

### Reproduction Steps

1. Register a new reachable MCP server through the management API.
2. Verify that the MCP list and MCP tool-list endpoint report the server and its tools.
3. Read the general agent tool catalog.
4. Run the documented tool scan/synchronization action.
5. Read the general tool catalog again; the MCP tools now appear and can be bound.

### Expected Behavior

The registration result or a documented status endpoint should state whether discovery/synchronization is complete and whether the tools are bindable.

### Actual Behavior

Registration and MCP-level listing can succeed while the agent tool catalog has not yet been synchronized.

### Proposed Improvement

Either make registration/discovery/catalog synchronization an explicit atomic workflow, or return a synchronization status and next-action link in the registration response. Document all required steps and their success criteria.

### Additional Information

Observed against local v2.8.5 integration. Relevant code areas previously identified are MCP registration and tool-catalog configuration services. This draft deliberately omits credentials, server URLs, and tenant data.

### Version note

Observed on the latest release v2.8.5. The `develop` branch has been substantially refactored since then; we have not re-verified this report against `develop`, so please close it if it is already resolved there.

---

中文简述：MCP 服务注册成功、也能列出工具，但要再执行一次工具扫描/同步，工具才会出现在可绑定给智能体的目录里；建议注册结果里返回同步状态，或把注册与同步做成一个明确的流程。
