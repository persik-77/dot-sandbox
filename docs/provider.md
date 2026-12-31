# Dot Provider

## Hermes speed mode

Set `DOT_HERMES_SPEED=1` for the Provider process. This opt-in mode uses the `/hermes/v1` endpoint. Keep document mode enabled separately only if you accept the upload described below. Restart the Provider after changing options.

On an already configured terminal, `./dot-sandbox provider hermes warm` opens one interactive Auto chat instead of starting one CLI per message. It does not initialize a daemon, send keepalives, or create a global conversation identity. Use per-session binding middleware for stored continuations. Use a separate terminal for explicit Astra selection.

**Experimental, off by default.** On a dedicated, empty, memory-disabled browser with no other users or connectors, set `DOT_FRESH_POLICY_SHA256` to the exact approved system text digest and enable guarded mode. Only a first-turn, tool-free plain question or translation can bypass helper dispatch. This is not a new account or a memory sandbox. Existing threads, changed policy, history, tools and manual models do not qualify. Shared chats keep normal isolation. On exact continuations the server may reuse named `read_file` and `search_files` definitions; the process cache stores names, not returned file contents.

`DOT_STOP_OWN_TURN=1` allows a best-effort click only on a visible stop button inside the exact tagged response in a pinned browser. Global controls are ignored. Local cancellation never claims the remote job stopped. If no such control exists, the normal drain still applies. Pools avoid known busy nodes for new bindings; a pinned conversation never jumps to another node.

Browser mode checks focus, sign-in and drafts before dispatch. `DOT_HERMES_GUARDED=1` preserves the full policy instead of the legacy fast shortcut. Only pin a policy that also allows bounded arithmetic and public answers when using guarded mode. A named `read_file` request may include its definition immediately. Optional local binding middleware: [source](../integrations/hermes-dot-local/__init__.py); defaults to loopback port 18893 only.

`DOT_AUTO_TIMEOUT` controls direct answers (default 90 seconds). `DOT_ASTRA_TIMEOUT` controls helper turns including Auto escalation (default `DOT_REPLY_LIMIT`). Both are in seconds, minimum 30, capped by the global limit. The idle guard may end a stalled turn sooner. A lost observer can reattach once to the same page with its intact boundary; a missing terminal answer still needs inspection. On Linux, opt in to same-profile reconnection with `DOT_REATTACH_PROFILE=1` for an attached Chrome. This does not start Chrome or grant debugging permission.

Cancellation is local. `turn_draining` means the next request was **not sent**; wait for readiness. Never resend a request with an unknown outcome. Text is forwarded as observed; some upstream replies arrive all at once.

- Set `DOT_HERMES_GREETING_PIN` to the SHA-256 of an exact UTF-8 system prompt reviewed as allowing direct, tool-free greetings. Without a match, the normal helper handles it. Auto recognizes standalone greetings such as «ку» with standard Hermes wrappers. Dot answers directly with a restricted greeting; system and user context are still delivered. No simulated answers. Session titles are local first-line previews, not model replies.
- Eligible text requests with six or more optional tools send names first. The same helper may request up to eight definitions in a single extra round. Calls still require schema validation; nothing runs in Provider. Forced calls, mixed attachments and specialized modes retain normal delivery.
- A stable per-chat `X-Dot-Binding` and storage enabled are required for exact prefix reuse. Never reuse identifiers between conversations. Matching sessions send only new messages and skip the unchanged catalog. Unbound clients, including clients that do not send a conversation ID, do not share cached context.
- Cancellation removes queued work. Already submitted browser work is drained before allowing another send on that page. It does not undo an action or guarantee remote cancellation. No fixed latency is guaranteed.

## Large first turns in Hermes

On a dedicated Browser connection, set `DOT_HERMES_DOCUMENT=1` in the Provider process environment before starting it. **Off by default.** Only enable this if you consent to uploading the full rendered request as a text file in the signed-in Dot chat. It may include system instructions, memory, conversation text, tool results and schemas. The file may persist in ChatGPT. Use trusted clients only. This is separate from local history search.

Optional: set `DOT_HERMES_INLINE_LIMIT=12000` alongside that consent to move eligible long prompts into the same attachment path earlier. The threshold counts UTF-16 units of the rendered wire text (minimum 4096). It does not shorten or redact the uploaded request, change the hard browser limit, or enable uploads on its own. Leave unset for normal overflow handling.

The `/hermes/v1` route tries normal delivery first. For oversized text requests it can send a compact UTF-8 JSON document (up to 512 KiB) and a short tool index. Dot looks up the relevant definitions in the document; the client still executes tools. This is not lazy network fetching. It does not expand the model window. Mixed attachments and project memory are not supported by this fallback. Check the original draft before retrying an upload failure.

The 65,536-token client planning budget is an estimate, not guaranteed capacity. The browser still limits inline prompts to 45,000 UTF-16 units. Reload the model list in a fresh session. Choose `dot-auto` for automatic effort. If your client maps Ultra to Max, select the explicit `astra-6.2-ultra` entry in document mode. It takes precedence over client effort. The base model still respects the effort sent by the client.


Use a signed-in Dot session with a compatible coding client. Provider does not isolate your client's own tools.

1. Check [platform requirements](../README.md#requirements) and download the full source.
2. Follow [Linux setup](../README.md#set-up-dot-provider), [Windows Preview](../windows/README.md) or [macOS Preview](macos.md).
3. [Select your client](../README.md#supported-ai-agents) and verify a unique reply in the client and the dedicated Dot chat.

[Model presets](../README.md#provider-models) · [API and limits](../provider/README.md#contract-and-limits) · [Troubleshooting](troubleshooting.md)
[Supported apps](supported-apps.md) · [Screenshots and documents](../README.md#vision-and-documents) · [Compatibility checks](provider-compatibility.md) · [Multiple Dots](scaling-and-context.md)
