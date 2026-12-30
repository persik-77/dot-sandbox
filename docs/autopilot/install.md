# Install or remove the Autopilot launcher

This is an **offline, checkout-bound launcher** for the [Autopilot candidate](README.md), not a system installer. These are instructions for a later, approved operator check. A dry-run is not evidence of a clean Linux install.

## Before you start

Use a regular Linux user and a trusted `/bin/sh`, `dirname` and `python3` 3.11+ with SQLite on a trusted PATH. Use a clean interpreter with no unrelated `autopilot` package, startup hooks or unreviewed site packages. Use the independently verified, complete 0.7.1 source archive or checkout containing [install-autopilot.sh](../../install-autopilot.sh), not a Core ZIP, a patch alone or individual Python files. Verify its revision and file contents against the reviewed source. Do not use a checkout writable by an agent. Never use sudo for this launcher.

Keep the checkout at its original path. The launcher calls the existing `dot-sandbox` via `/bin/sh`; it does not duplicate the CLI, copy files out of the checkout or authenticate future edits to it. Keep Core (including `dot.py`, `core.py` and `policy.py`), the full `autopilot/` namespace including `commands.py`, `release.py`, `runtime/` and `verification/`, and all other original dependencies together. The preview checks for SQLite support and inspects the required paths without running the application. It rejects a local module or package initializer that would shadow the `autopilot/` namespace. A conflict outside the checkout, such as a package in the interpreter's site directories, can still prevent startup. It cannot verify file contents, authenticate future changes or guarantee that a command will run.

Use a local filesystem with hard links, directory locking and directory sync. The installer and required files must be nonempty, readable, regular files with one link. Files and directories must belong to you or root and not allow group or other writes. The only exception for shared writes is a trusted sticky **ancestor** such as `/tmp`. Keep the checkout and prefix out of other users' and agents' control. Do not edit or move them during use. The installer takes an advisory prefix lock, which coordinates other copies of this installer only.

No package manager, network, Docker, browser, tunnel, account or model is needed for launcher setup or local task management. The separate [Core demo](../../README.md#try-a-local-demo) has its own prerequisites. The launcher does not install Bridge, enable Hermes, change shell profiles or edit PATH.

## Preview, then choose

From the checkout root, choose a **new**, dedicated, absolute directory in a private local location outside your source and state trees. Use printable paths without links or `..` components. Do not put the checkout inside the prefix either. Stop if creation fails; do not change permissions on an existing directory to make it pass.

```sh
python3 --version &&
  sh install-autopilot.sh --help &&
  prefix="${HOME:?}/dot-sandbox-46-bin" &&
  mkdir -m 700 "$prefix" &&
  sh install-autopilot.sh install --prefix "$prefix" --dry-run
```

The `mkdir` is a manual preparation step. The script itself defaults to **dry-run**; `--dry-run` makes this explicit. It requires an existing directory you own with mode 0700. **Stop on any error or warning.** An overlapping path can be previewed, but the installer will not apply it. A busy prefix means another operation may still be active. Wait for its outcome and inspect the directory, rather than forcing a retry.

Only after authorization and a clean preview, install as the same user. The help command runs only if installation succeeds:

```sh
sh install-autopilot.sh install --prefix "$prefix" --apply &&
  "$prefix/dot-sandbox" autopilot --help
```

Only `$prefix/dot-sandbox` is installed (mode 0700). The checkout launcher reads the interpreter version with `-V` and leaves standard input available for a piped goal. If it exits with code 127, verify that a trusted Python 3.11+ interpreter is on PATH and that its standard version banner is available. It will not replace another file. Use that exact path rather than a previously installed command or Graphviz's `dot`. Alternatively, skip installation and use `sh ./dot-sandbox` in the same checkout. Follow the [local example](README.md#try-a-local-task) in a fresh private state directory. A successful help screen verifies command routing only.

## Clean Linux acceptance (manual, NOT_RUN)

On a fresh, authorized test machine with a reviewed revision and no live accounts, record the revision, Python version and check outcomes. Keep private paths, goals and credentials out of evidence.

1. Preview in an empty prefix. Check that it stays empty and that a foreign destination is refused without modification in a separate disposable fixture.
2. After approval, verify that installation adds only the expected private launcher. Check the help screen and the [local task example](README.md#try-a-local-task) through its **absolute path**, using a separate private state root. Reopen a terminal with the same state root, inspect the task and check its history. No agent should be contacted.
3. Preview removal, then remove only with approval. Confirm that the launcher is gone, the original revision is unchanged and task data is intact. An empty preview or a successful help command alone does not pass this check.

## Remove or roll back

Stop anyone using this launcher first. Review task status, record any pending work and retain evidence you need. Use the **same checkout, prefix and user**. Preview first:

```sh
sh install-autopilot.sh uninstall --prefix "$prefix" --dry-run
```

Only if the preview identifies the intended launcher and removal is authorized:

```sh
sh install-autopilot.sh uninstall --prefix "$prefix" --apply
```

An absent launcher needs no action. A dry-run only checks the plan. It does not test whether this filesystem permits hard links or durable directory updates. If installation reports an error, inspect the prefix before doing anything else. The script checks file type, owner, mode, link count and exact launcher bytes for this checkout, then rechecks metadata. It cannot distinguish an identical copy from the original. If the operation fails or is interrupted, a file may already have been added or removed. Inspect the directory and original checkout manually before retrying. Do not delete unknown entries. You can remove an empty dedicated directory separately with `rmdir "$prefix"`.

This does **not** erase private goals, the database, checkpoints, exports, Docker images, credentials, the checkout or any previous installation. Keep state protected; archive or remove it separately only after review. To roll back, use the previous verified checkout and its own state; do not point an older version at a newer database. Optional [Bridge](../public-bridge/README.md) and [Hermes Tools](../hermes-tools/README.md) have separate removal steps.
