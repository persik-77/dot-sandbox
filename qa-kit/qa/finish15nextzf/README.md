# Isolated verification of finish15nextzf

Acceptance has four levels. Run each in a **separate process**. Do not copy the QA kit into the trees under test or install from an active working copy. This kit downloads nothing, does not change active installation pointers and does not test Docker.

| Gate | What it proves | What it does not prove |
|---|---|---|
| preflight | Inventory, bytes and installer and update contracts using in-memory fixtures | Actual installation, signature, applying an update |
| clean | Clean private launcher from a full checkout, separate local task, reopening, launcher removal with data preserved | Core installation via install.sh, Bridge, Docker or a real agent launch |
| switch | Two independent checkout + launcher + state sets, switching to the new one and back to the old one | SQLite migration or rollback of the new version's data |
| core | Signed local Core package on a compatible previous version: preview → apply → rollback preview → rollback apply | Installing Autopilot and tools from the Core package |

## Before running

1. All modes require clean Linux with Python 3.11+ and SQLite. Do not use optimization. Choose a trusted interpreter without third-party startup code. Operator modes also require a separate regular user, a private disposable offline environment, trusted system python3 and /bin/sh, direct paths without symlinks and a filesystem with hardlink, flock and fsync support. No sudo, shared working directories, private keys or real data.
2. For the current snapshot, the external INPUT.sha256 has SHA-256 `dd513730de047e4e022e5bc4bf83afa7ff5215adf12521764c3b7e0d84127493`. Do not recalculate this pin from an unverified checkout. All files must match it, with no extras (including caches). Use a separate export without .git. Any inventory change, including overlaying new edits, requires a new independent manifest and fresh verification; this procedure will stop. The supplied list's checksum alone does not authenticate its source.
3. Keep QA, snapshots, manifests and a dedicated evidence location separate. Do not use '..' components in arguments. Operator modes require prior permission and a **new** directory for each run under an existing separate private parent. The code does not automatically delete evidence. After stopping, do not repeat application on the same data.
## In-memory verification only

From the root of AP100/finish15nextzf:

```sh
python3 -I -B -S 1/out/files/qa/finish15nextzf/lifecycle.py preflight base INPUT.sha256
```

This command does not start installation. It verifies 361 files before and after, the 50-file Core inventory and its separate 49-file binding, 31 required launcher paths and a local sample of contracts. For the packager, a static byte set replaces Git; update and launcher creation scenarios use in-memory fixtures. An additional Python check blocks any attempt to write or launch an external process during the profile-specific tests. This is not container isolation. The file count and expected version apply only to this snapshot.

## Three runs for the Hermes operator, not to be performed in Dot

Set environment variables to absolute paths in the disposable environment. Do not use UAC/sudo, real working paths, active accounts, network access or access to the live service. No external sends. Each operation requires separate permission. Only explicitly specified inputs are used; no mode downloads missing items.

- QA is the directory containing this kit. NEW and NEW_LIST are the complete verified candidate and its original INPUT.sha256. WORK is a separate empty 0700 directory outside both copies. Each command requires its own subdirectory to be absent.
- OLD, OLD_LIST, OLD_PIN are a previously accepted compatible full checkout, its independent inventory in SHA-256 + two spaces + name format, and the preverified SHA-256 of the inventory itself. A **different** snapshot is required. Do not use a deliberately corrupted copy as the previous version. Old and new dependencies and interpreters must be compatible.
- Core also requires offline access to OpenSSL and a signed distribution from the current verified commit: RELEASE is a directory containing manifest.json, manifest.sig and the standard native amd64 or arm64 ZIP. COMMIT is the independently established full commit ID of 40 lowercase hex digits. PUB and PUB_PIN are an external file containing only public verification material in SubjectPublicKeyInfo PEM format and the independent SHA-256 of **the file bytes**. Do not supply private material. Without a signed artifact or trusted source, do not create substitutes; leave Core NOT_RUN.

Before starting, record revisions and inventory hashes, Linux/Python versions, architecture and the SHA-256 of the QA script itself. Each block requires exit code 0, a final gate_complete record with status PASS and input_unchanged=true. Save stdout and stderr logs in separate new files outside the checkout. Stop on error. Missing input means NOT_RUN; an incomplete or interrupted run is BLOCKED pending independent reconciliation, not PASS. Do not lift restrictions to get a passing result.

### A. Clean Autopilot launcher

```sh
python3 -I -B -S "$QA/lifecycle.py" clean "$NEW" "$NEW_LIST" \
  --operator-approved --new-work "$WORK/clean"
```

Verify an empty private prefix after dry-run, a single 0700 launcher, its binding to the exact checkout, a local task in CREATED, state and history reads in new processes, removal preview, removal of only the launcher and byte-for-byte preservation of state. The --help output alone does not count as success. Nothing is sent to the agent queue.

### B. Switching Autopilot and switching back

```sh
python3 -I -B -S "$QA/lifecycle.py" switch "$NEW" "$NEW_LIST" \
  --operator-approved --new-work "$WORK/switch" \
  --previous "$OLD" --previous-manifest "$OLD_LIST" --previous-pin "$OLD_PIN"
```

The old and new checkouts stay in place. Use two distinct prefixes, two HOME directories, two DOT_HOME directories and two Autopilot databases. Switching means explicitly launching the new pair; switching back means reopening the old pair with the previously recorded ID and history. The command does not update the database in place and never opens new state with old code. If no accepted old checkout is available, run only A separately.

### C. Managed Core: signed update and standard rollback

```sh
python3 -I -B -S "$QA/lifecycle.py" core "$NEW" "$NEW_LIST" \
  --operator-approved --new-work "$WORK/core" \
  --previous "$OLD" --previous-manifest "$OLD_LIST" --previous-pin "$OLD_PIN" \
  --release "$RELEASE" --commit "$COMMIT" --public-pem "$PUB" --public-sha256 "$PUB_PIN"
```

Call the updater.py entry point of the previous verified checkout, not the install.sh shell wrapper. The package must match the current candidate byte for byte at all 50 paths; the old and new 49-file bindings must differ. After preview, active.json is absent. After apply, verify directories, hashes of both trees, version and env list. Rollback preview leaves the pointer unchanged. After rollback --apply, verify the restored path and hash mappings, previous version and profiles. Signature verification remains a standard part of the updater. This procedure does not verify installation of system dependencies, the install.sh Core wrapper, optional modules, Docker or actual delivery. Packaging Core does not replace check A or B.

Before handoff, do not publish private paths, internal task IDs, SQLite contents or key material. Keep a separate result for each row; do not combine fixture and live operation totals.
