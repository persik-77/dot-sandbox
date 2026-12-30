# Owner tools · 0.14.1 (experimental)
 These commands require the full checkout and Python 3.11+. On Linux use a new, empty private directory (mode 0700) outside the selected source. No grants are issued by registration.

    ./dot-sandbox playground demo
    ./dot-sandbox playground preview-json | ./dot-sandbox permissions inspect
    ./dot-sandbox projects /absolute/private/state init
    ./dot-sandbox projects /absolute/private/state add sample /absolute/project main.py
    ./dot-sandbox projects /absolute/private/state list
    ./dot-sandbox projects /absolute/private/state manifest sample
    ./dot-sandbox projects /absolute/private/state grant sample REVISION ACTOR TASK 600 read main.py
    ./dot-sandbox projects /absolute/private/state scope sample ACTOR TASK read main.py
    ./dot-sandbox projects /absolute/private/state revoke TASK

Run `./dot-sandbox projects /absolute/private/state doctor` to check the registry and revisions, a disposable journal round trip, mount/network namespace creation and cgroup controller visibility. JSON output distinguishes local probes from runtime enforcement. Exit 3 means Trusted is not ready or was not checked. Add a local image ID, `doctor sha256:IMAGE_ID`, to test a real container and its stop control. Exit 0 means ready. No permission is granted by a successful probe.

Use `add-git` instead of `add` for a local checkout with a .git directory. Only selected files are enrolled, not history. For a second project use `reference LIB LIB_REVISION ACTOR TASK 120 read lib.py` before the primary expires. Its deadline cannot exceed the primary deadline. Inspect with `reference-scope LIB ACTOR TASK read lib.py` and remove just that access with `revoke-reference TASK`.

### Check a proposed replacement locally

After enrollment use the actual revision, a fresh task and a separate proposal file:

```sh
./dot-sandbox projects /absolute/private/state grant sample REVISION ACTOR fix1 600 edit-copy main.py
./dot-sandbox projects /absolute/private/state check-copy sample ACTOR fix1 main.py < proposed.py
./dot-sandbox projects /absolute/private/state revoke fix1
```

This owner-only POSIX command checks a Python replacement (UTF-8, LF, final newline, at most 64 KiB and 2,000 lines). It verifies the original manifest and grant before and after the check. It compiles without executing the proposal in a resource-limited subprocess. The JSON contains a unified diff and computed hashes. No tests are run, no approval is granted and nothing is applied. Keep the output private: the diff contains source code.

### Linux Autopilot: queue a single-file fix

Use a trusted local shell, never a worker or model-controlled CLI. Create a private registry and issue a primary `edit-copy` grant as above. Pick a trusted immutable image and the digest of the expected output independently of the proposal. Each task accepts one proposal.

```sh
./dot-sandbox autopilot trusted-copy STATE enqueue PROJECT ACTOR TASK main.py IMAGE_ID EXPECTED_SHA256 < proposed.py
./dot-sandbox autopilot trusted-copy STATE drain
./dot-sandbox autopilot trusted-copy STATE export-copy TASK
```

A drain processes up to 32 existing entries sequentially and exits. New entries wait for the next drain. It does not send source to a model. After interruption, run drain again: it removes containers matching the recorded job label and image and quarantines the interrupted task without replay. If cleanup is uncertain, it stops. Inspect manually and use a new task grant for any retry. Revoking through `projects STATE revoke TASK` stops further checks and export. The private registry contains proposal and patch data. Protect it like the source. Never expose the registry or Docker socket to workers.

The queue uses the same restricted test below. It is not a general Trusted broker: arbitrary project commands, unattended deployment and automatic application remain disabled. For changes across several files use a [Trusted task](../docs/autopilot/trusted.md).

### Local Linux test of a single-file fix

`./dot-sandbox projects STATE run-copy PROJECT ACTOR TASK main.py IMAGE_ID EXPECTED_SHA256 < proposed.py`

This explicit local owner command runs both versions under a selected, trusted, already installed Docker image ID (`sha256:` plus 64 lowercase hex characters) with `/usr/bin/timeout` and `/usr/local/bin/python`. Use a minimal image without secrets and the local Unix Docker daemon. Do not grant the agent Docker access. The owner supplies the SHA-256 of exact expected output including final newline. Both programs must exit zero; the original must mismatch and the proposal match. Only stdout is hashed; any stderr output rejects the run. This checks one observable output, not arbitrary unit tests or the correctness of a program for all inputs.

Each process receives one copy over stdin, no project mounts, no external network, a read-only root filesystem, UID 65532, 128 MiB memory, half a CPU, 16 processes, 3 CPU seconds per process, a 7-second inner timeout and 64 KiB stdout. The host checks the active edit-copy grant and original revision repeatedly and refuses results on expiry, revocation or drift. A normal refusal removes the container. This separate diagnostic does not authorize unattended Trusted execution or automatic application. It has no durable crash recovery or attestation of the whole worker tree. It does not count as a Trusted task.

Use the revision printed by add. TTL in seconds, up to 3600. `reference` is read-only and requires an active primary grant for the same actor and task. `edit-copy` refers to disposable copies, not in-place changes. Local registry records are not sufficient to start execution: authority, enforced isolation and verified tests are required. No activation of external workers or automatic application. OS test success alone does not establish Stable support.
`scope` checks one primary grant against current file hashes, expiry and revocation. A match is a preview, never permission to execute. The read-only reference role cannot be used as a primary grant.

For a primary edit-copy grant, replace `scope sample ACTOR TASK read main.py` with `plan sample ACTOR TASK write main.py`. Pipe in one JSON object with `after_sha`, `patch_sha`, `tests_sha`, `test_receipt_sha` (lowercase SHA-256 digests). The command pins the original file and selected manifest. It does not authenticate supplied evidence, run tests, approve, or apply a patch.
