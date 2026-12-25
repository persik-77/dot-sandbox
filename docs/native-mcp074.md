# Native MCP 0.7.4 — private, opt-in, Linux

One owner, one reviewed disposable copy, one local client over private inherited stdio pipes, one task. Nothing listens. No browser, Provider, model, webhook, HTTP transport, credentials, Docker socket or coding-tools-mcp in this path. This is not a new default or an alias for `run.sh`. Existing profiles, remote access, mcp_task bearer API and coding tools stay separate. Do not relay this stdio capability to multiple principals or attach it to the public bridge. `clientInfo`, a task name, and a return challenge are not authentication.

For work across several files with checkpoints, reconnect and a verified export, see the separate [Trusted task session](autopilot/trusted.md#choose-an-executor). It is opt-in and uses Docker through the owner's process.

## Run offline

From the trusted full checkout, use Linux Python 3.11+, `/usr/bin/git` and libseccomp.so.2. No pip dependencies. The optional generated image/video fixture needs local `/usr/bin/ffmpeg` (not used by the server). Run as a regular account. Tests use disposable directories under `native_mcp074/.tmp`:

```sh
python3.11 -B -m unittest discover -s tests -p 'test_native_mcp074*.py' -v
python3.11 -B -m unittest tests.test_native_mcp074.Wire.test_isolated_change_check_diff
python3.11 -B -m unittest tests.test_native_mcp074.Wire.test_owner_review_fleet_and_recovery
```

The second command drives `smoke.Protocol` through `wire_meter.py` with the actual smoke regression, confirms a scoped read via ReadProof, checks failure before editing, tests again, runs `git apply --check` on the returned Git diff and reads back the sealed result. No edits to the input directory. The third uses the real file_review review and v2 queue with synthetic local inputs.

## Owner terminal and client launch

Choose explicit source files and a **fresh absolute** destination outside that source, under a trusted private parent. Use an existing sandbox-approved non-sensitive input, not a live working tree with writers. Keep `DOT_HOME` outside the source. Example with shell variables `SRC` and `COPY` set to these two paths:

```sh
python3.11 -ISB native_mcp074/prepare.py --source "$SRC" --destination "$COPY" --task case1 --recipient offline-local --file sums.py --file test_sums.py --edit sums.py --check unittest --with-task
```

`prepare.py` is an owner-side full-source utility. Review in a separate terminal, not the MCP stream. It pins `file_review.review_snapshot` bytes, respects exclusions, and stages ordinary data, not executable modes or Git metadata. Without `--edit`, `--check`, `--with-task` there is only selected text discovery/read/search. `--with-task` prompts for one non-sensitive line and enables unverified result return. Decline or any staging error: do not launch. Never reuse a task after uncertainty.

Configure the trusted client to spawn this argv with pipes (expand variables beforehand, never a project-defined launcher):

```sh
python3.11 -ISB "$PWD/native_mcp074/serve.py" --state "$COPY/state" --task case1 --disposable "$COPY/project"
```

Optional Sandbox meter: prefix that argv with `python3.11 -ISB "$PWD/wire_meter.py" "$COPY/state/metrics.json"`. Keep the project argument last. Do not give the client filesystem access to the private state, grant writer or launcher. Stop by closing stdin. Never execute from an untrusted module search path. The Python-only run is for local fixtures; use the isolated target below for the additional container boundary.

## Wire contract

* Standard MCP stdio: one UTF-8 JSON-RPC 2.0 object per LF. `initialize` with protocolVersion, capabilities and clientInfo (name/version), then `notifications/initialized`, `tools/list`, `tools/call`; `ping` supported. Versions 2025-11-25 and 2025-06-18. An unsupported request gets the preferred revision; disconnect if unsupported. Unique string or safe integer request IDs. Results contain JSON text and `structuredContent`; tool refusals set `isError`. Protocol errors are JSON-RPC errors. No batches or unsolicited messages to an unextended smoke client.
* MCP 2026-07-28 is also accepted. It has no `initialize`: each request carries `io.modelcontextprotocol/protocolVersion` and `clientCapabilities` in `_meta`, and an ID must differ only from the request in progress. `server/discover` lists the version. A request without these fields still needs the handshake above.
* `params._meta.progressToken` requests standard `notifications/progress` (0 then 1). Standard `notifications/cancelled` with the running requestId stops a pending check/diff or uncommitted return. Cancellation is best effort, no normal response for a cancelled call; a completed seal wins. Short atomic operations may already be finished. One long call at a time; ping works while busy. Disconnect also cancels pending work.
* Extension only: offer `capabilities.experimental = {"dot-sandbox/events-v1":{}}` and check for the matching server capability. Then `notifications/dot-sandbox/event` reports `task.available`, `operation.cancelled` and `result.recorded` with task, where applicable requestId and result SHA-256. Not a standard MCP subscription, the experimental HTTP Events draft or proof of Dot delivery.
* Discover schemas, do not infer permissions. `list_files`, `read_file`, literal `search_files` (50 locations), `write_file` (whole replacement), `edit_file` (one unique literal), and `apply_patch` (one exact LF `*** Update File:` hunk, no add/delete) operate on the pinned in-memory selection. Write/edit need the current SHA-256 and a unique operation_id. A037's one-string patch uses a canonical path/before/after reservation. A037 retains its own mandatory guard; the offline compatibility test uses its fixture guard, not a production coordinator. `git_status` and `git_diff` compare against the original selection, not the host repository. Git uses temporary trees and `--no-index`, no inherited config or hooks. Diff over 64 KiB is refused, never truncated.
* `run_check(check, operation_id)` only permits owner-bound `compile` and/or `unittest`. No argv, workdir, shell, dependencies, or fallback executor. Only selected `.py` text enters the fresh Python worker. `compile` syntax-checks it; `unittest` supports flat importable names and `test_*.py`, without filesystem imports or stdlib module collisions. The worker starts with isolated Python, closed input after loading, clean environment, no extra descriptors, no-new-privileges and a default-deny Linux seccomp allowlist before project code. No open, networking, spawn or exec. Missing confinement fails closed. 128 MiB address space, 2 CPU seconds, 4 seconds wall time, 16 KiB captured output. A completed failing check reports exit_code 1, not a transport failure. Check results are untrusted observations, invalidated on edit, not proof against malicious test code.
* `read_task` returns prompt, task and a fresh challenge. `return_result(task, challenge, answer, operation_id)` seals the answer, latest check exits, patch and uploaded slots. Only one seal. The owner calls `native_mcp074.workspace.receipt(Path(state), task, recipient)` from trusted code; verify the returned `UNVERIFIED` record, inspect the diff and independently verify outcomes. Nothing is applied automatically. A file reply is not a verified transcript.

## Grant, limits and recovery

The owner-only state directory must be absolute, canonical, mode 0700, owned by the server UID, persistent and separate from the disposable directory. Trust its ancestors and sole writer. Never let a project create or select a grant. `state/<task>.json` is at most 64 KiB: `task`, `recipient` (public IDs), `files` (relative name to lowercase SHA-256 of exact bytes); optional `editable` subset, `checks` list, `prompt`, `media`, `receive`, `fleet`. Use `prepare.py` for text. For an owner-built media grant, obtain separate explicit review of the exact media, names, hashes, direction and recipient before staging. Do not pass opaque binaries through the text review or weaken its gates.

* 1–64 text files, 32 KiB each, UTF-8 with Core path/secret preflight. Simple ASCII paths up to 200 characters. No links, special files, hidden paths, task metadata or output directories. No later traversal or opening of project files. Scanning is heuristic, not a guarantee of absence of secrets.
* `media` maps extra input names to SHA-256. `receive` lists distinct, empty return names. Eight slots total, 128 KiB per decoded file. Inline `get_media`/`put_media` use canonical base64 `data`, exact path and `mimeType`, SHA-256 and returned byte size. `put_media` requires an operation_id and fills each slot once. PNG (`image/png`), PDF (`application/pdf`), plain text (`text/plain`), simple MP4 (`video/mp4`). No URL fields, URI retrieval, rendering, decompression or execution. Binary checks cover signatures/container structure only, not full decoding, malware, embedded links or secret inspection. Treat returned files as untrusted. Enable a prompt for durable return; otherwise slots disappear with the process.
* 512 KiB per frame including LF, 32 MiB inbound per session, 8192 frames, 4096 requests, 256 operation reservations. 120 s idle, 900 s session, 5 s output deadline. No eviction or retry of failed, cancelled or uncertain operations. The exclusive fsynced `.claim` binds the grant before MCP startup. Do not delete this tombstone or relaunch on disconnect. A complete `.result` and matching `.done` digest plus original grant/claim allow receipt lookup only. Missing, mismatched or partial records mean hold for owner reconciliation. Hashes detect inconsistency, not a malicious state owner. Unsealed edits are disposable. A new task needs new review, fresh state and a fresh task ID.

## Offline Autopilot v2 handoff

Use `--with-task --fleet --recipient dot1` for the example; exact v2 slot IDs follow `experimental/workspace/fleet.py`. Dedicate a private single-writer queue to that one job, with a matching prompt and fresh v2 task ID (5–48 lowercase letters, digits or hyphens). Never call the default live transport. With the existing offline `fleet.init(db)` and approved ready job, use:

```python
from native_mcp074.fleet import Handoff
channel = Handoff(state, 'case1', 1)  # state is a Path
fleet.tick(db, send=channel.send, online=channel.online)
```

The first tick commits the v2 claim then writes one digest-bound `.dispatch` invitation. `online` means local handoff capacity only. Launch the private MCP session explicitly after dispatch, not from the scheduler. `fleet.tick` with both injected callbacks again performs lookup only for unknown jobs; absent receipt holds the slot. On restart reconstruct `Handoff` with the same state/task/slot. Only answer text goes to v2's existing exact-answer logic; patch and media remain for owner review. No automatic corrections or launches by this adapter. A new revision needs separate approval. See `test_owner_review_fleet_and_recovery` for the running SQLite example.

## Integrator-only isolated image recipe (not live-tested)

Root `.dockerignore` is deny-by-default and the root Dockerfile is part of the existing Core recipe. Do not change them or production packaging. Use the independent target with this allowlisted tar context from the full trusted checkout (Bash). The build needs the pinned base and Debian package access; apt versions are not frozen. Do not run during offline tests.

```sh
tar -cf - native_mcp074/Dockerfile native_mcp074/{serve,workspace,media,commands,worker}.py policy.py LICENSE NOTICE | docker build -f native_mcp074/Dockerfile --target native-mcp074 -t dot-native:074-private -
```

Run only after review, as an unprivileged user with a matching numeric UID/GID for the staged files, using absolute mount paths without commas. Mount only that task's project read-only and its private state writable. Keep state after exit. For ordinary Linux Docker without UID remapping:

```sh
test "$(id -u)" != 0 && docker run --rm --pull=never -i --network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges --pids-limit=64 --memory=256m --memory-swap=256m --cpus=1 --user="$(id -u):$(id -g)" --log-driver=none --tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m --mount "type=bind,src=$COPY/project,dst=/workspace,readonly" --mount "type=bind,src=$COPY/state,dst=/state" dot-native:074-private --task case1
```

The integrator must verify the image boundary, nested seccomp, permissions and the same stdio acceptance before adoption. Keep the existing coding-tools image and profiles separate. Do not silently substitute either implementation for the other.
