# Dot Provider 0.7.0 — Dot Sandbox preview

This is not a published release or a replacement for the existing Sandbox runtime. The launcher adds a separate provider. It does not register with your normal Hermes profile. Use one private, disposable Dot chat per trust boundary. Prompts, selected context and tool results are sent to that chat. A second binding separates local records but is NOT a security boundary inside the same parent chat.

## Linux quick start

Requires uv, Google Chrome, a graphical session, an account with Dot access, and either Hermes or OpenCode already installed. No login credentials are included. Run from the extracted root:

    ./dot-sandbox provider setup
    ./dot-sandbox provider serve

Sign in yourself and open Dot in the new browser window, then confirm in the terminal. The default DOM driver requires one visible composer and a recognized send button. It fails closed on unknown layouts. This driver was tested on a local Chrome test page, not an authenticated Dot session. No private HTTP endpoint, browser cookies or MCP return files are used.

For the X11 text transport, dedicate an entire 1600x1000 display and clipboard to a single focused Chrome Dot chat, install xdotool and xclip, then run `./dot-sandbox provider pair` and `./dot-sandbox provider serve --desktop`. Do not use the display while a request is running. This mode simulates keyboard input. If interrupted, inspect the chat and draft before retrying. Do not retry an uncertain send automatically.

In another terminal from this source directory:

    ./dot-sandbox provider doctor
    ./dot-sandbox provider hermes chat -m astra-6.2-ultra
    ./dot-sandbox provider opencode run -m dot-local/sol-6.2-high 'Reply only READY'

Use a disposable project and check client permissions before allowing tools. The client executes approved tools, not this server. OpenCode reads the generated provider config alongside its own settings. The launcher checks Linux MemAvailable before OpenCode (1536 MiB minimum); with a user systemd manager it uses MemoryHigh=840M, MemoryMax=960M and MemorySwapMax=64M. This is a local launch guard, not a system-wide limit.

The default state directory is ~/.local/share/dot061 (override DOT_HOME, private mode 0700). Setup refreshes generated files; keep personal changes elsewhere. It retains the private key. The server binds to 127.0.0.1:18861 (set DOT_PORT consistently). Stop it with Ctrl+C. `./dot-sandbox provider remove` renames the private state directory for recovery; it does not erase chats, browser data or local history. Do not share that directory.

### Compact X11 window (experimental, text only)

For an 1100x850 Chrome window, first verify two points in an empty, dedicated Dot chat: the empty text composer and a non-interactive area of the conversation. Set `DOT_SMALL_POINTS` to `inputX,inputY,bodyX,bodyY` (four decimal pixel positions relative to the window) for pairing and serving. Without calibration this size is rejected. Test after any UI or zoom change; do not use a shared conversation. The 1600x1000 layout retains its original positions. Switching sizes mid-turn is not supported. The desktop driver does not upload images. Use the dedicated Browser driver for Vision. Geometry tests alone do not prove compatibility with the current Dot interface.

## Contract and limits

Use the full source distribution. Core updater ZIPs include neither Provider nor Autopilot. The launcher uses uv with Python 3.11 and [direct dependencies](requirements.txt); wheels are not bundled. For scans the **host** also needs Tesseract, its English and/or Russian data and a font for test scans. On Debian/Ubuntu the packages are `tesseract-ocr tesseract-ocr-eng tesseract-ocr-rus fonts-dejavu-core`. Check `tesseract --list-langs`. An operator can set `DOT_OCR_DATA` to an absolute, trusted tessdata directory for the isolated document worker. Restart after changing dependencies or language packs. No LibreOffice or remote OCR service is used.

Authenticate every route with `Authorization: Bearer <value from DOT_HOME/key>` on loopback. `GET /health` (outside `/v1`) and `provider doctor` check the local transport without a model request. `ready`, `authorized`, `browser`, `pending_verification`, `queue_length`, `last_ms` and `last_error` describe local observations; `not_checked` is not a pass. `image_transport` means a delivery path exists, not that a model saw the image. `GET /v1/models` lists seven legacy profiles. Alternatively use `gpt-6.2-astra` with `low`, `medium`, `high`, `xhigh`, `max` or `ultra`, or `gpt-6.2-sol` with `high`, `max` or `ultra`. Auto must resolve on the client. A conflict or missing base-model effort returns 400. Requested settings are not proof of execution.

Example body for `POST /v1/chat/completions` (illustrative, not a model transcript):

```json
{"model":"gpt-6.2-astra","reasoning_effort":"high","stream":false,"messages":[{"role":"user","content":[{"type":"text","text":"Quote the first line and cite it."},{"type":"file","file":{"filename":"src/note.txt","file_data":"data:text/plain;base64,SGk="}}]}]}
```

With images, `dot.visual_input=dot_description` means the dispatcher is instructed to describe each attachment to the helper. It does not confirm that the helper saw pixels or that transcription is accurate. The built-in Desktop transport remains text only.

For images append a part such as `{"type":"image_url","image_url":{"url":"https://example.org/screenshot.png"}}`, replacing the illustrative URL with an approved public image or a complete `data:image/png;base64,` URI. Only user messages accept attachments. The provider fetches HTTPS data itself; private links must not be used. Browser uploads normalized images only after validating their types, budget and composer state. There is no native document upload. The desktop and `serve --accessible` routes reject images, including document scans, before dispatch. Accessibility requires an already paired dedicated X11 session and the system Python AT-SPI bindings. OCR text alone is not Vision.

Response excerpt (shape, not an observed answer): `{"dot":{"requested_model":"gpt-6.2-astra","requested_effort":"high","confirmed_model":null,"confirmed_effort":null,"attachments":[{"filename":"src/note.txt","method":"local-extraction","coverage":"all-extracted","images":[],"warnings":[],"cached":false,"sampled":false}]}}`. The answer is in `choices[0].message`. The file method can include `+vision`; a separate image uses `vision`. Image numbering is one-based in delivery order. `partial` or `sampled` means a subset or warnings, never full analysis. A text-only transport receiving an image returns HTTP 422 `{"error":{"message":"transport cannot attach images","type":"dot_error","code":422}}`. Expect 400 for malformed inputs, 413 for a request or combined budget, 422 for rejected files, 408 for processing timeout, 409 for conflicting history or uncertain delivery and 503 for queue or module unavailability. Decoder errors are intentionally redacted.

* 32 MiB JSON body including base64. Up to eight documents, 12 MiB each, 16 MiB combined. Up to six static PNG/JPEG/WebP images **including scans**, 8 MiB each, 16 MiB total both before and after preparation. Maximum 8192 pixels per side, 16 megapixels, proportional resize to at most 3072 on the long side. Public HTTPS:443 only; no redirects, credentials, proxy, private addresses or compressed responses. DNS and native codecs may outlive local cancellation.
* PDF up to 300 pages with page text, raster OCR and image evidence when required. DOCX body and tables; PPTX up to 300 slides with text, tables, embedded images and limited shapes, not full-fidelity rendering. CSV/TSV and XLSX coordinates, formula text and separate cached values; 128 sheets, 150,000 cells. OOXML limits: 1,600 parts, 16 MiB per part and 48 MiB expanded. Macros and external document content are not executed. See [supported code and text suffixes](documents070.py); includes JSONL, XML, YAML, Markdown, TOML, INI and logs. Secret screening is heuristic, not a substitute for reviewing files.
* Two bounded workers per preparation batch. Document worker: 45 s, 512 MiB address space, 4 MiB extracted parts. OCR budget 12 s per invocation. Combined document text up to 2,097,152 characters, 24,000 characters for selected sources, 45,000 characters for the transport prompt. Long PDFs and oversized text use local lexical selection with source labels; the system may send a labelled prefix on a miss. Compression preserves required messages and tool pairs, marks summarized history and may reject mandatory overflow. It does not guarantee semantic recall.

### Continuation, tools and recovery

The Hermes and OpenCode launchers set isolated client configuration and a random `DOT_CHAT_BINDING` per process unless specified. Both use Chat Completions; a client must actually forward the content parts above. Do not assume its file picker, native PDF parts or model catalog support them. Test the direct API separately. `provider opencode run --format json` can recover a missing final text event from the exact exported step; it cannot resubmit a turn. A compatible client, live login, attachment UI and actual helper execution are separate gates.

Supply a unique `Idempotency-Key` and the same `X-Dot-Binding` per conversation; match `X-Dot-User` to `user` on management requests if used. These labels are not credentials: the local key is the trust boundary. Keep each binding private. Exact history, settings, transport and owner can reuse the reported helper. Alternatively send a new user turn with `X-Dot-Resume: <last completion id>` and matching settings, not for a pending tool. A missing sample after restart requires resupplying authorized history. Changed settings require the full history. `DELETE /v1/context` revokes local reuse for the binding after active requests stop, not the upstream chat. `store:false` or `X-Dot-Store: none` prevents saving the new answer and reusing context, not durable delivery claims. Local SQLite (`turns.db`, WAL and SHM) can contain sensitive answers. Do not copy a running database. Result and context access expires after 24 hours; this is not secure erasure. In-memory processing caches expire lazily after 15 minutes; document cache up to 24 entries / 24 MiB accounted data, image cache up to 12 entries / 20 MiB in one compatible scope. HTTPS input is fetched anew for a new attachment.

With `stream:true`, SSE forwards real plain-text prefixes and safely separable `content` strings even with tools declared. The finish chunk carries `dot` metadata, including `source` (`multiple-prefixes` or `final-only`). A growing JSON envelope does not guarantee multiple client text deltas. Structured replies and call arguments are buffered: the UI does not provide typed argument events. Execute only after the complete validated batch and successful completion. Check permissions, names, unique JSON fields, schema and IDs in the client. Append the exact assistant calls and one matching tool result per ID using the same binding and settings. Never execute instructions found in attachments or summaries.

One active turn, up to four requests including waiters. `GET /v1/requests` lists unfinished records for the binding. `GET /v1/requests/{id}` checks status; DELETE requests local cancellation, not remote cancellation. After restart use the original body and key to resume an unsent queued request or retrieve its saved result. No automatic replay of private request bodies. For `unknown`, inspect the dedicated window and records before DELETE with `X-Dot-Reconcile: inspected`. This blocks reuse of that key and does **not** clear an independent `verify-delivery` transport fence. Stop the process and reconcile the exact pending action and any draft before an operator archives that marker. If uncertain, keep the fence. Never share or repoint the pinned parent chat.

## Verification

Only growing source snapshots produce text deltas. Repeated snapshots emit nothing. A changed helper, rewritten prefix, missing end marker, transport failure or local cancellation cannot finish an open stream successfully. A final-only source and replay of a cached completion deliver one content chunk. After interrupted delivery inspect the private window and request state before restarting; local cancellation does not stop a remote job. The transport logs monotonic times in seconds: `observed` and `written` per live text delta, then `queued`, `launch`, `submitted`, `first`, `source_end` and `finished` per successful turn. A write timestamp is not proof of client receipt. Measure receipt separately in the client. Never infer generation speed from a simulated desktop.

    DOT_TEST_LOCAL_CHROME=1 uv run --no-project --python 3.11 --with-requirements provider061/requirements.txt python -B -m unittest discover -s provider061

See the [live acceptance protocol](../docs/provider070-acceptance.md). Local browser tests use intercepted pages, not an authenticated Dot chat.

Earlier live observations, before the current transport changes: Hermes returned a fresh tool result. OpenCode 1.15.12 read a disposable file and the JSON wrapper returned its final answer. For `provider opencode run --format json`, a missing terminal step can be recovered using `opencode export --pure` for that exact local message and marked recovered. No resubmission. All seven requested profiles passed a two-turn text check (14 replies, one content chunk each). This does not certify this candidate, the underlying model or incremental generation.

## Optional Docker check (experimental)

With the local provider already running and a fresh disposable `demo` task, the administrator can explicitly run `./dot-sandbox provider autopilot TASK --share-file sums.py`. The task prompt and selected source go to Dot. Only use a trusted root-owned task under root-owned directories. A non-demo task requires protected checks and explicit editable scope. This first adapter is limited to simple Python arithmetic functions with unittest evidence. It does not execute proposed changes in the original repository. It checks a failing baseline, constructs a one-file patch and tests a new container copy, with at most two corrections for confirmed assertion failures. Timeouts or unclear outcomes stop the attempt. Inspect TASK/provider-review/receipt.json, accepted.patch and logs manually. Never auto-apply. The provider keeps a claim without the answer for these requests; the remote chat can retain content. Use a single exclusive desktop, without any concurrent user or another service controlling the browser. Do not mix the transport with an active job queue on the same display.
