# [Bug] Protocol-terminated agent runs can be persisted as `completed` without a machine-readable failure reason

> Local draft only. Not submitted. Search existing open and closed issues before filing.

## Nexent Version

v2.8.5

## Problem Description

When an agent reaches its maximum steps after repeatedly violating the output protocol, the final user-facing message states that execution was safely terminated. However, conversation readback can still persist the assistant status as `completed`.

Clients that use HTTP success and `completed` as a business-success signal can therefore report a false success.

## Reproduction Steps

1. Run an agent configuration that produces repeated invalid output-protocol responses until the maximum step limit is reached.
2. Capture the streamed terminal message and the conversation readback.
3. Compare the protocol-termination message and max-step evidence with the persisted assistant status.

## Expected Behavior

The stream and persisted record should expose a consistent machine-readable terminal state, such as `failed` plus `failure_reason=output_protocol`, or a separate business-success field documented for batch clients.

## Actual Behavior

The textual result indicates protocol termination while the persisted status can be `completed`.

## Additional Information

Observed in a local v2.8.5 evaluation with preserved raw traces. The draft intentionally does not attribute the model's repeated invalid output to a single platform component; the issue is the mismatch between the terminal failure semantics and persisted status. Relevant areas include output-protocol recovery and conversation execution persistence.
