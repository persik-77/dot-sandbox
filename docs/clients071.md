# Dot Sandbox 0.7.2 — local API clients

This is a Chat Completions adapter, not the full OpenAI API. By default, the server listens only on `127.0.0.1:18861`. Use a dedicated private Dot chat for one trusted environment. Separate local records do not isolate participants in a shared parent Dot chat. There are no per-agent keys.

## Connecting

Require a running, verified provider with the same `DOT_HOME` and `DOT_PORT`. The defaults are `~/.local/share/dot061` (0700) and `18861`. In a Python environment with provider dependencies, the following are available from the project root:

    python -IB provider061/clients071.py connect
    python -IB provider061/clients071.py connect --hermes --opencode
    python -IB provider061/clients071.py disconnect --opencode
    python -IB provider061/clients071.py rotate-key

Target commands for the shared CLI once routes are wired into `provider up`: `./dot-sandbox provider up --hermes`, `./dot-sandbox provider up --opencode`. They should call `clients071.main(['connect', '--hermes'])` or the OpenCode equivalent **after** checking the server. This does not replace the existing `provider hermes` and `provider opencode`, which use generated isolated configurations.

1. Run as the profile owner on the agent host. With Termius, that's the VPS, not the phone. For Remote SSH, check where the extension host runs. `127.0.0.1` on another host or inside a different container does not point to this server. Do not expose the port.
2. Discovery looks for existing user configurations and extension directories under HOME. A configuration indicates a profile, not that a binary is installed or running. Check the displayed paths. For one profile, confirm with “yes”; for several, enter comma-separated numbers, “all” or “skip”. Flags filter the list; they do not grant consent. If nothing is found, the API remains available and manual settings are displayed. Directories owned by others, unsafe directories, symlinks and hard links are skipped.
3. Before replacement, a private backup `DOT_HOME/clients071/<UTC>-<agent>-<suffix>.bak` is created, then the temporary write is verified and `os.replace` is applied. Do not publish backups: they contain the previous configuration. `profiles.json` in the same directory tracks managed changes only. A conflicting `dot-local` entry, unknown format, duplicate fields or unexpected change prevents overwriting the file. Strict UTF-8 JSON (up to 4 MiB) is supported, including JSON in `.yaml`; ordinary block YAML requires PyYAML already available to this Python. The standard test venv lacks it. Anchors, tags, JSONC/JSON5 and complex markup are unsupported. No dependencies are installed.
4. Select the newly added Dot profile and `astra-6.2-ultra` without changing the global model. Run a trusted CLI in another terminal, e.g. `python -IB examples/clients071/with_key.py hermes chat` or `python -IB examples/clients071/with_key.py opencode`. The wrapper reads the current private `DOT_HOME/key` on each launch and passes `DOT_LOCAL_API_KEY` only in the child program's environment. For an IDE, set a local secret of the same name in the client itself. Never put the key in argv, chat or reports.
5. In a new conversation without actions or tools, send the displayed one-time phrase. When you see the exact reply, press Enter in the installer. It does not query the model: `HEAD /v1/client-check` checks for a matching profile, model and code in the request and full response. The receipt is single-use, valid for up to 5 minutes and held only in memory. This is not cryptographic proof of program identity. On rejection or a missing receipt, changes to that profile are rolled back with byte and permission checks. Do not edit the file during verification: if an external change occurs, automatic overwriting is prohibited; compare it with the indicated backup. After a process crash, also compare the backup, configuration and registry manually.
6. Running `connect` again rechecks the entry and response without creating duplicates. `disconnect` uses the registry even without a server: it removes only matching managed entries and preserves settings added later. For Cline, see below.

### Verification matrix

The versions below refer to formats, not product certification. This pass checked synthetic requests and SSE bytes without sockets; live clients and native YAML were not tested. [0.7.2 acceptance commands](provider072.md).

| Target | Profile and scope |
| --- | --- |
| Hermes Agent | `~/.hermes/config.yaml`, named `profiles/*/config.yaml`, `HERMES_HOME`. New connections add `providers.dot-local` and `providers.dot-thinking` with `key_env`, `extra_headers`. Disconnect the old managed entry first, then reconnect. The alternative `custom_providers` format is not migrated. |
| OpenCode | `~/.config/opencode/opencode.json`, XDG or `OPENCODE_CONFIG` with the same filename. `provider.dot-local`, `@ai-sdk/openai-compatible`, `{env:DOT_LOCAL_API_KEY}`. An existing allowlist is extended; explicit denials remain in place. Version 1.15.12, previously described in 0.7.0, was not tested here. |
| OpenClaw | `~/.openclaw/openclaw.json`, `.openclaw-*/openclaw.json`, `OPENCLAW_CONFIG_PATH` with this filename. Strict JSON, `models.providers.dot-local`, `openai-completions`, `${DOT_LOCAL_API_KEY}`. Agent restrictions, merge mode and primary remain unchanged. If the selected version does not allow temporary provider selection, cancel verification. |
| Continue | `continue.continue-*` extension in local/server VS Code, Insiders or Cursor. `~/.continue/config.yaml` with `schema: v1`, reference `${{ secrets.DOT_LOCAL_API_KEY }}`; otherwise legacy `config.json` with `models` and `${DOT_LOCAL_API_KEY}`. Entries are appended to a nonempty list. Substitution in older versions is unverified. |
| Cline | Detects `saoudrizwan.claude-dev-*` in the same IDEs. `connect --cline` performs a manual check with a receipt if the version supports OpenAI Compatible and custom headers. In a separate profile, use the IDE to set the displayed address, model, headers and secret. Do not overwrite the main profile. Writing to SecretStorage / globalState, backup, disconnection and Cline secret rotation are not automated. On failure, remove the separate profile via the IDE. |

## Binding, tools and SSE

**Dot Thinking** (`/hermes/v1`) offers `gpt-6.2-astra` (high, xhigh, max) and `gpt-6.2-sol` (high, max). The direct API also accepts explicit `reasoning_effort: ultra` for both models. Stock Hermes may map Ultra to Max twice before sending, even with `reasoning_efforts`. For Ultra, choose **Dot** → `astra-6.2-ultra` or `sol-6.2-ultra` without a separate effort level. A conflict returns 400; the server does not change Max to Ultra. Both routes share authentication, queue and rate limit.

For OpenCode 1.15.12, `step_start` alone and exit code 0 are insufficient. The `provider opencode run --format json` wrapper returns an error on an incomplete response. Before a new request, you may enable public export verification via `DOT_OPENCODE_RECOVER=export`. Recovered events are marked `recovered: true`. Do not rerun the request to recover the response.

`GET /v1/models` returns seven profiles. For `POST /v1/chat/completions`, use e.g. `astra-6.2-ultra` (requests Astra and ultra) or `gpt-6.2-astra` with explicit `reasoning_effort`. The effort level must not conflict with the profile. Supported: standard responses, `stream: true`, client-side function tools, `text` parts, `file` with `file_data` and `image_url` subject to [transport](../provider061/README.md) limits. Body limit: 32 MiB. Requested model and effort are not confirmed values. No support is claimed for Responses, Assistants or uploads via a separate Files API.

- Configured profiles send `X-Dot-Client` (a random profile label) and `X-Dot-Binding: dot-auto`. If the client can supply a **unique, stable ID for the conversation itself**, also pass it in `X-Dot-Conversation` or replace `dot-auto` with that ID without a second header. Do not use an agent ID, IP or shared key as a chat ID. Manual clients may send just `X-Dot-Binding: <chat ID>`.
- Without an ID, each automatic request starts a new context and saves neither response nor history; the client may supply its own text history. Continuation operations (`X-Dot-Resume`, returning a tool result) require a binding, otherwise `409`. A working tool loop requires IDs from the **first** request, exact history, the original tool definitions, settings and persistence enabled. Call the tool only after a complete valid response. Send the original assistant message with `tool_calls`, then `role: tool`, `tool_call_id` and the result. Built-in checks against signed calls from other contexts remain in place. Legacy manual clients without `X-Dot-Client` retain stateless mode and explicit idempotent replay.
- Generate a unique `Idempotency-Key` for every new turn. To manage the request, use the same binding, client and `X-Dot-User` headers (if `user` is present). `GET /v1/requests/{id}` returns status; `DELETE` cancels locally, not at Dot. On disconnect, unknown outcome or missing `[DONE]`, do not resend. Inspect the window and `GET /v1/requests`; only then acknowledge `unknown` via DELETE with `X-Dot-Reconcile: inspected`. Automatic transport retries are allowed only with proof that nothing was sent.
- In the final SSE frame, `dot.source` distinguishes `multiple-prefixes` from `final-only`; `dot.text_deltas` counts emitted text parts. A growing JSON envelope does not prove text streaming. A single completed response is not artificially split (`single-text-delta`); `cached-final` is a cached entry, `validated-tool-batch` a verified batch of calls. Structured output is buffered.

## Rate limiting and key rotation

Up to **30 authenticated Chat Completions POSTs per rolling 60 seconds** per server instance across all clients. Requests later rejected by body validation also count. Before the body is read or anything is sent to Dot, the next request receives `429`, `Retry-After` in seconds, `x-should-retry: false` and a standard `error` object. Do not start a retry loop. Management, cancellation and diagnostics do not consume this limit. One active send and up to four requests including queued ones; queue overflow separately returns `503`.

Finish conversations and send checks, then run `rotate-key`. The CLI creates a private temporary file; the server verifies it and the old credentials and atomically replaces `DOT_HOME/key` if there are no active requests or sends with unknown outcomes. Requests to `/v1/models` must confirm 200 for the new key and 401 for the old one. The new key separates prior contexts, signatures and identifiers; start new conversations. A safe reference remains in the configuration. New processes launched via `with_key.py` get the current value. Update running processes, IDE secrets and manual connections yourself and restart as needed.

On partial failure, the old key is not restored. Check each client's result; after restarting, repeat `connect --<agent>`, not `rotate-key`. If rotation itself is unconfirmed, check `DOT_HOME`, port, permissions, `provider doctor` and pending sends. Do not replace the key manually or resend the request. After interrupted rotation, do not treat `rotate071.pending` as the active key. Do not log the contents of keys or private backups.

## Other clients

The examples in [examples/clients071](../examples/clients071/) assume the same host. For every check, start a new empty chat, send `Reply exactly READY` and expect `READY`. Use `DOT_LOCAL_API_KEY` from a protected environment, not a command-line argument. For a nondefault `DOT_PORT`, adjust the fixed address in the sample configurations. Do not enable network proxies for loopback.

| Client | Launch and verification | What was tested here |
| --- | --- | --- |
| Aider | In a disposable project, pass the key as `OPENAI_API_KEY` in the environment, `aider --config examples/clients071/aider.yml --message 'Reply exactly READY'`. | YAML and sample request format through the router, not Aider. |
| Open WebUI | `sh examples/clients071/open-webui.sh` for a fresh local installation; check Connections → OpenAI, select a model in an empty chat. Database settings may override env. | Shell syntax, endpoint and request contract; not the app. |
| Cherry Studio | Settings → Model Provider → Add → OpenAI-compatible. Base URL `http://127.0.0.1:18861/v1`, key in the secure field, add model `astra-6.2-ultra` and select it in a new chat. | Instructions only, UI untested. |
| Chatbox | Settings → Model Provider → Custom / OpenAI-compatible. For separate fields: host `http://127.0.0.1:18861`, path `/v1/chat/completions`; otherwise use a base URL with `/v1`. Enter the key in the secure field, set model `astra-6.2-ultra` and select it in a new chat. Do not duplicate `/v1`. | Instructions only, UI untested. |
| n8n | Import `n8n.json`, assign your own Header Auth credential in HTTP Request for `Authorization` with value `Bearer <local key>`, then run Manual Trigger. | JSON and request body parsing, not n8n import. |
| LangChain | `python examples/clients071/langchain_call.py` with `langchain-openai` supporting `use_responses_api=False`. | Syntax, without the library. |
| OpenAI Python / JS | `python examples/clients071/chat.py` and `node examples/clients071/chat.mjs` with the SDK installed. | Syntax, without calling the SDK. |
| cURL | `sh examples/clients071/chat.sh` (cURL with `--fail-with-body`). The header is read from stdin. | Syntax, request body through the router, no socket. |

Web pages sending `Origin` directly are rejected. Do not disable this protection for a UI client. Support depends on a native transport or server backend on the same loopback interface.
