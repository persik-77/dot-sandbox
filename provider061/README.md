# Dot Provider 0.6.1 — Dot Sandbox preview

This is not a published release or a replacement for the existing Sandbox runtime. The launcher adds a separate provider. It does not register with your normal Hermes profile. Use one private, disposable Dot chat per trust boundary. Prompts, selected context and tool results are sent to that chat. A second binding separates local records but is NOT a security boundary inside the same parent chat.

## Linux quick start

Requires uv, Google Chrome, a graphical session, an account with Dot access, and either Hermes or OpenCode already installed. No login credentials are included. Run from the extracted root:

    ./dot-sandbox provider setup
    ./dot-sandbox provider serve

Sign in yourself and open Dot in the new browser window, then confirm in the terminal. The default DOM driver requires one visible composer and a recognized send button. It fails closed on unknown layouts. This driver was tested on a local Chrome test page, not an authenticated Dot session. No private HTTP endpoint, browser cookies or MCP return files are used.

For the tested X11 transport instead, dedicate an entire 1600x1000 display and clipboard to a single focused Chrome Dot chat, install xdotool and xclip, then run `./dot-sandbox provider pair` and `./dot-sandbox provider serve --desktop`. Do not use the display while a request is running. This mode simulates keyboard input. If interrupted, inspect the chat and draft before retrying. Do not retry an uncertain send automatically.

In another terminal from this source directory:

    ./dot-sandbox provider doctor
    ./dot-sandbox provider hermes chat -m astra-6.2-ultra
    ./dot-sandbox provider opencode run -m dot-local/sol-6.2-high 'Reply only READY'

Use a disposable project and check client permissions before allowing tools. The client executes approved tools, not this server. OpenCode reads the generated provider config alongside its own settings. The launcher checks Linux MemAvailable before OpenCode (1536 MiB minimum); with a user systemd manager it uses MemoryHigh=840M, MemoryMax=960M and MemorySwapMax=64M. This is a local launch guard, not a system-wide limit.

The default state directory is ~/.local/share/dot061 (override DOT_HOME, private mode 0700). Setup refreshes generated files; keep personal changes elsewhere. It retains the private key. The server binds to 127.0.0.1:18861 (set DOT_PORT consistently). Stop it with Ctrl+C. `./dot-sandbox provider remove` renames the private state directory for recovery; it does not erase chats, browser data or local history. Do not share that directory.

## Contract and limits

Bearer key in DOT_HOME/key. GET /v1/models, POST /v1/chat/completions, DELETE /v1/requests/{id}. Provide an Idempotency-Key for replay and cancellation, and the same X-Dot-Binding header for all turns of one conversation. The launcher creates a random binding per process unless DOT_CHAT_BINDING is supplied. For identical profile, schema and exact history prefix, only new messages are sent to the reported helper. A changed history or tool set starts a fresh request. Retry only with the original key and binding. A cancellation stops local delivery, not remote execution. One display serializes requests. Large inputs are compacted by dropping older turns; a single oversized new turn is rejected. Local responses are cached in SQLite; treat the state folder as sensitive.

Profiles are requested settings, not proof of the actual underlying model. Plain text SSE forwards observed growing prefixes; when Dot returns the whole answer at once, there is only one text chunk. Tool-enabled turns (including their text replies) and structured JSON are buffered for validation before delivery. Duplicate JSON fields in a tool response are refused. Cancelling a queued turn releases its place without waiting for the active turn to finish. No native Dot streaming API or guaranteed token streaming. No mobile logo override, automatic production changes or complete Autopilot integration in this preview.

## Verification

Only growing source snapshots produce text deltas. Repeated snapshots emit nothing. A changed helper, rewritten prefix, missing end marker, transport failure or local cancellation cannot finish an open stream successfully. A final-only source and replay of a cached completion deliver one content chunk. After interrupted delivery inspect the private window and request state before restarting; local cancellation does not stop a remote job. The transport logs monotonic times in seconds: `observed` and `written` per live text delta, then `queued`, `launch`, `submitted`, `first`, `source_end` and `finished` per successful turn. A write timestamp is not proof of client receipt. Measure receipt separately in the client. Never infer generation speed from a simulated desktop.

    uv run --no-project --python 3.11 --with aiohttp==3.13.3 --with jsonschema==4.26.0 python -B -m unittest discover -s provider061

Earlier live observations, before the current transport changes: Hermes returned a fresh tool result. OpenCode 1.15.12 read a disposable file and the JSON wrapper returned its final answer. For `provider opencode run --format json`, a missing terminal step can be recovered using `opencode export --pure` for that exact local message and marked recovered. No resubmission. All seven requested profiles passed a two-turn text check (14 replies, one content chunk each). This does not certify this candidate, the underlying model or incremental generation.

## Optional Docker check (experimental)

With the local provider already running and a fresh disposable `demo` task, the administrator can explicitly run `./dot-sandbox provider autopilot TASK --share-file sums.py`. The task prompt and selected source go to Dot. Only use a trusted root-owned task under root-owned directories. A non-demo task requires protected checks and explicit editable scope. This first adapter is limited to simple Python arithmetic functions with unittest evidence. It does not execute proposed changes in the original repository. It checks a failing baseline, constructs a one-file patch and tests a new container copy, with at most two corrections for confirmed assertion failures. Timeouts or unclear outcomes stop the attempt. Inspect TASK/provider-review/receipt.json, accepted.patch and logs manually. Never auto-apply. The provider keeps a claim without the answer for these requests; the remote chat can retain content. Use a single exclusive desktop, without any concurrent user or another service controlling the browser. Do not mix the transport with an active job queue on the same display.
