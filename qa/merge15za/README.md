# merge15za • targeted Hermes verification

This is a **plan, not authorization to run**. One TSV contains 265 unique test addresses: 144 previous FAIL + 88 previous NOT_RUN + 33 separate controls for four repair15z modules. They were found in 44 modules of the loaded baseline. This is not a full repository inventory or proof of current test status. The previous sample came from a build without Dot 9. The repair15z snapshot and this candidate also have different hashes.

## Check addresses and bytes without running the project

Keep the kit outside the candidate tree. From AP100/merge15za, using CPython 3.11+ on Linux:

```sh
KIT=3/out/files/qa/merge15za
PIN=87d5139ff71d2948edfdfde108d81fc3e36fd59a679f3aadbbd0fbcc41dcecde
python3 -I -B -S "$KIT/select_cases.py" --checkout base --sources . --sha256 "$PIN"
python3 -I -B -S "$KIT/select_cases.py" --checkout base --sha256 "$PIN" --case F005
python3 -I -B -S "$KIT/select_cases.py" --checkout base --sha256 "$PIN" --group NR_RECHECK
```

The first command matches baseline TSV rows to the sample and checks the entire 347-file snapshot twice. If the kit and clean copy are transferred separately, `--sources` may be omitted, but then raw logs are not checked. Tree hash: SHA-256 over lines of “SHA-256 of bytes, two spaces, path, LF” sorted by relative POSIX path, including hidden files, excluding metadata and mode. Do not modify the checkout between checks. The initial check does not attest to origin or permissions. For a **new** build, require a separate independent inventory; do not adjust PIN to match actual output. Running without `--sha256` computes a fingerprint but does not confirm a predetermined inventory. External evidence and selectors are accepted only with a matching `--sha256`.

TSV: key is the immutable sample label, history the old snapshot's status only or CONTROL, line the original TSV line including the header in the count, prior_reason the original label or broad reason for skipping, group the review order, profile the minimum manual review queue, method the exact path::Class.method. Raw outputs and exception tails are **not executed**. The selector does not import the project or launch processes or tests. Each preview line is text for manual review, not a command for eval, xargs or an automated queue.

## Check order

Separate permission is required before Hermes runs tests on an isolated VPS. Use only a disposable copy of the agreed bytes, without credentials, network, external channels, real UI, recipients, installations or working repositories. Use synthetic temporary directories, local SQLite and a separate unprivileged profile. Verify the copied tree **before** and **after**; do not use 1/out or 2/out for LivePair: config_live path component restrictions also apply to fixtures. Do not change safeguards, timeouts or references to get a passing result. Missing required environment means NOT_RUN. Stop the group on an ambiguous effect or unavailable mandatory restriction. Run sequentially, with a separate log per exact ID, not a general discover run.

1. **Actual A016 conflict, separate from the environment:** F005 checks the first ACK for an old send. Before the fix, the time-window check raised ConflictError; compare the new code against the same unchanged test and CTRL_A016 (C001–C010), including negative cases for clocks, bindings and prior ACK. The old Dot 4 report showed 92/93 → 108/108 on a different copy: do not carry over PASS. Example for this check alone, from the disposable copy's root:
   ```sh
   python3 -B -S -m unittest discover -s tests -p test_ap020.py -k '*.StorageTests.test_r6_first_acknowledgement_uses_the_same_sqlite_time_domain' -v
   ```
2. **Environment first, then business logic checks.** ENV_THREAD (4): F003, F004, F006, F066; ENV_CHECKER (4): F034, F053, F082, F089. Preserve the original exception, thread or child checker creation phase, outcome and time. For local diagnostics, inspect CTRL_CHECKER (6) separately. Unavailable isolation does not authorize another execution mode. A missing thread and HOLD/NO_ISOLATION do not prove a specific limit or automatically explain the next 133 cases.
3. **Mixed symptoms (133): do not blame the environment by default.** Compare PREFLIGHT (54) + OBSERVE (3) with CTRL_PREFLIGHT (12); QUEUE (19) + OTHER (57) with CTRL_QUEUE (1). Samples F007, F050, F067, F090 target specific stages. If an exception occurs before the target assertion, record ERROR and separately note NOT_RUN for the target scenario in the explanation; do not report a confirmed product defect. A simulated worker thread loss does not prove the root cause of the earlier failure. Do not resume live sending.
4. **DEMO F001** deliberately subtracts instead of adding, as documented in examples/demo/README.md. Record any actual failure as FAIL, not as a routine product regression. **HISTORICAL F002** checks saved pins for the previous inventory. The previous 18/31 differences are subcases of one method. For the new snapshot, record actual new mismatches without overwriting the reference. Build provenance requires a separate decision.
5. **Previous NOT_RUN cases:** NR_RECHECK (29) covers local CLI/documentation; do not count a previous run even if names match. NR_CI 25, NR_INSTALL 23, NR_GIT_FIXTURE 4, NR_IPC 4, NR_SIGN 2, NR_CROSS_PROCESS 1 are another 59 requiring their own profiles. Add CTRL_INSTALL 4 separately. For these 63, `preview=null`: exact names and deferral reasons only; do not run them in the current profile. No external system access, key access or installation is assumed. Without suitable authorized CI, they remain NOT_RUN; this does not mean zero failures.

Run separately using only a verified copy of each file: before launch, match one test to the expected full ID; the record must show exactly one execution of the intended method with no unexpected actions. Select J3 methods by their normal full names, not separate issue/resume phases. Account for module and class setup/teardown; load errors, zero methods, partial execution, skipped and unconfirmed completion are not PASS. Subcases do not increase the method count. Do not claim live acceptance for synthetic scenarios.

## Separate Bridge delta

The old F006 and F066 cover concurrent cancellation, **not** a regression in the new SSE contract. The six new role 2 tests are outside the 265. On two separate copies, compare unchanged tests/test_merge15za_2.py first against the baseline bridge/_service.py, then against the role 2 fix. Apply only the operator-approved delta on separate copies with their own SHAs, leaving the original base unchanged. For the corresponding file set after verification:
```sh
python3 -B -S -m unittest -v tests.test_merge15za_2.StreamOutcome
```
Criteria: three write/cleanup conflicts, a clean disconnect, a provider-only error and normal completion. Do not mix these with the original F/N results or the full suite. SHA-256 values supplied by role 2:
- `bridge/_service.py`: 454e5063347036df4ae06bac2d7f15697b3c2dd6903715d8ce8bfe49afcf9b4c
- `tests/test_merge15za_2.py`: cff4a98d9368d1c7416f6ec39941bd2ead64f2c29050ac6bb20a6552ad22f4a3

## Result record

Save UTC time, commands, Python version, test profile, exit code, run count, first failure and complete logs without private data separately. When importing external JSON, `sha256` is the fingerprint of the exact verified copy; `cases` is a dictionary with keys F001…F144, N001…N088, C001…C033. Value: `{"method":"exact ID from TSV","status":"NOT_RUN","log_sha256":null}`. Allowed statuses: PASS, FAIL, ERROR, SKIP, NOT_RUN; each executed method requires a log SHA-256 (64 lowercase hex digits). Unreported methods remain NOT_RUN. The operator verifies the source and bytes of each log. Structural validation does not prove authenticity.

```sh
python3 -I -B -S "$KIT/select_cases.py" --checkout base --sha256 "$PIN" --evidence "$VERIFIED_CASES"
```

Exit codes: 2 for incomplete coverage, skips or input mismatches; 1 for a completed set with FAIL/ERROR; 0 for a valid static check without external JSON or a fully passing sample based on supplied JSON. The tests_executed field describes only the selector itself (=0). Even 265 PASS results do not imply release authorization, a live run or full acceptance.
