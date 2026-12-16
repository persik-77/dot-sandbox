# integrate46r3 launch plan

**Initial state: HOLD.** `plan.integrate46r3.json` is a template, not
an approval. Launch requires a separate trusted
copy with verified directories, tasks and deadlines. The template contains no
real paths, authors, routes, receiver or permission to issue tasks.

## What to watch

| Key in `roots` | Value in the completed plan | Only area to watch |
| --- | --- | --- |
| `"1"` | `null` only, permanently disabled for this series | None. Do not look for or open Lab. |
| `"3"` | Absolute path to the Dot 3 directory **above** AP100 | `AP100/integrate46r3/<slot>/out` |
| `"4"` | Absolute path to the Dot 4 directory **above** AP100 | `AP100/integrate46r3/<slot>/out` |
| `"9"` | Absolute path to the Dot 9 directory **above** AP100 | `AP100/integrate46r3/<slot>/out` |

`run_id` is exactly `"integrate46r3"`. The registry has four keys, but the controller
receives only three paths. Do not search for previous series, neighboring
tasks or the "latest" directory. Worker number `slot: 1` on Dot 3,
4 or 9 is valid: it is **not** root 1.

The operator must verify where paths physically point before accessing them.
Do not alias Lab using another name, a link or a mount. The roots, journal directory
`journal` and queue directory `coordinator` are five independent
physical directories, none nested inside another. Use canonical
absolute paths without links, `.` or `..`. Keep code and control files outside
these directories and out of workers' write access. Private
control directories must have mode `0700`, files `0600`.

## What to fill in

Plan format: UTF-8 JSON up to 256 KiB with no duplicate keys, extra fields,
commands or addresses. Include only explicitly approved pairs in `tasks`, at least
one per active root, 3–18 in total. Do not automatically replicate
all six numbers across all three roots. Each `(root, slot)` pair is unique.
All eight fields in each entry are required:

| Field | Source and constraints |
| --- | --- |
| `root` | String `"3"`, `"4"` or `"9"`. |
| `slot` | Integer 1–6, not a string or boolean. |
| `author` | Identifier from the trusted registry, not the submission. |
| `expected` | Nonempty, exact list of names relative to `out/files/`, each starting with `watcher/`. |
| `cards` | `[]` for the packages listed below. Otherwise, a separately approved list relative to `out/cards/` is required. |
| `deadline` | Absolute Unix time in seconds, UTC. |
| `timeout` | Seconds since START was first observed. Both numeric limits must be finite and positive. |
| `next_id` | `null` to verify without issuing another task, or a unique approved ID, not a command. |

### Package reference for this series, not a list of approvals

Verify names with the operator. The table does not specify `root`, `author`, a deadline
or `next_id`.

| slot | Names to include in `expected` for the corresponding package |
| --- | --- |
| 1 | `watcher/controller.py` |
| 2 | `watcher/runner.py` |
| 3 | `watcher/plan.integrate46r3.json`, `watcher/plan.integrate46r3.schema.json`, `watcher/PLAN.integrate46r3.md` |
| 4 | `watcher/coordinator/__init__.py`, `watcher/tests/test_coordinator_queue.py` |
| 5 | `watcher/test_r3_failures.py` |
| 6 | `watcher/test_r3_acceptance.py`, `watcher/INSTALL.md` |

Do not add markers or the report to `expected`: the first item in `out/` is
`START.txt` with the number, then the files and a nonempty `REPORT.md`, and finally
`DONE.txt` or `BLOCKED.txt`. Reject extraneous files, links or
traces of checks. Do not change the tree after the terminal marker.

## Startup procedure

1. Validate the completed copy before initialization. The local schema
   `plan.integrate46r3.schema.json` (Draft 2020-12) describes a **completed**
   plan, so the empty template intentionally fails validation. All references to
   definitions are internal; no network downloads are required. The schema does not replace
   `watcher.runner.load_plan` or controller checks: separately verify paths,
   ownership and permissions, uniqueness of all non-null `next_id` values, absence of
   file/directory conflicts, deadlines and the exact set of assignments.
2. Keep processing paused. Only for a new approved series, perform a one-time
   setup of a private journal and separate queue per [INSTALL.md](INSTALL.md).
   Do not carry over the journal, approvals or requests from a previous series. The coordinator verifies
   the route and approval for each check independently of the plan. The receiver
   can only be supplied by trusted code, not a JSON field.
3. Enable monitoring only after verification: next to the live plan,
   `RUN.state` must contain exactly `RUN` followed by LF. Any other value or a missing
   file means pause. After START, apply both time limits. BLOCKED does not
   authorize the next task. After DONE, verify the contents, the snapshot and
   that it remains unchanged. The `syntax-utf8-v1` profile allows up to 256 files totaling
   up to 2 MiB: Python/JSON syntax, UTF-8 for text formats, without running
   submitted code. PASS does not replace acceptance tests.
4. Only PASS, a repeat check and valid approval allow
   issuance of the approved `next_id`. With `null`, nothing is issued. **Recording a request
   is not the same as sending it.** Without confirmation from the connected receiver when
   delivery is required, the result is HOLD. If confirmation is lost, reconcile the journal,
   intents and queue by ID; do not retry the request, clear the
   journal, reinitialize it or change the plan to bypass the refusal.
