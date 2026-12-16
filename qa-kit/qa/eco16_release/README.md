# Eco16: independent verification on disposable copies

This is a separate check of the current exported tree, not Review46 acceptance or release authorization. All commands below are **for a future approved run in an isolated test environment**. The distribution contains no run results.

## What to prepare

Require a clean disposable Linux environment without network access or access to the active installation, trusted Python 3.11+ with SQLite, /bin/sh, dirname and system python3, with no third-party packages or startup code. Do not use optimization, sudo, real state or accounts. Operator stages require a regular user and a private local filesystem with hardlink, flock and fsync support. Python safeguards against unexpected operations do not replace OS isolation.

**QA** is a separate trusted read-only directory outside the source tree. Put four regular files in it at the same level, without links. The reviewer must independently verify the code and its SHA before running it. Do not load the harness from the tree under test.

| Name in QA | Origin | SHA-256 |
|---|---|---|
| lifecycle_copy.py | qa-kit/qa/eco16_release/lifecycle_copy.py from the reviewed distribution | 4bda46b2dfd06528b274a67dfcf64faa07e3ace4b651196ed1b20aeec26c63c5 |
| lifecycle.py | Original qa-kit/qa/finish15nextzf/lifecycle.py | 917d39b4258f04ee8f6feffb1530f5fbfe511b5e6a611532d18e9d1183868b07 |
| validate_deploy15ze.py | Original tools/validate_deploy15ze.py | 676a9b402c72754d48fd156cf1c2dc36096dcd97835857e139edaf0cf48374e5 |
| eco16-input.sha256 | Unchanged external INPUT.sha256 for task eco16-repo-release | dadf02f70fd89647168332204fc0a9ab9da21b56a269b3828ebcb0bc4554b36c |

**NEW** is a frozen complete copy of the export under test, including all QA input files. Do not overlay external QA on it. **LIST** is a separate canonical manifest of all of NEW: ASCII, lines sorted by path, 64 lowercase hex digits, two spaces, relative path and LF. **PIN** is the SHA-256 of the LIST bytes, obtained in advance from an independent reviewer. All additions require approval. Do not derive PIN from the supplied list. Neither this program nor a matching SHA authenticates the reviewer.

Preserve all 368 original eco16 paths and their bytes. This procedure does not apply to changed bytes; stop pending a new review. For the original baseline, LIST may be a separate copy of the original INPUT if that exact manifest was independently approved. Adding files requires a different complete LIST and its independent PIN. Do not change PIN in rc-lifecycle.py or the old qa-kit. Their main functions target different inventories. This procedure uses only verified functions from the original kit and an explicit external check of the current inventory.

Set all paths to absolute, direct paths with no symlinks, nesting within one another or “..” components. Inputs must remain immutable throughout verification. No extra files, .git, caches, extra empty directories, hard links or special files are allowed.

## Read-only preflight

~~~sh
python3 -I -B -S "$QA/lifecycle_copy.py" preflight \
  --checkout "$NEW" --manifest "$LIST" --sha256 "$PIN"
~~~

The validator checks the complete inventory, protected files and 113 J4 items; it reports Review46 history separately. The paths of six modules are checked before loading. The original qa-kit then runs only its in-memory sample: 4 distribution checks, 3 launcher checks, 8 update checks and 3 Verifier checks. All 18 are required, with no skips. It checks 50 Core files and the 49-file binding, plus 31 launcher requirements, 26 of them outside Core. Inputs and QA are rechecked. This mode creates no pointers or installations and performs no signing or rollback.

Run the 16 new harness unittest cases separately in the already verified integrated tree using temporary synthetic data. They require a private TMPDIR and a filesystem supporting links. Receipt checks use a mock child process result, do not launch the installer and do not prove that the stages below work.

~~~sh
python3 -I -B -S "$NEW/tests/test_eco16_release_lifecycle.py" -v
~~~

## Only with separate operator approval

Set **WORK** in advance to an existing, separate owner-controlled directory with mode 0700. The clean, switch and core subdirectories must not exist. Each block creates fresh byte-for-byte copies, verifies them and requires an exact match to the result of a separate preflight on the copy. Original paths are not passed to the installer or updater. Each stage has its own HOME, DOT_HOME and state, with no download command, automatic retry or cleanup. Private disposable data remains available for investigation.

**A. Clean launcher.** Preview, install only the private launcher, create a local task in CREATED, reopen it and inspect history, preview removal and remove the launcher while preserving state bytes. Does not test install.sh, Bridge or delivery.

~~~sh
python3 -I -B -S "$QA/lifecycle_copy.py" clean \
  --checkout "$NEW" --manifest "$LIST" --sha256 "$PIN" \
  --operator-approved --new-work "$WORK/clean"
~~~

**B. Switch Autopilot and switch back.** OLD is a different compatible, previously accepted full export; OLD_LIST and OLD_PIN are its independent inventory and SHA. A documentation-only change is insufficient. Use two independent launcher + state pairs. Switching back opens the old task with the old version. This is neither migration nor rollback of the new database.

~~~sh
python3 -I -B -S "$QA/lifecycle_copy.py" switch \
  --checkout "$NEW" --manifest "$LIST" --sha256 "$PIN" \
  --operator-approved --new-work "$WORK/switch" \
  --previous "$OLD" --previous-manifest "$OLD_LIST" --previous-pin "$OLD_PIN"
~~~

**C. Signed local Core update and standard rollback.** Also require offline OpenSSL, a previously signed RELEASE directory with manifest.json, manifest.sig and dot-sandbox-linux-ARCH.zip for amd64 or arm64, a verified COMMIT (40 lowercase hex digits), a separate public SubjectPublicKeyInfo PEM in PUB and an independent SHA of its bytes in PUB_PIN. Private key material is prohibited. If these inputs are missing, leave the status NOT_RUN; do not create substitutes.

~~~sh
python3 -I -B -S "$QA/lifecycle_copy.py" core \
  --checkout "$NEW" --manifest "$LIST" --sha256 "$PIN" \
  --operator-approved --new-work "$WORK/core" \
  --previous "$OLD" --previous-manifest "$OLD_LIST" --previous-pin "$OLD_PIN" \
  --release "$RELEASE" --commit "$COMMIT" --public-pem "$PUB" --public-sha256 "$PUB_PIN"
~~~

The previous copy's standard updater verifies the signature and performs preview → apply → rollback preview → rollback apply. Require distinct 49-file bindings and the exact bytes of all 50 distribution members. Check versions, profiles, both pointer directions and the preserved tree after switching back. This does not install system dependencies.

## How to read the evidence

For each run, save stdout, stderr, exit code, UTC time and test environment version separately outside the tree. A stage succeeds only with code 0, empty stderr and exactly one JSON object with schema=eco16-copy-qa/1, the expected gate, candidate and runner, gate_status=PASS and input_unchanged=true. For operator modes, also inspect operator_copy.result and steps. Nested offline refers only to preflight. Harness tests produce a standard unittest report.

Missing prerequisites mean NOT_RUN. An error, unrelated receipt, interruption, incomplete or unreliable observation means BLOCKED. Stop, preserve private evidence and do not repeat the operation. State after interruption is unknown until manual reconciliation. A separate review46.bytes=BLOCKED still bars release regardless of successful preflight; release_authorized is always false. Live acceptance, the full test suite, signing and publication are outside this procedure.
