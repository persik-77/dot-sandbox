# Operator reference · v0.4.0

Use `sh ./dot-sandbox --version` for the checkout and `~/.local/bin/dot-sandbox --version` for the managed launcher. Only the latter follows the active update selector. See [installation and rollback](compatibility.md#managed-installation).

Use an absolute, owner-only DOT_HOME. Named tasks are stored in tasks/NAME-RANDOM. With multiple runs use an explicit TASK path. Protected operations need the original task permissions, usually the trusted host administrator. Do not run client agents as root.

* init defaults to fix when committed checks exist. Choose --mode, --profile, --task, repeat --exclude, and use --new src/ to permit additions. For custom checks use project add. Preview exclusions are temporary. Runtime files and untracked changes are outside the commit.
* env list shows targets. env auto NAME --build checks a tag derived from architecture, dependency manifests and trusted recipes. env rebuild NAME --profile python rebuilds it. Only build on a trusted daemon. The image ID is saved after offline probes. Project manifests inform the key. Use build-env for local hash-locked wheels. Never run project install scripts on the host.
* doctor NAME records diagnostics. verify TASK runs protected commands against baseline and patched copies. Python checks use compileall, Ruff, mypy and pip check. Integration and benchmark filenames select extra checks. A benchmark wall-time ratio over 1.2 fails. Docker startup is included. Failure IDs are parsed observations. Missing counts remain unknown.
* history TASK validates checkpoints. restore TASK 1 [NEW_PATH] creates a copy. Scoped tasks get an initial checkpoint and a successful export checkpoint. A relay already permitted to read protected state can save before large requests, on changes (DOT_CHECKPOINT_FILES, default 5), after active time (DOT_CHECKPOINT_SECONDS, default 300), and on disconnect. Stop editors before manual checkpoint save. Abrupt process death can prevent final capture.
* handoff TASK writes a private packet. Review all source and diffs before sharing. Treat agent content as untrusted. compare RESULT1 RESULT2 [RESULT3 ...] --verify replays protected checks. Relative failures use the first result.
* dashboard --once prints available measurements. A missing measurement is not a zero.

## Storage and recovery

Use `dot storage` for inventory and `dot clean --dry-run --days 30` to see resource IDs, reasons and estimated bytes. Stop editors and clients first. Use only a dedicated local daemon and the same private state and configuration roots. Inaccessible protected tasks, locks, active sessions, changed workspaces and uncertain ownership block reclamation. An operator cannot safely reclaim another user's state by pointing sudo at it.

`dot clean --apply` alone removes stale diagnostic records only. For one listed resource use `dot clean --apply --resource EXACT_ID --days 30`. This repeats the checks. No global prune runs.

* `tasks/NAME-SUFFIX` compresses an unchanged, aged, passing scoped export. The archive includes Git and output files. Verification includes a trial restore. The export, original baseline, checks and checkpoints remain. Use `dot clean --recover NAME-SUFFIX` before resuming the task. Recovery never replaces an existing workspace. After an interruption inspect any `.archiving` directory and keep it until recovery is verified.
* `duplicates/NAME-SUFFIX` requests kernel block sharing for identical checkpoint data, without replacing either path. Requires a filesystem supporting FIDEDUPERANGE. Reported ranges may already be shared.
* `images/KEY` targets an aged, locally recorded dependency image by immutable ID. Other tags or references block it. Rebuild with `env` if needed. Image size is not a guarantee of free space because layers can be shared.

## Separate operator and administrator

For a named, scoped task prepared with the operator's primary group, use an administrator-controlled installation readable by the operator. Do not execute an operator-writable checkout as root. The operator owns private state and `tasks/` (0700). The individual task is root-owned (0710, trusted operator group); the disposable workspace belongs to 65532. Neither the operator nor their primary group may be 0 or 65532. Keep the manifest, protected tests and checkpoints inaccessible to the agent.

Run `dot start NAME --local` as the operator. In both terminals set `T` to the exact absolute task directory printed, `U` to the numeric operator UID, `C` to their absolute XDG_CONFIG_HOME (normally `/home/USER/.config`), and `APP` to the trusted installation. On Linux the administrator can authorize a foreground observer for **one** relay:

```sh
sudo sh "$APP/dot-sandbox" observe "$T" --operator-uid "$U"
```

After readiness the operator runs `sh "$APP/dot-sandbox" connect --task "$T" --image "$IMAGE" --session NAME` using the prepared local image ID. Never elevate the relay or tunnel. Each observer checks the local peer UID and receives only bounded before/after signals; it saves on relay disconnection and exits. Start another for another relay. Without it, non-root editing remains possible but no protected mutation snapshots are taken. A killed observer cannot save a final snapshot.

After stopping all sessions, use `sudo sh "$APP/dot-sandbox" export "$T"`. Scoped `tests-passed` snapshots contain the tested candidate, not later workspace edits. Notes are unverified. Only conclusive suites can skip execution on `--resume`. Standalone protected Python checks rerun; an identical `exit-only` success need not create another result directory. It is not suite evidence and cannot authorize cleanup. Explicit empty or skipped test reports return nonzero. Re-export older results with the current verifier. After retention, an administrator can target this task only:

```sh
sudo sh "$APP/dot-sandbox" clean --admin-task "$T" --operator-uid "$U" --config-home "$C" --days 30 --dry-run
sudo sh "$APP/dot-sandbox" clean --admin-task "$T" --operator-uid "$U" --config-home "$C" --days 30 --apply --resource "duplicates/${T##*/}"
sudo sh "$APP/dot-sandbox" clean --admin-task "$T" --operator-uid "$U" --config-home "$C" --days 30 --apply --resource "tasks/${T##*/}"
sudo sh "$APP/dot-sandbox" clean --admin-task "$T" --operator-uid "$U" --config-home "$C" --recover "${T##*/}"
```

Apply only a listed resource after inspecting the plan. Recovery is separate. This interface never takes a project command or image from operator state. It opens the selected task without following links and checks the operator's references and locks in a privilege-dropped process. It requires the same local Docker daemon and Linux `/proc`. A busy observer, active session or unsupported filesystem is not a reason to bypass a guard.
