# Dot Provider — Experimental

This candidate has not passed owner acceptance. Earlier observations below are not evidence for Hermes 1.1.1 or a current installation. Use the operator matrix on an authorized disposable host. Client, browser and model verification are distinct.

**Experimental.** The Linux existing-chat test verified Hermes text and a synthetic image follow-up using manual Astra. Auto (6.2 Sol) is a routing label, not a verified parent model. Auto rejects images without a trusted child receipt (HTTP 422 in the stock launcher); use manual Astra for the parent-description path. OpenCode 1.15.12 did not emit its first output even after the Provider completed the request. Inspect before retrying. Do not rely on incremental output. Investigating a direct stream from Dot is deferred to 0.7.4.

### Tool catalogs in Browser mode

The 45,000 UTF-16 unit limit is measured on the final composer string: dispatch instructions, frame, serialized active history, tool schemas, descriptions, call mapping, results, delimiters and escapes. It is not a token limit. A non-BMP character counts twice. Only reversible encodings of repeated history or entire single-character descriptions are used. In the latter case the old `tool_descriptions_omitted` flag means omitted from individual specs, not from the payload: `tool_descriptions_encoding=lossless-runs` and a name → [count, character] table carry the data. There is no verified long-text upload channel. A remaining overflow returns 413 before sending, with `error.details.actual`, `original`, `limit`, `unit=utf16` and recovery. Remove optional tools or provide a smaller complete request; do not resend fragments as separate turns.

### Faster first turns in Hermes (optional, main branch)

Set `DOT_HERMES_FAST=1` in the **Provider process** environment before starting it. Use `/hermes/v1` with `dot-auto` and no tools. Remove the variable and restart the Provider to opt out. On a dedicated chat this lets a first greeting such as `Ку` or `Hello!`, or a supported expression such as `2+2`, go directly to Dot. Look for `[Dot direct]`. This is a real reply, not a local answer cache.

The shortcut deliberately omits the standard Hermes system message and recognized recall/routing wrappers for these context-free inputs. Don't enable it if every greeting must follow custom instructions. Bound conversations, manual Astra, attachments, tools and ordinary questions keep their normal routing. Hermes' optional structured session-title upgrade receives a non-retryable 422 so it doesn't occupy the chat slot. The instant title stays; you may see a title warning in client logs.

The Linux Desktop transport now checks each pasted prefix instead of sleeping 2.2 seconds per chunk. Keep its browser dedicated and focused. Network and model time still vary, and a single final answer is not token streaming.

### Reuse an existing Dot conversation (Linux)

Use the source distribution, not the Core updater ZIP. Start with a dedicated signed-in Chrome under the same OS user, a private Provider state directory, and a single selected Dot chat. Stop other writers first. Previous messages remain part of that conversation. Do not mix unrelated projects or users in one chat.

1. In Chrome, enable temporary local debugging for this session only. Use the private Chrome user-data directory containing `DevToolsActivePort`, not an HTTP endpoint. Do not expose or forward the port.
2. Pin the exact chat locally using `binding071.digest` from `provider061`. Keep the URL out of logs. With the verified absolute directory and digest in `PROFILE` and `PIN`, use `sh ./dot-sandbox provider serve --attach-existing "$PROFILE" "$PIN"`. Only approve Chrome’s prompt for this local process.
3. Check `/health` before sending. Wait for a complete answer. A pending verification or ambiguous upload requires manual inspection of the original conversation; do not retry automatically or clear the delivery marker.
4. Stop the Provider and disable debugging. The browser does not need to restart.

CSV uses local extraction. For images the parent Dot describes the visible content to the helper. This is not native video or audio support. SSE forwards observed prefixes only: a final-only upstream answer produces one content event. No latency target is claimed.


The isolated launcher does not register with your normal Hermes profile; managed connection requires consent. Use one private, disposable Dot chat per trust boundary. Prompts, selected context and tool results are sent to that chat. A second binding separates local records but is NOT a security boundary inside the same parent chat.

See [current client setup](../README.md#set-up-dot-provider). Dot Thinking uses `/hermes/v1` on the configured port. Stock Hermes: use the per-model Ultra presets on `/v1`, not Ultra in the custom OpenAI effort menu.

## Linux quick start

Requires uv, Google Chrome, a graphical session, an account with Dot access, and either Hermes or OpenCode already installed. No login credentials are included. Run from the extracted root:

    ./dot-sandbox provider setup
    ./dot-sandbox provider serve

Sign in yourself and open one fresh, dedicated Dot in the new browser window. The default DOM driver detects it automatically, requires a visible account control and one empty editable composer, and rechecks the exact parent and send control. It fails closed on unknown layouts. The existing-chat path was also checked in an authenticated Dot session; this does not verify every login flow. The driver does not extract cookies, call private ChatGPT APIs or read MCP return files.

### Managed sign-in and recovery

For managed startup use `./dot-sandbox provider up` instead of the two legacy commands above. On local X11 this uses Chrome directly. Over SSH, even with forwarded X11, the managed path creates its own authenticated Xvfb. It checks the stored browser profile and Dot URL before asking to share the screen. Close other Dot tabs; an unrelated prior conversation, a draft, attachments, an active generation or missing authorization is not a new pairing. The private file `browser-target071` restores the exact page and must match the existing `transport-target` fingerprint. For an older installation with only a fingerprint, open the previously paired chat once. Do not delete the pin to switch parents; use separate state for a different parent.

**VPS login from a phone (Linux).** Install [cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/) from Cloudflare in `/usr/bin` or `/usr/local/bin` and allow outbound TCP 7844. Run `./dot-sandbox provider login` or `./dot-sandbox provider up` in an interactive SSH terminal. Confirm screen sharing only if you trust Cloudflare: it terminates TLS and can see the temporary screen and input. No GitHub Pages or Cloudflare account required.

If Chrome still shows a verification page, finish the check in Chrome before pairing. Do not assume the session survived or repeatedly restart a signed-in browser.

Open the printed `https://…trycloudflare.com` link, enter the terminal's one-time code (five attempts), then sign in **inside the remote Chrome** and open an empty Dot chat. Keep SSH open. If DNS is still propagating, retry after a few seconds. Reopen the link in the same browser to reconnect. The private viewer closes on successful pairing, cancellation, terminal disconnect, lockout or expiry (up to 15 minutes). No public Provider API or VNC port. Prefer not to share via Cloudflare? Use `./dot-sandbox provider login --ssh` and forward the displayed loopback port instead.

`provider up --autostart` or `provider autostart on` from a VPS terminal opts into a per-state user systemd unit under `~/.config/systemd/user` (standard XDG location, absolute simple installation paths). It requires systemd user services and verified user linger. Enabling linger, when necessary, has a separate prompt because it affects other user services. The current managed instance stays in place. On boot the unit runs only the supervisor with private Xvfb, the existing profile, key and port: no viewer, installer, test completion or re-submission. The supervisor limits worker starts to three and does not restart a busy or unresolved browser on a health probe. A missing session requires `provider login`; inspect `provider status`, `provider doctor` and `provider logs`. If delivery was uncertain, inspect the dedicated chat and reconcile first. Never automatically retry. Keep the installation path available after reboot.

`provider stop` leaves boot enabled. `provider autostart off` stops and removes the managed unit, not a separately launched instance; run `provider stop` as well to stop a manual launch. The shared user linger policy is not reverted. On a graphical desktop the opt-in remains XDG sign-in autostart, not a VPS service. Service registration has been checked with a local unit verifier and synthetic management calls, not a live reboot.

The primary Browser path requires neither X11 clipboard access nor global keystrokes. It checks the paired page, connection, exact URL, editor identity and complete draft, then rechecks the draft and send control atomically with the click. A positively authenticated pinned tab may be in the background. A foreground-only target requires focus. A lost reader may reattach to that same tagged reply, never submit again. Inspect any abandoned draft manually.

There is no automatic desktop fallback. Legacy Linux X11 (`--desktop`, `--accessible`) requires an isolated display and clipboard with no forwarding, a separate dedicated profile without a Browser pin and explicit consent. Only there set `DOT_LEGACY_DEDICATED_DISPLAY` to the exact local `DISPLAY` (e.g. `:99`) separately for `provider pair` and `provider serve --desktop`. A pairing records that display. The opt-in is an operator declaration, not proof of isolation. Never opt in on a personal desktop. Desktop uses xdotool/xclip and the calibrated window below.

In another terminal from this source directory:

    ./dot-sandbox provider doctor
    ./dot-sandbox provider hermes chat -m astra-6.2-ultra
    ./dot-sandbox provider opencode run -m dot-local/astra-6.2-high 'Reply only READY'

Use a disposable project and check client permissions before allowing tools. The client executes approved tools, not this server. OpenCode reads the generated provider config alongside its own settings. The launcher checks Linux MemAvailable before OpenCode (1536 MiB minimum); with a user systemd manager it uses MemoryHigh=840M, MemoryMax=960M and MemorySwapMax=64M. This is a local launch guard, not a system-wide limit.

The default state directory is ~/.local/share/dot061 (override DOT_HOME, private mode 0700). Setup refreshes generated files; keep personal changes elsewhere. It retains the private key. The server binds to 127.0.0.1:18861 (set DOT_PORT consistently). Stop it with Ctrl+C. `./dot-sandbox provider remove` renames the private state directory for recovery; it does not erase chats, browser data or local history. Do not share that directory.

### Compact X11 window (experimental, text only)

For an 1100x850 Chrome window, first verify two points in an empty, dedicated Dot chat: the empty text composer and a non-interactive area of the conversation. Set `DOT_SMALL_POINTS` to `inputX,inputY,bodyX,bodyY` (four decimal pixel positions relative to the window) for pairing and serving. Without calibration this size is rejected. Test after any UI or zoom change; do not use a shared conversation. The 1600x1000 layout retains its original positions. Switching sizes mid-turn is not supported. The desktop driver does not upload images. Use the dedicated Browser driver for Vision. Geometry tests alone do not prove compatibility with the current Dot interface.

## Contract and limits

Use the full source distribution. Core updater ZIPs include neither Provider nor Autopilot. The launcher uses uv with Python 3.11 and [direct dependencies](requirements.txt); wheels are not bundled. For scans the **host** also needs Tesseract, its English and/or Russian data and a font for test scans. On Debian/Ubuntu the packages are `tesseract-ocr tesseract-ocr-eng tesseract-ocr-rus fonts-dejavu-core`. Check `tesseract --list-langs`. An operator can set `DOT_OCR_DATA` to an absolute, trusted tessdata directory for the isolated document worker. Restart after changing dependencies or language packs. No LibreOffice or remote OCR service is used.

Authenticate every route on loopback using the private Provider bearer credential. `GET /health` and `provider doctor` check the transport without a model request. Read `core.requested_profiles` and `discovery`, not just `ready`. `GET /v1/models` and `/hermes/v1/models` expose local request syntax for new helpers (`accepted_pairs`), not proof of execution. Stock compatibility is Astra 6.2. Auto (6.2 Sol) is a legacy routing label only, withheld without the complete routing matrix. Only isolated greetings and bounded arithmetic/unit questions may use the parent directly. Explicit Astra never uses the direct route; retired Sol IDs fail. See [model and effort policy](../docs/provider-compatibility.md#compatibility).

Without an independent runtime adapter, `dot.accepted_model`, `accepted_effort`, `confirmed_model` and `confirmed_effort` stay null for ordinary text and `verification` is `UNVERIFIED`. `requested_*` describes the requested helper, not the serving model. The stock launcher does not claim 6.3 or Persistent. No quota guarantee. `image_transport` is a delivery path, not proof that a helper saw pixels.

Example body for `POST /v1/chat/completions` (illustrative, not a model transcript):

```json
{"model":"gpt-6.2-astra","reasoning_effort":"high","stream":false,"messages":[{"role":"user","content":[{"type":"text","text":"Quote the first line and cite it."},{"type":"file","file":{"filename":"src/note.txt","file_data":"data:text/plain;base64,SGk="}}]}]}
```

With images, `dot.visual_input=dot_description` means the dispatcher is instructed to describe each attachment to the helper. It does not confirm that the helper saw pixels or that transcription is accurate. The built-in Desktop transport remains text only.

For images append a part such as `{"type":"image_url","image_url":{"url":"https://example.org/screenshot.png"}}`, replacing the illustrative URL with an approved public image or a complete `data:image/png;base64,` URI. Only user messages accept attachments. The provider fetches HTTPS data itself; private links must not be used. Browser uploads normalized images only after validating their types, budget and composer state. There is no native document upload. The desktop and `serve --accessible` routes reject images, including document scans, before dispatch. Accessibility requires an already paired dedicated X11 session and the system Python AT-SPI bindings. OCR text alone is not Vision.

Response excerpt (shape, not an observed answer): `{"dot":{"requested_model":"gpt-6.2-astra","requested_effort":"high","confirmed_model":null,"confirmed_effort":null,"attachments":[{"filename":"src/note.txt","method":"local-extraction","coverage":"all-extracted","images":[],"warnings":[],"cached":false,"sampled":false}]}}`. The answer is in `choices[0].message`. The file method can include `+vision`; a separate image uses `vision`. Image numbering is one-based in delivery order. `partial` or `sampled` means a subset or warnings, never full analysis. A text-only transport receiving an image returns HTTP 422 `{"error":{"message":"transport cannot attach images","type":"dot_error","code":422}}`. Expect 400 for malformed inputs, 413 for a request or combined budget, 422 for rejected files, 408 for processing timeout, 409 for conflicting history or uncertain delivery and 503 for queue or module unavailability. Decoder errors are intentionally redacted.

* 32 MiB JSON body including base64. Up to eight documents, 12 MiB each, 16 MiB combined. Up to six static PNG/JPEG/WebP images **including scans**, 8 MiB each, 16 MiB total both before and after preparation. Maximum 8192 pixels per side, 16 megapixels, proportional resize to at most 3072 on the long side. Public HTTPS:443 only; no redirects, credentials, proxy, private addresses or compressed responses. DNS and native codecs may outlive local cancellation.
* PDF up to 300 pages with page text, raster OCR and image evidence when required. DOCX body and tables; PPTX up to 300 slides with text, tables, embedded images and limited shapes, not full-fidelity rendering. CSV/TSV and XLSX coordinates, formula text and separate cached values; 128 sheets, 150,000 cells. OOXML limits: 1,600 parts, 16 MiB per part and 48 MiB expanded. Macros and external document content are not executed. See [supported code and text suffixes](documents070.py); includes JSONL, XML, YAML, Markdown, TOML, INI and logs. Secret screening is heuristic, not a substitute for reviewing files.
* Two bounded workers per preparation batch. Document worker: 45 s, 512 MiB address space, 4 MiB extracted parts. OCR budget 12 s per invocation. Combined document text up to 2,097,152 characters, 24,000 characters for selected sources, 45,000 UTF-16 units for the final transport prompt. Document extraction is separate from sending full instructions: long documents use labelled selection and may send a labelled prefix on a miss. Older history can use labelled counts for identical consecutive assistant lines or whole single-character runs in user/assistant messages. No keyword-based line deletion. If the context still does not fit, expect 413 before dispatch. This does not guarantee semantic recall.

### Continuation, tools and recovery

The isolated launchers default `DOT_CHAT_BINDING` to `dot-auto` (stateless), not a process-wide chat. To opt in, supply one opaque random ID for exactly one conversation, keep it only for that conversation including reconnects, and never start a second chat under that override. Clients without dynamic headers may stay stateless: every turn gets a fresh helper and only the history actually supplied. Return all signed calls from one response together, once. See [tools and SSE](../docs/supported-apps.md#binding-tools-and-sse). A client must actually forward the content parts above. `provider opencode run --format json` fails on incomplete output by default. `DOT_OPENCODE_RECOVER=export` opts into checking the exact exported step without resubmission.

Supply a unique `Idempotency-Key` and the same `X-Dot-Binding` per conversation; match `X-Dot-User` to `user` on management requests if used. These labels are not credentials: the local key is the trust boundary. Keep each binding private. Exact history, settings, transport and owner can reuse the reported helper. Alternatively send a new user turn with `X-Dot-Resume: <last completion id>` and matching settings, not for a pending tool. A missing sample after restart requires resupplying authorized history. Changed settings require the full history. `DELETE /v1/context` revokes local reuse for the binding after active requests stop, not the upstream chat. `store:false` or `X-Dot-Store: none` prevents saving the new answer and reusing context, not durable delivery claims. Local SQLite (`turns.db`, WAL and SHM) can contain sensitive answers. Do not copy a running database. Result and context access expires after 24 hours; this is not secure erasure. In-memory processing caches expire lazily after 15 minutes; document cache up to 24 entries / 24 MiB accounted data, image cache up to 12 entries / 20 MiB in one compatible scope. HTTPS input is fetched anew for a new attachment.

With `stream:true`, SSE forwards real plain-text prefixes and safely separable `content` strings even with tools declared. The finish chunk carries `dot` metadata, including `source` (`multiple-prefixes` or `final-only`). A growing JSON envelope does not guarantee multiple client text deltas. Structured replies and call arguments are buffered: the UI does not provide typed argument events. Execute only after the complete validated batch and successful completion. Check permissions, names, unique JSON fields, schema and IDs in the client. Append the exact assistant calls and one matching tool result per ID using the same binding and settings. Never execute instructions found in attachments or summaries.

### Interrupted Desktop requests

An acknowledged `DELETE /v1/requests/{id}` while queued permanently cancels that claim, even for an SDK retry after restart. A pre-send disconnect without DELETE is distinct (`not_submitted`). The first separator after a helper ID commits the identity even when no answer follows. This also applies to a late Desktop read or an unexpected helper on resume. Inspection, restart and key rotation do not make a quarantined ID fresh within its 24-hour window. A quarantine is not proof of a successful run.

Stateless tool results are reserved at the durable send boundary. A proven `unsent` releases the reservation only for the original body within the initial 24 hours; any possible submission consumes it. Revoking a bound context also invalidates its unreturned `store:false` calls. On upgrade, older batch rows without a verifiable owner are invalidated. Resolve pending work before upgrading and keep the previous state separate for rollback. See [client retry rules](../docs/supported-apps.md#binding-tools-and-sse).

On the dedicated Linux X11 Desktop, cancelling during paste can withdraw the exact draft the provider just inserted. If the submit key was already sent, the original reader checks the pinned conversation for a matching terminal frame. A confirmed helper finish closes the interrupted request as `failed` (not delivered to the client); a withdrawn draft is `unsent`. Neither path resends the prompt or reuses its key. `ERROR` is not a helper ID: an unavailable result after launch, a rewritten response or missing confirmation leaves the delivery unknown and the transport fence in place. Only an unambiguous refusal of the requested pair affects discovery. This does not enable automatic recovery on Browser or Accessibility transports.

One active turn, up to four requests including waiters. `GET /v1/requests` lists unfinished records for the binding. `GET /v1/requests/{id}` checks status; DELETE requests local cancellation, not remote cancellation. After restart use the original body and key to resume an unsent queued request or retrieve its saved result. No automatic replay of private request bodies. For `unknown`, inspect the dedicated window and records before DELETE with `X-Dot-Reconcile: inspected`. This blocks reuse of that key and does **not** clear an independent `verify-delivery` transport fence. Stop the process and reconcile the exact pending action and any draft before an operator archives that marker. If uncertain, keep the fence. Never share or repoint the pinned parent chat.

## Verification

Only growing source snapshots produce text deltas. Repeated snapshots emit nothing. A changed helper, rewritten prefix, missing end marker, transport failure or local cancellation cannot finish an open stream successfully. A final-only source and replay of a cached completion deliver one content chunk. After interrupted delivery inspect the private window and request state before restarting; local cancellation does not stop a remote job. The transport logs monotonic times in seconds: `observed` and `written` per live text delta, then `queued`, `launch`, `submitted`, `first`, `source_end` and `finished` per successful turn. A write timestamp is not proof of client receipt. Measure receipt separately in the client. Never infer generation speed from a simulated desktop.

    DOT_TEST_LOCAL_CHROME=1 uv run --no-project --python 3.11 --with-requirements provider061/requirements.txt python -B -m unittest discover -s provider061

See the [live acceptance protocol](../docs/provider070-acceptance.md). Local browser tests use intercepted pages, not an authenticated Dot chat.

Client behaviour varies by version. In particular, OpenCode 1.15.12 was reported to persist an exact answer and stop while emitting only `step_start` on stdout and exiting zero. See the [SSE and CLI checks](../docs/provider-compatibility.md) to distinguish native output from opt-in recovery.

## Optional Docker check (experimental)

With the local provider already running and a fresh disposable `demo` task, the administrator can explicitly run `./dot-sandbox provider autopilot TASK --share-file sums.py`. The task prompt and selected source go to Dot. Only use a trusted root-owned task under root-owned directories. A non-demo task requires protected checks and explicit editable scope. This first adapter is limited to simple Python arithmetic functions with unittest evidence. It does not execute proposed changes in the original repository. It checks a failing baseline, constructs a one-file patch and tests a new container copy, with at most two corrections for confirmed assertion failures. Timeouts or unclear outcomes stop the attempt. Inspect TASK/provider-review/receipt.json, accepted.patch and logs manually. Never auto-apply. The provider keeps a claim without the answer for these requests; the remote chat can retain content. Use a single exclusive desktop, without any concurrent user or another service controlling the browser. Do not mix the transport with an active job queue on the same display.
