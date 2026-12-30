# First local project

[Which delivery do I have?](README.md) · [Local goal](#record-a-local-goal) · [Core demo](#run-the-core-demo) · [Practice repository](#prepare-a-practice-repository)

Choose one path. **Autopilot** records a goal without running it. **Core** prepares and checks a copy of selected files. Neither path below requires a live client. The commands are instructions for an authorized operator, not a record of checks already performed.

Start in the root of a complete, independently reviewed checkout on Linux. Use a regular user, a clean Python 3.11+ installation, a trusted command search path and a private, absolute home directory. Keep state outside the checkout, shared mounts and synced folders. Use `sh ./dot-sandbox` rather than guessing which program is named `dot`. Stop at the first failure. Never work around a permission error by opening up a private directory.

## Record a local goal

Use the candidate checkout with `install-autopilot.sh` and Python with SQLite support. You do not need a launcher installation, Docker, an account, a key or a network connection. The Core v0.4.0 tag alone is not sufficient.

```sh
python3 --version &&
  sh ./dot-sandbox autopilot --help
```

Choose a **new** directory. If creation fails, stop. Even `status` can initialize a database. Keep the following commands in the same terminal.

```sh
state="$HOME/dot-practice-autopilot" &&
  mkdir -m 700 "$state" &&
  export DOT_SANDBOX_AUTOPILOT_ROOT="$state" &&
  sh ./dot-sandbox autopilot status --json
```

Expect an empty `tasks` list. If it is not empty, stop and check the state root. To save one harmless example, run this once:

```sh
printf '%s\n' 'Fix the addition error in sums.py and keep its existing public API.' |
  sh ./dot-sandbox autopilot start practice --json
```

`practice` is a label, not a path or a grant of access. Save the returned `task_id` and check the state. `CREATED` means queued locally. For `NEEDS_INPUT`, read the question in `inspect`; this CLI cannot answer it. Do not edit the database or use resume to bypass a hold.

Paste the 32-character lowercase hexadecimal ID when prompted:

```sh
printf 'Task ID: ' &&
  IFS= read -r task_id &&
  sh ./dot-sandbox autopilot inspect "$task_id" --json &&
  sh ./dot-sandbox autopilot history "$task_id" --json &&
  sh ./dot-sandbox autopilot report "$task_id" --json
```

For this new record expect `report.status` to be `NOT_RUN`. An `UNAVAILABLE` report cannot verify an outcome either. A zero command exit code is not a completed task. No worker runs when you close the terminal. To reopen the record, use the same user and set `DOT_SANDBOX_AUTOPILOT_ROOT` to the **same absolute path** before using `status`. Do not repeat `start` after an interrupted request: it creates a new task.

For a disposable goal you no longer want, check the ID again and choose `sh ./dot-sandbox autopilot cancel "$task_id" --json` only if you intend to cancel it. Cancellation does not erase the private goal or journal. See [task controls and limits](autopilot/README.md) and [optional launcher setup and removal](autopilot/install.md).

## Run the Core demo

This is a different workflow. Use native Linux amd64 or arm64, Git, an approved local Docker daemon and a trusted administrator-controlled checkout. Docker access is privileged. The smoke check can invoke sudo; **never elevate an agent, an operator-writable checkout or an untrusted interpreter**. Use a dedicated test machine.

With a matching, independently verified local image already available:

```sh
sh ./dot-sandbox --version &&
  sh ./dot-sandbox setup --check &&
  sh ./dot-sandbox setup --smoke
```

`--check` expects an image and does not build one. If it is missing, stop. Either [restore a verified offline set](compatibility.md#optional-offline-archives) or, only on an approved networked build machine, use `sh ./dot-sandbox setup --build --smoke` instead. Building downloads dependencies and may replace the local image tag.

Look for `read -> failing test -> patch -> passing test -> Git diff`. The demo changes subtraction to addition in a disposable fixture. It does not involve a personal project, a tunnel or a real agent.

## Prepare a practice repository

Use the full source distribution, not just the updater ZIP. The following exercise starts from a committed, account-free Python bot. It needs the Core prerequisites above, a trusted local Git configuration for disposable commits and a separate private Core state directory. Use an operator with a trusted primary group; neither UID nor GID may be 0 or 65532.

```sh
repo="$HOME/dot-practice-repo" &&
  home="$HOME/dot-practice-core" &&
  mkdir -m 700 "$repo" "$home" &&
  export DOT_HOME="$home" &&
  cp examples/python-bot/bot.py examples/python-bot/test_bot.py "$repo/" &&
  git -C "$repo" init -q &&
  git -C "$repo" add -- bot.py test_bot.py &&
  git -C "$repo" commit -m 'Record the practice baseline'
```

Do not reuse existing directories. `DOT_HOME` selects Core state, not the Autopilot database. No Git remote is needed. Inspect the selected files before sharing even a copy; only committed bytes are used.

```sh
sh ./dot-sandbox init practice --repo "$repo" --mode build --task 'Add /triple for the same inputs as /double. Preserve /double.' &&
  sh ./dot-sandbox preview practice
```

Expect `bot.py` as source and `test_bot.py` as a protected check. At the exclusion prompt press Enter only if the scope is correct, then confirm the save with `y`. If HEAD or scope changes, review the new selection under a fresh name.

```sh
sh ./dot-sandbox env auto practice
```

This prints the proposed profile and tag. It **does not build or select** the image for the saved project. A base smoke image alone is not the Python profile. On an authorized build machine, use the following step to build or validate the cache and bind the project to the image. Without an approved image or build, stop here.

```sh
sh ./dot-sandbox env auto practice --build &&
  sh ./dot-sandbox doctor practice
```

Only continue after a conclusive, passing baseline. Resolve missing tools, collection errors or failures first. This next command can invoke sudo to create the isolated copy. Have the administrator verify the executable, source and destination first.

```sh
sh ./dot-sandbox start practice --local
```

Record the absolute path after **Task:**, not **Workspace:**. This prepares a copy but does not edit it or start a tunnel. If you only wanted a preparation check, stop here. For a separately authorized editing session, expose only this disposable workspace through the [connection procedure](../remote/README.md), never the original repository, protected tests or private state. Starting the named project again makes another copy.

### Review a candidate

Stop all writers and clients. The trusted administrator must verify the exact task path and use the same reviewed checkout and local image. The protected manifest is root-owned. Do not loosen permissions to make an unprivileged export work.

```sh
printf 'Absolute task directory: ' &&
  IFS= read -r T &&
  sudo sh ./dot-sandbox verify "$T" &&
  sudo sh ./dot-sandbox export "$T"
```

Check the baseline and candidate rows in the verification output. In the printed results directory, inspect `changes.patch`, `tests.log` and `result.json` together. Confirm the expected commit, image, patch hash and check results. An `exit-only` receipt is not a passing test suite. An unchanged workspace can yield an empty patch. The original bot tests cover `/double`, not the requested `/triple`: require separate evidence that `/triple 7` returns `21` and invalid input is rejected before accepting the change. Nothing is merged automatically.

Preserve the task path and receipts on failure. See the [operator and administrator split](reference.md#separate-operator-and-administrator), [storage and recovery](reference.md#storage-and-recovery) or [troubleshooting](troubleshooting.md).
