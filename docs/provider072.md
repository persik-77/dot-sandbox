# Provider 0.7.2: compatibility and owner acceptance

These are instructions for an owner-run check, not a live transcript. Use a private, disposable Dot chat, a trusted empty working directory and no client tools. Keep the same `DOT_HOME` and `DOT_PORT` for setup, server and launchers. All endpoints are on `http://127.0.0.1:${DOT_PORT}`. Do not copy a key into commands or share terminal logs.

## Compatibility

| Path | Selection | Boundary |
| --- | --- | --- |
| Dot Thinking, `custom:dot-thinking`, `/hermes/v1` | `gpt-6.2-astra`: high, xhigh, max; `gpt-6.2-sol`: high, max | Stock Hermes profile hints, not a guarantee of menu or request behavior. No global effort. |
| Direct `/hermes/v1/chat/completions` | Same two base IDs and levels, **plus ultra for both** | Supply a concrete top-level `reasoning_effort`. Authenticated `/hermes/v1/models` lists only those base IDs. |
| Dot, `custom:dot-local`, `/v1` | `astra-6.2-high`, `astra-6.2-xhigh`, `astra-6.2-max`, `astra-6.2-ultra`, `sol-6.2-high`, `sol-6.2-max`, `sol-6.2-ultra` | Explicit per-model presets. No extra effort required. Legacy direct Astra low and medium remain on `/v1`, not Thinking. |
| OpenCode 1.15.12, `dot-local`, `/v1` | `@ai-sdk/openai-compatible`, seven presets | Stream bytes and wrapper tested synthetically. Native JSON stdout not certified. |
| OpenClaw, Continue, manual Cline, other Chat Completions clients | `/v1`, seven presets | Synthetic message/namespace checks, not installed applications. [Profile formats and limits](clients071.md). |

**Ultra on unmodified Hermes:** stock custom OpenAI profiles can normalize Ultra to Max twice even with `reasoning_efforts`. A server cannot distinguish that Max from an intentional Max. The generated Thinking options therefore stop at Max. Do not select Ultra on a base ID in stock Hermes. Instead choose **Dot** and the explicit `astra-6.2-ultra` or `sol-6.2-ultra` model with no separate Thinking override. Hermes 1.0.8 sends `reasoning_effort=medium` when effort is unset, and it cannot put `ultra` on the wire. `provider hermes` therefore adds `--reasoning none` for a Dot preset unless the caller already passed `--reasoning`. The preset then supplies the effort. An explicit conflicting `--reasoning` still returns 400. Do not patch the Hermes install. A model's own description of its identity is not evidence.

If a client tool list is too large for the 45000-character browser prompt, the Provider keeps each tool name and parameter schema and omits descriptions for that turn only. Call checks still use the schemas the client sent.

Both routes share bearer authentication, origin/host checks, queue, binding, durable idempotency and the 30-per-60-second POST limit. Base effort missing/Auto, unsupported level or preset conflict: 400 before dispatch. Oversized mandatory context: 413 before dispatch. An upstream `ERROR` returns redacted 422, distinguishing an explicit no-launch encoding rejection. No alternate level or second helper is tried. For a failed turn, interruption, missing terminal or 409, inspect the original request and chat; never resend automatically.

## Owner checks

Use an already reviewed installation with its dependencies, a dedicated state directory and a free owner-selected port. Run from the full source root, as a regular user. Check the version and local CLI help first. Do not point a new build at a running old server.

```sh
export DOT_HOME="${DOT_HOME:?set a private absolute provider directory}" DOT_PORT="${DOT_PORT:?select the provider port}"
./dot-sandbox --version
./dot-sandbox provider models
hermes chat --help
```

For **isolated** generated profiles, run `./dot-sandbox provider setup` while stopped. It refreshes generated Hermes/OpenCode files, not user profiles. Keep personal edits elsewhere. Start `./dot-sandbox provider serve`, sign in and pair as in the [Provider guide](../provider061/README.md). In a second terminal with the same environment, run `./dot-sandbox provider doctor`. Require a ready, authorized and idle transport without pending verification. Managed `provider up` initializes these files on first installation only; it also sends its own live challenge.

For an **existing managed** profile, reconnect checks the existing record without silently migrating it. To upgrade, use `./dot-sandbox provider disconnect --hermes` then `./dot-sandbox provider connect --hermes` with the server ready, selecting only the intended profile and confirming the fresh challenge. A new connection adds both entries or neither, preserving other defaults. Collisions and changed managed entries are refused. For this path replace `./dot-sandbox provider hermes` below with `python3.11 -IB examples/clients071/with_key.py hermes` using that profile's environment. Managed `dot-auto` requires a unique conversation ID for tool continuations.

### Direct stream control

Each command makes **one live turn** on a verified local listener, with a different random challenge. Run only the checks you intend, one at a time. Stop on failure. The [stdlib probe](../examples/clients071/check_stream.py) requires a matching requested pair, exact text, one stop, `[DONE]` and a finished HTTP body. It does not attest execution or test Hermes.

```sh
python3.11 -IB examples/clients071/check_stream.py gpt-6.2-astra high
python3.11 -IB examples/clients071/check_stream.py gpt-6.2-astra xhigh
python3.11 -IB examples/clients071/check_stream.py gpt-6.2-astra max
python3.11 -IB examples/clients071/check_stream.py gpt-6.2-astra ultra
python3.11 -IB examples/clients071/check_stream.py gpt-6.2-sol high
python3.11 -IB examples/clients071/check_stream.py gpt-6.2-sol max
python3.11 -IB examples/clients071/check_stream.py gpt-6.2-sol ultra
python3.11 -IB examples/clients071/check_stream.py astra-6.2-ultra
```

### Stock Hermes

Where `hermes chat --help` exposes `--provider`, launch fresh chats as follows. Otherwise run `./dot-sandbox provider hermes chat` and select the named provider and model with the client's model picker. Do not send until the correct provider is selected.

```sh
./dot-sandbox provider hermes chat --provider custom:dot-thinking -m gpt-6.2-astra
./dot-sandbox provider hermes chat --provider custom:dot-thinking -m gpt-6.2-sol
./dot-sandbox provider hermes chat --provider custom:dot-local -m astra-6.2-ultra
./dot-sandbox provider hermes chat --provider custom:dot-local -m sol-6.2-ultra
```

For each base use the Thinking selector to check each listed stock level separately. For presets clear the effort override. Send `Reply exactly H072-A-HIGH` (vary the suffix for every check). Require exactly that text and inspect the dedicated Dot parent: one submission with `Require model=gpt-6.2-astra reasoning_effort=high.` for this example and the corresponding literal pair for every other check. Ultra presets must show `reasoning_effort=ultra.`; an answer alone is insufficient. Report the client version, selected provider/model, requested pair and result only. `confirmed_model` and `confirmed_effort` remain null.

### OpenCode

The reported combination (saved exact assistant text and stop, stdout only `step_start`, exit 0) suggests loss between client persistence and CLI output, not proof of an SSE fault or a specific client race. The offline writer tests parse fragmented UTF-8 bytes through role, text, stop, `[DONE]` and EOF. They cannot establish what this particular process received. No artificial pacing, synthetic token counts or retries are used.

Check `opencode --version` and `opencode export --help`. Choose **one** command for a new prompt; the second is an opt-in alternative, not a recovery command for an already submitted prompt.

```sh
DOT_OPENCODE_RECOVER= ./dot-sandbox provider opencode run --format json -m dot-local/astra-6.2-ultra 'Reply exactly OC072-NATIVE'
DOT_OPENCODE_RECOVER=export ./dot-sandbox provider opencode run --format json -m dot-local/astra-6.2-ultra 'Reply exactly OC072-EXPORT'
```

Require one matching `text` and `step_finish` with `reason: stop`. The wrapper fails on incomplete output even for exit 0. In export mode only, after exit 0 with an unfinished observed step, it may run `opencode export --pure SESSION_ID` once. The export can include the private session; it is captured in memory, not printed wholesale. Only the matching last Dot assistant message, exact start ID, matching emitted text prefix and an unambiguous text/stop suffix qualify. Added events carry `recovered: true`; count these separately from native delivery. Unsupported export, unknown shape, missing text or mismatch: inspect privately, no replay. No OpenCode database is opened. Bare `opencode` and `with_key.py` bypass this wrapper.

## Offline reproduction

From the source root, with temporary fixtures in the checkout:

```sh
TMPDIR="$PWD" python3.11 -IB -c 'import sys,unittest; sys.path.insert(0,"provider061"); unittest.main(module=None,argv=["test","test_wire071","test_clients18","test_portable072","test_oc072"])'
```

These tests exercise synthetic clients, an in-process recording HTTP boundary, the actual handler and provider ledger, plus simulated OpenCode subprocess output. They do not use a browser or SDK. Run the existing full provider tests separately in the provisioned environment before release.
