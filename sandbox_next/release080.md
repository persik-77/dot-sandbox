# 0.8.0 candidate: separate and disabled

**Local tools only.** See [owner commands](README.md) for registry, read-only references and local diff checks. The operator services below are not activated. The 0.7.5 guide uses none of the modules below. Its synthetic grant, diff, fingerprints and sample output must not initialize a real session or become owner evidence.

## What the supplied code represents

| Area | Candidate capability | Boundary |
| --- | --- | --- |
| Owner review | `approval.py` models an owner Approval Center; `miniapp.py` presents it through an optional authenticated backend. | The UI is not an identity provider. A displayed digest or an agent's decision is not authorization. |
| Scheduling and recovery | `priority.py` schedules a local lane, `sessions.py` describes opt-in host scheduling, and `recovery.py` journals stages. | Selecting a job does not send it. A stored stage is not proof that it completed or permission to replay it. |
| Local integrations | `native.py` scopes a 0.7.4 workspace adapter, `control.py` projects information one way, and `metrics.py` represents opt-in local telemetry. | No transport, collector or account connection is installed by this guide. Keep these out of the public task runner. |
| Change planning | `migration.py` previews transport migration on a sanitized copy. `deploy.py` and `rollback.py` model changes to disposable in-memory data. `operator.py` is a private owner-side candidate, not the standard-library module. | A plan is not activation, a fixture rollback is not service recovery, and a source file is not evidence that its adapter is installed. |

These are descriptions of supplied source, not measurements or claims of working host integration.

## What remains unverified

* A trusted, separately authenticated owner must choose the exact task, actor, project, revision, operations and paths. Demonstrate that expiry, stop, revocation after restart and missing or stale evidence deny new work. A separate secondary project grant must be read-only.
* Before any claim of integration, independently establish sandbox confinement on a sanitized disposable copy, identity and transport binding, authoritative durable evidence, and no duplicate effect after interruption. Unknown completion must not trigger a retry. Keep secrets and real project paths out of logs.
* Assess optional adapters independently with synthetic inputs in an isolated offline host run. Verify the proposed bytes against the exact source and tests; a guide transcript, UI event or matching digest does not meet that requirement. No host checks, transport trials or release acceptance were performed by this role.

Keep the versions in separate import roots. Exclude all 0.8.0 modules from the 0.7.5 tutorial path; in particular never publish candidate `operator.py` as a replacement for Python's `operator`. No guide step requires enabling a feature, creating a profile, publishing a package or exercising a service. Nothing here authorizes those actions.
