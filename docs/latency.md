# Provider performance and recovery

### Controlled Hermes trials

In Hermes speed mode, read hints and Medium reuse are on by default. Set either to `0` to disable. Phase logging is off by default. Change only one switch at a time:

- `DOT_PHASES=1`: logs provider-side milliseconds from HTTP handling through completion. `wait_visible` includes transport and the wait for usable output; it does not measure model compute alone. `commit` ends before client rendering. Missing or out-of-order boundaries and multi-round schema exchanges produce null phases. Measure CLI start, first text and end separately, never add overlapping intervals.
- `DOT_READ_HINTS=1`: preload an available read or search schema for an explicit short file request in English or Russian. Does not execute a tool or change its authorization.
- `DOT_KEEP_MEDIUM=1`: keep an existing Medium Auto helper for a simple Low follow-up only on matching history and settings. Explicit model selections are unchanged.

Alternate stable and candidate in both orders on the same isolated browser, using equivalent new Hermes sessions, identical instructions, tools and prompts. Compare time to first text and completion, correctness, errors and worst cases per scenario. Do not mix fresh direct and shared helper results or count failed requests as fast responses.

Use `dot-auto` with a single plain user message, no tools, history or formatting options. Examples: `Convert 42 minutes to seconds`, `Translate apple to Russian`, `What does HTTP stand for?`. The limited public vocabulary and conversion templates are in provider/auto_route.py. An answer must match the expected public value with its `[Dot direct]` label. The parent still has to answer. This is not a cache or arbitrary translation service. Open-ended or contextual questions need an isolated helper. Explicit model choices are not rerouted.

For Hermes only, an operator may explicitly approve skipping ONE exact, reviewed system boilerplate for these bounded messages using `DOT_FAST_PUBLIC_SHA256` (lowercase hexadecimal SHA-256 of exact UTF-8 bytes). Never pin instructions you need enforced, private context, or a changing prompt. This is separate from the greeting setting. Unset by default. Keep the legacy DOT_HERMES_FAST off to require exact matching.

Browser transport waits up to 180 seconds for first progress and gives growing tagged text a further 90 seconds of idle time, capped by `DOT_REPLY_LIMIT` seconds since submission (default 300, range 120–600). The hard limit overrides the first wait. Raise the client timeout accordingly, accounting for preparation and queueing. Cancellation and ambiguous-delivery fences still apply. The limit does not reset when a client reconnects.

For text-only recovery set a unique binding and Idempotency-Key **before** sending, keep storage enabled and use the exact same request and owner headers. If the connection drops, check GET /v1/requests/<id>. For a completed stored response, repeat the same body with `X-Dot-Replay-Only: 1`. This version refuses to submit missing results. Never use this header on older servers that could ignore it. This does not restore expired, unrecorded or ambiguous results. Inspect an unknown turn in the original UI; do not blindly resend.

DOT_PROVIDER_TRACE=1 adds counts of observed prefixes and emitted text deltas, and flags for early display and verified helper evidence. A growing parent response does not authenticate a child. Without a trusted callback the direct helper channel is unverified. No artificial streaming or extra keep-alive model requests are used.
