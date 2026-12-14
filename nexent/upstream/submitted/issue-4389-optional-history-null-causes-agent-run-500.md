### Nexent Version

v2.8.5

### Problem Description

A new non-debug `/agent/run` request that omits the optional `history` field fails before inference with HTTP 500 and a `NoneType`-is-not-iterable error. Supplying `history: []` avoids the failure.

### Reproduction Steps

1. Create a new conversation.
2. Call `/agent/run` with `is_debug=false`, omitting `history`.
3. Observe HTTP 500 before model execution.
4. Repeat the same request with `history: []` (and, if needed by the client, `minio_files: []`); the request proceeds.

### Expected Behavior

An optional omitted history field should be treated equivalently to an empty history list, or the schema should reject the request clearly before execution.

### Actual Behavior

The persistence path attempts to iterate `None` and returns HTTP 500.

### Additional Information

The local source investigation points to a request schema where `history` defaults to `None` and a conversation persistence path that reads the attribute without normalizing `None`. A likely fix is `request.history or []` or a list default factory, with contract tests for omitted, `null`, and empty-list input. Raw local traces exist but are not included because they contain project-specific prompts.

### Version note

Observed on the latest release v2.8.5. The `develop` branch has been substantially refactored since then; we have not re-verified this report against `develop`, so please close it if it is already resolved there.

---

中文简述：调用 /agent/run 时省略可选的 history 字段会返回 HTTP 500（遍历 None）；传 history: [] 则正常。建议把省略视为空列表。
