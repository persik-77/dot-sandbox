# Contributing

Use a disposable fixture with no credentials. Keep network activity outside the runtime. Never pass arbitrary project commands to the host. Include a regression test for each new boundary and an interruption case for persistent state.

Run `ruff check .` (version 0.15.0) and `python3 -B -m unittest discover -s tests` with the packages from `provider061/requirements.txt` installed, plus `python3 -IB tests/project_integration.py` and `python3 -IB review.py --self-test`. Report skips separately. Run container-only CI on a dedicated Linux builder. Do not weaken existing tests, lock files, permission checks or receipt binding. Describe compatibility and rollback impact.

Keep only the current release highlights in README.md. Move older highlights to CHANGELOG.md and technical instructions to the relevant guides. Preserve existing links and safety warnings.

Add user-visible changes to the Unreleased section of [CHANGELOG.md](CHANGELOG.md). Report vulnerabilities as described in [SECURITY.md](SECURITY.md), not in a public issue.
