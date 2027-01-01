# Changelog

Dates and downloads are on the [releases page](https://github.com/persik-77/dot-sandbox/releases). To verify a download, follow [Verify the source archive](README.md#verify-the-source-archive). Each tag from 0.7.0 on keeps its original `RELEASE-*.md` notes, with the upgrade steps for that version.

Provider, Native MCP and Autopilot need the full source. The Core ZIPs only update an existing Core installation.

## 0.14.5 (Hermes follow-ups and file reads)

- In Hermes speed mode, Auto can reuse an existing Medium helper for a simple translation on an exact continuation. Explicit model choices are unchanged.
- Short English and Russian file requests can preload a matching read or search definition. This does not execute tools. Deferred requests no longer tell the helper to look for a missing tool map.
- Set `DOT_KEEP_MEDIUM=0` or `DOT_READ_HINTS=0` to disable each optimization independently. `DOT_PHASES=1` enables content-free provider stage timings. See [measurements](docs/latency.md).
- Mixed tool requests retain both prefetched and newly requested definitions. Cancellation during an unconfirmed send reports an unknown outcome rather than encouraging a retry.
- No guaranteed latency, remote cancellation or early streaming. First-turn direct mode still requires a dedicated empty browser and a matching policy.

## 0.14.4 (Performance & Smart Routing)

- Auto no longer requests High just because a standalone greeting has tools. Unapproved policies still go to an isolated helper.
- Opt-in first-turn direct text on a fresh, dedicated browser only. Existing chats never qualify for arbitrary direct answers.
- Reuse small named read/search schemas only after confirmed delivery on an exact continuation. Keep an interactive Hermes process open with `./dot-sandbox provider hermes warm`.
- Prefer free pool nodes for new bindings. Existing bindings stay pinned. Optional scoped stop attempts do not guarantee remote cancellation or lift delivery fences.
- No guaranteed latency or progressive output. Review [the opt-in settings](docs/provider.md#hermes-speed-mode) before use.

## 0.14.3 (Hermes routing and recovery)

- Validate metadata, preserve instructions and require a pinned policy for bounded direct answers. Keep explicit Astra selections separate from Auto.
- Check the browser before sending, prefetch an explicitly named read_file schema and reuse helpers on exact continuations. Add a configurable inline budget for users who opt into document uploads.
- Keep active observers alive and recover a lost reader on the same verified page. Return turn_draining rather than silently queueing behind a cancelled response. Never replay an uncertain submission.
- A cancelled turn may still occupy the browser. No guaranteed latency or progressive output.

## 0.14.2 (Hermes response handling)

- Opt-in faster Auto greetings with instructions retained. Local session titles do not queue behind a browser turn.
- Tool schemas on request for eligible Hermes text turns. This can add a round trip when a tool is needed.
- Exact bound conversations reuse the previous context. Unbound requests stay isolated. Cancelled waiting requests release capacity; a submitted browser turn must drain before the next browser send.
- Stable source paths. Use `bootstrap.sh` for this checkout. Older signed Core ZIPs retain their CLI filename for compatibility.

## 0.14.1 (Hermes large first turns)

- Hermes Auto accepts client Thinking defaults without forcing the manual model. An explicit Astra Ultra preset prevents generic clients from silently selecting Max in document mode.
- Optional browser text document for oversized Hermes requests. Preserves roles, system instructions and the tool catalog. Schema lookup happens in the attached JSON, not via a second model call. No automatic resend after an uncertain upload.
- Non-compressible first-turn capacity failures now return actionable validation errors. The model catalog reports a client budget separately from the browser input limit.

## 0.14.0 (Scaling and context)

- Optional loopback Provider pool, per-client queue and local latency metrics. Preview, not a hosted service.
- Opt-in SQLite history retrieval and offline context-test. No increase to the native model window.
- Scoped Hermes tool expansion, explicit preset precedence and bounded owner-defined status polling.
- Expiring dashboard read links, pool status view, updated Doctor and hashed guided installation dependencies.

## 0.13.1 (Agent reliability)

- Opt-in supersession of active non-streamed text responses. No stale tool batch is delivered after a successful fence.
- Opt-in recovery of idle attached Linux Chrome after a same-profile restart. Uncertain deliveries remain blocked.

## 0.13.0 (Agent reliability)

- Reject duplicate parallel calls and repeated no-progress batches before tool delivery.
- Preserve out-of-order results and allow new instructions after repeated calls.

## 0.12.1 (Provider performance)

- Bounded public Auto queries, longer browser observation with progress, and explicit replay-only recovery. [Usage and limitations](docs/latency.md).

## 0.12.0 (Provider context and timing)

- Optional queue replacement for bound user requests, named-model effort compatibility in Hermes, exact shared tool descriptions and pinned first greetings. [Contracts and limitations](docs/provider-agents.md).

## 0.11.1 (Guided setup)

Choose Provider alone or add Sandbox and Autopilot. The full source now includes Install.cmd and Install.command. VM provisioning is opt-in. Sign-in remains manual.

## 0.11.0 (2026-12-28)

- Experimental Provider: detached delivery, scoped reconciliation, validation before enqueue.
- Opt-in project memory, context packing and experimental local search. See [the guide](docs/sandbox-overview.md).
- Quickstart, seven regression recipes and a local dashboard. No new runner grants.
- Windows and macOS remain Preview. No live client acceptance is implied by offline tests.

## 0.10.0 (Windows and macOS Preview)

- Provider recognizes the Dot composer with separate Dictate and Send controls, including when Send has no primary-action marker. It still refuses ambiguous or unrelated buttons.
- Windows creates new private directories with a protected owner-only access list from the start. Existing directory permissions are not rewritten.

- Native project review and Core now honor an explicit `DOT_HOME` even for an isolated worker with no home-directory lookup. Relative paths remain invalid.

- On Linux and macOS, `provider stop` can request cancellation while a managed Provider is waiting for sign-in. An unrelated busy operation or a changed supervisor is never stopped by this path.

- Trusted plans (Preview, off by default) can run up to four independent steps at once (`parallel`), join them into one checked patch (`integrate`) and continue offline steps after a crash (`recover`). Each setting is part of the approval. See [Plans](docs/autopilot/trusted.md#plans-with-several-steps).
- `resources` selects `small`, `medium`, `large` or custom finite limits. The default stays as in 0.9.0. A host that is too small holds the task before any attempt.
- `autopilot progress` names what each step waits for, the last verified step and the next command.
- Joining steps no longer reports a conflict when a later step changed a file of an earlier one. Real conflicts have their own reason and list the paths in the activity log.
- A second `autopilot run` answers that another runner is active instead of reporting an unavailable installation.
- macOS: `provider stop` works with Homebrew Python, a termination signal before sign-in closes the Chrome that Provider started, and MP4 without a VM is refused with the right reason.
- Windows: Provider recognizes its background process when Python runs from a virtual environment, setup works from an elevated shell, and `--version` shows the release.

## 0.9.0 (2026-12-26)

- Run Sandbox, Autopilot, Native MCP and MP4 on Windows through WSL2 and on macOS through Lima (Preview). See the [Linux VM guide](docs/vm-hosts.md).
- Update aiohttp, PyJWT, pytest and Pygments to versions without known advisories.
- Accept patches for file paths that contain ` b/`.
- Trusted tasks (Preview, off by default): an Autopilot task can change, create and delete several files under a time-limited grant, prove a new regression test, retry with sanitized test output and export a verified patch. See [Trusted tasks](docs/autopilot/trusted.md).
- `autopilot plan` runs dependent steps and continues verified work after a restart. `autopilot recover` and `autopilot checkpoints` return an interrupted task to a saved state.
- `autopilot mcp TASK_ID` serves one Trusted task to a local Native MCP client. It opens no port and does not replace the existing server.
- Native MCP and the local Review server accept MCP 2026-07-28, which has no `initialize`. The handshake of older versions is still required. `autopilot mcp --legacy-tunnel` is an owner option for tunnel clients before 0.0.15. See [Connect a private tunnel](docs/autopilot/trusted.md#connect-a-private-tunnel).
- A lost reply no longer repeats finished Trusted checks. Tool calls meant for another server name the connector refresh.
- `projects STATE stop` and `allow` control one task, one executor or everything. `projects STATE activity` shows a bounded log, and `doctor IMAGE_ID` checks a real container.
- `autopilot run --all` continues with independent tasks when one is cancelled.
- `install46.sh` refuses a checkout that lacks the Autopilot project modules.

## 0.8.0 (2026-12-22)

- **The release signing key changed.** Confirm the new fingerprint independently before updating. See [the key change](README.md#signing-key-change-for-080).
- Register a local Git checkout or folder, check a proposed Python change against its original revision and review the diff without running it.
- `run-copy` (Linux, owner only) checks original and proposed Python code in separate restricted containers. The opt-in `autopilot trusted-copy` queue checks replacements in sequence. See [owner commands](sandbox_next/README.md).
- `projects STATE doctor` reports host prerequisites separately from runtime enforcement.
- Linux VPS login uses a temporary Cloudflare Quick Tunnel with a paired noVNC screen, or SSH forwarding.
- An opt-in fast route recognizes the default Hermes introduction.
- Windows and macOS remain Preview. Trusted execution is not enabled.

## 0.7.5 (candidate, not published)

- Check a task against the current files, actor and expiry before handing off a copy.

## 0.7.4 (2026-12-21)

- Adaptive Auto, CSV routing and desktop paste checks.
- Optional [Native MCP](docs/native-mcp.md) with a single-owner [local relay](docs/private-relay.md) and persistent queue. Existing connectors are not migrated.
- macOS arm64 Preview: small plain documents, no MP4. Windows Preview: private profile checks, setup and locking.

## 0.7.3 (2026-12-21)

- Attach to a dedicated Dot chat on Linux without restarting Chrome.
- Auto answers greetings and short numeric questions directly. Explicit Astra requests stay on the helper route. Replace old Sol IDs with `dot-auto`.
- Ask about an earlier image without uploading it again while the conversation and helper still match.
- The Provider blocks automatic replay of ambiguous sends.

## 0.7.2 (2026-12-19)

- **Behavior change:** the OpenCode JSON wrapper treats an incomplete final step as an error. Set `DOT_OPENCODE_RECOVER=export` to check a public CLI export instead.
- Separate Hermes Thinking catalog on `/hermes/v1`.
- Structured history no longer loses lines based on keywords. Oversize messages fail before dispatch.
- A silent OpenCode JSON client stops after 300 seconds.
- `provider connect --cline` and `provider disconnect --cline` guide a separate IDE profile.
- See [compatibility and migration](docs/provider-clients.md).

## 0.7.1 (2026-12-19)

- Provider setup, profile management, local Chrome and temporary remote login.
- Fresh Dot pairing recognizes the standard English welcome.
- Long structured prompts keep repeated spaces and protect link-like text.
- Local file review before sharing, plus scoped MCP checks.

## 0.7.0 (2026-12-19)

- Optional loopback [Dot Provider](provider/README.md) with streaming, local document extraction and browser-only image delivery.
- [Configured Autopilot projects](docs/autopilot/project.md): offline queue, pinned files and images, disposable builds, output checks and clean patch replay.
- Separate client configurations for Hermes and OpenCode.
- Private profiles, API keys and pending turns from 0.6.0 are not migrated.

## 0.6.0 (2026-12-18)

- Experimental Dot Provider for file-based replies over MCP.
- Experimental Autopilot v2: text jobs across configured slots, with up to two corrections.
- Experimental Hermes snapshot tools.

## 0.5.0 (2026-12-16)

- Local Autopilot, as a source distribution.

## 0.4.0 (2026-12-12)

- Preview the files an agent will see before sharing them.
- Track tasks in the dashboard and recover work from checkpoints.
- Check proposed changes on a fresh copy. `export --resume` reuses a passing run only when inputs and results still match.

## 0.3.0 (2026-12-12)

- Register projects, move Review findings into Fix and restore checkpoints.
- Review supports Python, JavaScript, TypeScript, Go and Rust.
- Offline dependency builds from pinned Python wheels.
- Linux arm64 images.

## 0.2.0 (2026-12-10)

- Start with a prepared copy of your own project through `connect --task`.
- Clean up a session's containers if the tunnel client stops. A saved patch stays available for `export --resume`.

## 0.1.0 (2026-12-10)

- First Linux x86-64 release: `base`, `python-tests` and `pdf-ocr` images, disposable demo, doctor, and patch and test export.
