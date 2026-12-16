# Eco16: a byte match is not acceptance

Scope: additive QA work against the 368-row eco16 input. This ledger is
read-only. It neither replaces earlier checks nor grants permission to run
the installer, sign, publish, send anything, or deploy.

## Keep the evidence separate

| Question | Required evidence | What remains blocked or unproved |
| --- | --- | --- |
| Is this the original Review46 export? | All 31 original pins in `tests/review46_6_snapshot.py`; keep the original snapshot test and independent provenance. | The supplied input index matches 13, not 31. Preserve the 18 differences and any failing exit status. New manifests never clear this verdict. |
| Can the three original launcher bodies run? | The original `install46.sh` PIN in `tests/review46_2_cycle.py` and every unchanged setup condition, then the original tests. | The input index does not match that PIN. A failed setup is not three completed install tests. Neither a new launcher check nor a hash match is an execution receipt. |
| Did the J4 controls survive? | Original 113 hashes, including 110 under tests/, and both original anchors. | Distinct from the path projection: 361 paths versus 256 on this input, after the exact exclusions in `tests/run_j4_5_all.py`. Do not prune an export, bypass the inventory or count the plan as a run. |
| Does the current tree match a separate, complete review? | Independently trusted full SHA256SUMS and expected SHA-256 outside the frozen export, including all additions. Unchanged validator checks plus retention of all 368 input paths and bytes for this additive series. | A match is only a comparison against supplied evidence. Verify reviewer identity, provenance, all expected deliveries and file modes independently. A missing review is not an implicit input-only success. |
| Are the current package and lifecycle accepted? | Separate current package, source-boundary, complete old and new test, preflight, clean install, switch/return and signed Core update/rollback evidence bound to the same candidate. Record missing dependencies, skipped cases and interrupted runs separately. | Independent **current** conflict: root `rc-lifecycle.py` is in the source glob but not in the recipe's root Python members plus `release_pack.py`. See `tests/test_finish15nextzf_relocation.py`, `PackageBoundary`, and `release_pack.py`, `FILES`. Do not remove the file, broaden the allowlist or edit the test to hide it. |

The old `tests/audit_finish15y.py` includes the old pins in its combined
byte verdict. The unchanged `tools/validate_deploy15ze.py` reports current
bytes and Review46 separately; its exit 0 does **not** override an older
nonzero result. Its 357 mandatory paths and 185 protected entries are a
floor, not the current delivery list. In particular four more existing tests
in the 368-row index must not disappear or be re-pinned. Neither older
lifecycle manifest PIN (qa-kit or rc-lifecycle.py) authenticates this input.

## Operator interpretation

Use a trusted, frozen external tools directory without caches or name aliases,
not the target's copy. Place the new ledger beside the unchanged
`validate_deploy15ze.py`. Use a separate frozen clean export (regular files,
no links, VCS state or caches), an external copy of the exact **original**
eco16 `INPUT.sha256`, Linux, Python 3.11+ in isolated mode without optimization.
Only the standard library and the trusted verifier are loaded; the ledger
does not run any product code or tests. Example read-only invocations:

```sh
python3 -I -B -S "$KIT/tools/eco16_acceptance.py" --checkout "$BASE" --input-index "$INPUT" --input-only
python3 -I -B -S "$KIT/tools/eco16_acceptance.py" --checkout "$CANDIDATE" --input-index "$INPUT" --manifest "$REVIEWED_SUMS" --sha256 "$REVIEWED_DIGEST"
```

These are separate scopes, not fallback commands. Never calculate
`REVIEWED_DIGEST` from the target or accept a digest supplied solely with
untrusted bytes. The original index identifies the retention floor only.
It cannot serve as new-candidate approval. A changed baseline needs a
separate reviewed series, not an edit to these controls.

* `validator_bytes_only` preserves the old comparison, including the historical
  mismatches. Under `comparison_scope=input`, its label `candidate` refers only
  to matching the supplied input. `current.candidate_bytes` stays `NOT_RUN`.
* In candidate mode, `current.candidate_bytes=MATCH` requires both the full
  comparison and unchanged baseline. The path projection is not inferred
  from an unverified list after drift. Missing counts remain unknown.
* `current.root_glob_conflict` records the static consequence of retaining
  this exact input. It is not a recorded test failure or a package audit.
* Exit **1** means comparison completed with HOLD; **2** means invalid,
  unsafe or incomplete evidence, including invalid CLI syntax. Preserve
  diagnostics. No successful release exit is defined. The ledger executes
  zero tests; its `NOT_RUN` fields concern only this invocation. Keep
  independently collected results and original return codes intact.

The new data-only unittest module is `tests/test_eco16_acceptance.py`.
Use a separately trusted assembled kit containing both tools and the original
four evidence files in `docs/autopilot/sha-history/`. Synthetic comparisons
exercise the policy, not the candidate. A release decision still requires
independent operator review, no open prohibitions and separately authorized
evidence for any real operation.
