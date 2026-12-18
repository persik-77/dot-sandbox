# Provider 0.7.0 acceptance protocol

This is a runbook, not live evidence. Use an authorized disposable test account, a dedicated graphical session and synthetic fixtures only. Do not copy cookies or profiles. Keep live runs separate from local tests. Compare the assembled pre-integration commit `706353ec97cfab0985bc0ebc9ac0406a45826fda` (A) with the exact source-manifest revision (B), not historic release numbers. Supply the same Python 3.11 environment with B's Provider requirements and the same OCR data to both arms. Record CPU, memory, load, region, browser, client, model, effort, transport, fixture hashes and network conditions.

## Procedure

1. Set a new private `DOT_HOME` per arm, and the same `DOT_PORT` while running one arm at a time. From the corresponding source root run `python -IB provider061/manage.py setup`, then `python -IB provider061/manage.py serve`. Sign in manually, select an empty dedicated Dot chat and keep focus there. Check `python -IB provider061/manage.py doctor`. No prompt from health. Use distinct private chats for different trust boundaries; never switch a pinned chat under a running provider.
2. For each row below, perform **three matched pairs**, alternating A/B, B/A, A/B. Match warm state and prompts byte for byte within a pair; randomize the challenge between pairs, not between arms. Match client version, permissions, tool schema, binding policy, token budget, reasoning level and display. Do not count setup, priming or retries as additional independent samples. Report all attempts including failures. Do not silently downgrade an unsupported mode.
3. Use a monotonic timer at client send, every nonempty SSE content delta and terminal event. Inspect `dot` on the finish chunk and `/health` immediately after completion. Capture only numeric timings and sanitized outcomes. Separately record startup (including browser launch but excluding human sign-in), queue, history, attachment processing, upload, transfer, first observed helper ID, first actual client text and completion. Missing stages stay null. Compare `observed` to receipt only with a shared clock. Distinguish tool JSON from text, role-only frames, whitespace, retries and final-only responses. Time tool execution in the client separately from generation and tool round trip. Compare final assembled text with the rendered source and verify exact call IDs and argument schemas.
4. Cold means a new process and new helper. For warm continuation keep the browser, binding, schema, profile and exact message prefix; append the complete assistant message and next question. Check `resumed`, one helper and one upload for a two-turn image flow. Repeat with another binding and changed effort: no old helper or cache reuse. Use a fresh Idempotency-Key per request except the exact-replay row. A cache hit needs confirmed zero additional sends, not just a fast answer.

| Scenario | Fixture / correctness |
|---|---|
| Low, cold and warm separately | Return a fresh eight-character string, then recall it |
| Medium | Summarize three facts with exact quantities |
| High | Trace a function in two source files, include both line numbers |
| Max | Reconcile conflicting rules with an explicit cancellation |
| Ultra, simple and complex separately | Repeat Low and Max fixtures |
| Long answer, High, tools absent and tools declared separately | Return a numbered 100-line sequence; require multiple real nonempty prefixes before completion |
| Tool, High | Approved read of a disposable file with a new random value not in the prompt; exact result in the same conversation |
| Screenshot, High | Read an unpredictable label and describe a colored shape; follow up without re-upload |
| Mixed, High | Correlate code, PDF, CSV and screenshot with paths and coordinates |
| Exact saved replay, High | Repeat identical body, key and binding; check same completion ID without another click |

For each arm and row publish sample size, median TTFT and total time, number of correct answers, errors and observed versus requested effort. A final-only response is not evidence of incremental generation. Report new observations even if slower; three pairs are exploratory. After release measure p95 observation-to-local-client delay over a disclosed larger sample and compare with the 250 ms target.

## Separate functional gates

Use the actual Hermes client, Provider and Dot for (1) screenshot label plus spatial/color fact, (2) compare two images in order, (3) PDF page and DOCX heading, (4) scanned PDF and PPTX slide distinguishing OCR from vision, (5) XLSX cell vs CSV and JSON discrepancy, (6) cross-file source paths and lines, (7) four-source incident as above, (8) three questions on one 50-page PDF without re-upload. Record transport, transfer method, expected and actual answer and omissions per file. Check unsupported formats and oversize inputs without sending them. Test OpenCode separately. A direct HTTP success does not prove a client forwards those parts.

Exercise every offered profile and separate effort at least once, changing effort mid-dialog. Resolve Auto in the client. Include long context with original specification, changed decision, cancelled task, file names, pending work, tool pair and restart. Inspect isolation and revocation. Test rejected authorization, unavailable browser, login expiry and recovery. Interrupt before send, after click and after persistence, including reload, client disconnect and local cancellation; reconcile uncertain sends manually. Never repeat an ambiguous operation. Require no double calls, no partial argument execution and no false terminal success.
