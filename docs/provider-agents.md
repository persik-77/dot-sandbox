# Provider 0.12.0: contracts and limitations

## Queue steering

On a bound request with an explicit `Idempotency-Key`, send the full corrected user turn with the same client and binding, a new idempotency key and `X-Dot-Supersede: old-request-id`. The server only replaces a still-waiting user turn in that scope. It appends the replacement to the queue. The original gets a not-submitted cancellation. If it is already admitted, missing or belongs to a different conversation, expect HTTP 409. On queue saturation wait and check status. This cannot undo a tool action, interrupt a running model or guarantee that the replacement will succeed. Do not retry the original. Clients must opt in; a native Hermes steer arriving in the next message is still just a normal history update.

## Hermes

On `/hermes/v1/chat/completions`, top-level `reasoning_effort: none` from Hermes 1.1 without nested effort now leaves effort selection to Auto or the requested preset. Explicit conflicting levels still fail. Updated or compacted history cannot resume a helper by topic alone. An exact shared prefix and settings are required. On an oversized tool envelope, identical long descriptions can be represented once with the exact list of tool names; parameters and authoritative validation remain unchanged.

`DOT_GREETING_SYSTEM_SHA256` is optional and disabled by default. Set only to the SHA-256 of an exact UTF-8 boilerplate system prompt you have reviewed and agree to omit for an isolated greeting. Never pin prompts containing essential constraints. Only a system message followed by one plain recognized greeting in Auto without tools is eligible. No memory, attachments, task/resume or title shortcuts. Dot must generate an accepted labeled answer itself. Not a cache. Keep DOT_HERMES_FAST off if you need exact rather than legacy prefix matching.

## Timing

Use `python provider/client_profile.py --server provider.jsonl` on private server timing logs. It aggregates durations, skips incomplete records and does not print prompts. These timings do not establish client latency. Without --server, supply JSONL rows with phase (before/after), route (hermes/api/dot), scenario (greeting/ordinary/followup/difficult), warm (boolean), index (1..10), ok and monotonic_ms containing received, client and finish. Optional timestamps: submitted, visible, tool_ready, tool_sent, helper_end, parent_received. Keep one monotonic clock per row. Do not treat role events as text. Unknown stages are omitted. Only 10 complete trials qualify for each median gate. The observer sees the parent DOM, not private helper reasoning. A single final chunk is not incremental streaming.
