# Provider: compatibility and owner acceptance

These are instructions for an owner-run check, not a live transcript. Use a private, disposable Dot chat, a trusted empty working directory and no client tools. Keep the same `DOT_HOME` and `DOT_PORT` for setup, server and launchers. All endpoints are on `http://127.0.0.1:${DOT_PORT}`. Do not copy a key into commands or share terminal logs.

## Compatibility

| Path | Selection | Boundary |
| --- | --- | --- |
| Dot Thinking, `custom:dot-thinking`, `/hermes/v1` | `gpt-6.2-astra`: high, xhigh, max | Stock profile hints only. No global effort. |
| Direct `/hermes/v1/chat/completions` | Same levels plus ultra | Use the authenticated `/hermes/v1/models` request pairs. |
| Dot, `custom:dot-local`, `/v1` | `astra-6.2-high`, `astra-6.2-xhigh`, `astra-6.2-max`, `astra-6.2-ultra` | Explicit presets. Low and medium on the direct base ID only. |
| 6.3 and Persistent | Not enabled by default | Each candidate requires discovery and execution evidence, separately for new and resumed helpers. |
| OpenCode, OpenClaw, Continue, Cline and other Chat Completions clients | `/v1`, current catalog | [Profile formats and limits](clients071.md). Synthetic checks are not installed-client acceptance. |

Ultra: stock selectors have historically clamped Ultra to Max. For a named Dot preset such as `astra-6.2-ultra`, use no separate override. `provider hermes chat` adds `--reasoning none` when given an explicit preset and no explicit reasoning flag. Never reinterpret an incoming Max. Check the actual wire with Hermes 1.1.1 and the separately versioned current client; neither is certified here.

Both APIs accept `reasoning_effort` and `reasoning.effort`. Matching explicit levels agree. With no concrete level, absent, null, `auto` or `default` can leave a named preset in control, or an explicitly marked title can use High. An ordinary base ID needs a concrete level. Auto routing requires an explicit `dot-auto` model without a concrete effort. Distinct markers in two fields, a marker mixed with an explicit level, empty effort or malformed object, an unsupported level or preset conflict fail with 400 before dispatch. Titles are independent of normal continuation. The 45000 UTF-16 limit is the final composer string, not a context window. No arbitrary descriptions or middle sections are dropped. See [wire details](../provider061/README.md#tool-catalogs-in-browser-mode).

`provider models` without a listener describes syntax only. A host embedding `server.app` or `manage.start` can provide a trusted local `capability_source`; no HTTP registration, client claim, browser selection or model self-report is accepted. `discover` must independently authenticate a fresh challenge-bound helper-runtime record (paired parent, profile/runtime generation, mode, exact previous helper or null, timestamp at most 60 seconds old, allowed pairs). The adapter must change generation on profile or runtime changes. Discovery intersects `capabilities.POLICY`; no positive cache. Recheck before dispatch. Without an adapter only compatibility syntax remains, marked UNVERIFIED. `gpt-6.3-astra` with `persistent` effort is distinct from the separate candidate `gpt-6.3-astra-persistent` with an ordinary effort. Neither identifier is vendor availability evidence. Auto will not substitute either for a refused request.

With an adapter, text stays buffered through the terminal response and independent receipt: owner, parent, generation, job, turn, previous and current helper, mode, answer digest and both accepted and confirmed pairs must match. A missing proof or mismatch quarantines delivery (409); a transport/discovery failure is not proof of unavailability. Explicit model refusal withholds that exact pair for five minutes in that process and epoch. Re-query the catalog, do not automatically retry. No alternate family or effort is dispatched. Client profiles are snapshots; reconnect with consent after changes. The stock browser supplies no such runtime feed.

Use the exact preset ID from `provider models` on the owned, running listener. `DOT_PROVIDER_PRESET` selects that ID for `provider up`, `provider test` or `provider connect`. The default for new profiles is still `astra-6.2-ultra`, not a requirement for using a different **explicit** preset. A managed reconnect honors the saved choice unless explicitly changed. If the selection is absent from the catalog, nothing is substituted. For example, a host with only a verified `gpt-6.3-astra`/`xhigh` pair may select `astra-6.3-xhigh`. The environment cannot enable a pair. `manage.setup(pairs=..., preset=...)` and Windows `write_disposable(..., pairs=..., preset=...)` accept an owned catalog snapshot; without one they generate compatibility templates only. Offline setup does not discover 6.3. Never reuse an earlier challenge result as proof that the selected pair still works.

Both routes share bearer authentication, origin/host checks, queue, binding, durable idempotency and the 30-per-60-second POST limit. An oversized mandatory context returns 413 before dispatch. A helper `ERROR` indicating an explicit model refusal (including the legacy bare `unavailable` sentinel) or confirmed no-launch encoding rejection returns redacted 422. Missing results after launch/submission are `409 delivery_unknown`, not a model refusal. An opaque legacy error code can retain HTTP 422 with `delivery_unknown`; it still fences delivery. Uncertain replies do not remove a pair from discovery. No alternate level or second helper is tried. Inspect the original request and chat; never resend automatically.

An explicit no-launch refusal naming the exact requested model withholds only the requested effort in that helper mode. A different model name does not establish a refusal of this request. A cancelled Desktop turn uses the same distinction before releasing its transport fence. It never delivers the recovered payload to a client.

On a new private `DOT_HOME`, offline setup checks the preset before generating credentials and publishes `owner` only after both generated profiles are ready. If preset selection fails and the directory is still empty, explicitly select a compatible preset and repeat setup there. Do not repair an unrelated or partially initialized directory by fabricating `owner`, removing its key or deleting its contents.

## Owner checks

Use an already reviewed installation with its dependencies, a dedicated state directory and a free owner-selected port. Run from the full source root, as a regular user. Check the version and local CLI help first. Do not point a new build at a running old server.

```sh
export DOT_HOME="${DOT_HOME:?set a private absolute provider directory}" DOT_PORT="${DOT_PORT:?select the provider port}"
./dot-sandbox --version
./dot-sandbox provider models
hermes chat --help
```

For **isolated** generated profiles, run `./dot-sandbox provider setup` while stopped. It refreshes generated Hermes/OpenCode files, not user profiles. Keep personal edits elsewhere. Start `./dot-sandbox provider serve`, sign in and pair as in the [Provider guide](../provider061/README.md). In a second terminal with the same environment, run `./dot-sandbox provider doctor`. Require a ready, authorized and idle transport without pending verification. Managed `provider up` initializes these files on first installation only; it also sends its own live challenge.

For an existing managed profile use `./dot-sandbox provider disconnect --hermes` then `./dot-sandbox provider connect --hermes` with the server ready, selecting only the intended profile and confirming the fresh challenge. A new connection adds Thinking only if there are eligible levels. Collisions and changed managed entries are refused. For this path replace `./dot-sandbox provider hermes` below with `python3.11 -IB examples/clients071/with_key.py hermes` using that profile's environment. A unique conversation ID enables stored continuation; stateless tools start fresh with a single-use signed batch.

### Direct stream control

Each command makes **one live turn** on a verified local listener, with a different random challenge. Run only the checks you intend, one at a time. Stop on failure. The [stdlib probe](../examples/clients071/check_stream.py) requires a matching requested pair, exact text, one stop, `[DONE]` and a finished HTTP body. It does not attest execution or test Hermes.

```sh
python3.11 -IB examples/clients071/check_stream.py gpt-6.2-astra high
python3.11 -IB examples/clients071/check_stream.py gpt-6.2-astra xhigh
python3.11 -IB examples/clients071/check_stream.py gpt-6.2-astra max
python3.11 -IB examples/clients071/check_stream.py gpt-6.2-astra ultra
python3.11 -IB examples/clients071/check_stream.py astra-6.2-ultra
```

### Stock Hermes

Where `hermes chat --help` exposes `--provider`, launch fresh chats as follows. Otherwise run `./dot-sandbox provider hermes chat` and select the named provider and model with the client's model picker. Do not send until the correct provider is selected.

```sh
./dot-sandbox provider hermes chat --provider custom:dot-thinking -m gpt-6.2-astra
./dot-sandbox provider hermes chat --provider custom:dot-local -m astra-6.2-ultra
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
