# SHA-256 history: what each check proves

A matching manifest identifies bytes, not a publisher, a successful test run or
permission to install. **The 319-file input is not the reviewed 46 snapshot.**
Never replace an older expectation with a digest measured on the tree being
checked. Use a separate, independently reviewed manifest for each new candidate.

## Evidence by generation

| Scope | Evidence and format | Meaning |
| --- | --- | --- |
| Review 46 | [31 original pins](sha-history/review46.sha256), sorted SHA256SUMS | Literal `PINS` from [the original snapshot test](../../tests/review46_6_snapshot.py). Its installer digest is also [the lifecycle pin](../../tests/review46_2_cycle.py). This is a transcription, not recovery of the original files. |
| J4 input | [256 paths](sha-history/j4-input.paths), one path per LF-terminated line | Reconstructed path projection matching [PATHS](../../tests/run_j4_5_all.py). **Not** 256 verified historical file digests. The same runner's PROTECTED checks the 110 original files below `tests/` as `basename<TAB>digest<LF>`. |
| J4 controls | [113 test digests](sha-history/j4-controls.sha256), sorted SHA256SUMS | The 110 tests plus three example tests. The complete list hashes to the old [ANCHOR](../../tests/test_j4_3_integrity.py). Neither J4 check authenticates product changes. |
| checkout15w with coordinator correction | [319 supplied inputs](sha-history/checkout15w.sha256), sorted SHA256SUMS including hidden files | Measured before overlaying the new work. Includes `watcher/coordinator/__init__.py`. The directory name does not prove a Git revision. |
| Candidate | Independent **external** full SHA256SUMS, including new files | Bind the complete clean assembly after reviewing the individual deliveries. Do not copy the candidate manifest into itself. Retain its independently verified digest outside the assembly. |

SHA256SUMS means lowercase hex of **raw file bytes**, two ASCII spaces, the
relative POSIX path and LF, in ascending byte order by path. The manifest digest
includes its last LF. These lists identify paths and content, not executable bits,
ownership, ACLs or an installer signature.

The 256-path projection omits 63 later input paths: 32 under `watcher/`, four
under `deploy/`, `HOST.md`, `docs/autopilot/j3-operator.md` and 25 additions to
`tests/` outside the J4 originals. This explains the different inventories; it
does **not** justify deleting files, filtering the checkout for a passing run
or changing the old runner. Its full original path check is not a gate for
the expanded tree.

## Findings on the supplied input

Both J4 test anchors match. Only **13 of the 31** review pins match. None of the
other 18 old digests occurs anywhere among the 319 supplied files. In particular:

- Historical `install46.sh`: `4d9eb35ad1f1910557d8a7f029cc9cb4950a8ff82daf5abffd729cf3c23020a7`.
- Supplied `install46.sh`: `1edad26fe48bf79a95db88167da26a28de306f59a78270507a5ae89d943e6418`.

The old launcher precondition fails even if the current installer works.
Do not count that as three executed lifecycle tests. For historical replay,
obtain the independently authenticated original export and run its unchanged
tests there. For new software, request a separate review of the final assembly
and new acceptance evidence. A new review does not turn an old mismatch into
a pass. Do not infer the contents or provenance of missing files from hashes.

## Offline verification

Use Python 3.11+ on Linux. Use a separately trusted copy of
[the audit script](../../tests/audit_finish15y.py) and the evidence directory,
not a script supplied by an untrusted candidate. Work on a frozen, isolated,
regular-file export without Git metadata, caches, links, state or secrets.
The audit reads bytes, never imports the target application and does not
exercise the installer. It cannot provide an atomic snapshot of a live tree.

```sh
python3 -I -B -S "$TRUSTED/tests/audit_finish15y.py" --checkout "$INPUT" --input
python3 -I -B -S "$TRUSTED/tests/audit_finish15y.py" --checkout "$CANDIDATE" \
  --manifest "$REVIEWED_SUMS" --sha256 "$REVIEWED_DIGEST"
python3 -I -B -S "$TRUSTED/tests/test_finish15y_integrity.py" --source "$CANDIDATE"
```

Run the checks separately and preserve each exit status. Obtain the expected
digest independently; do not generate it from an unverified manifest during
verification. The candidate mode compares all listed files, rejects unlisted
entries, enforces retention of the original 319 paths and protects all 147
input test files and the four evidence files. It reports changes separately
from the older 31-pin comparison. It does not decide which new files should
have been delivered: reconcile the approved delivery lists first.

- Audit exit **0**: byte comparisons match; release tests still `NOT_RUN`.
- Exit **1**: completed comparison with drift. **Expected on the supplied input**:
  no input-manifest mismatch, 113 J4 controls matched, 18 historical mismatches.
  Preserve the nonzero result.
- Exit **2**: invalid arguments, unsafe/incomplete evidence or unreadable input;
  no successful check. Do not retry by weakening validation.

The new regressions test the comparison itself. They do not replace the original
snapshot, launcher, packing, installation or deployment tests.
