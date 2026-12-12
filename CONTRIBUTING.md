# Contributing

Use a disposable fixture with no credentials. Keep network activity outside the runtime. Never pass arbitrary project commands to the host. Include a regression test for each new boundary and an interruption case for persistent state.

Run `python3 -IB -m unittest discover -s tests -p 'test_040*.py'`, `python3 -IB tests/project_integration.py` and `python3 -IB review.py --self-test`. Report skips separately. Run container-only CI on a dedicated Linux builder. Do not weaken existing tests, lock files, permission checks or receipt binding. Describe compatibility and rollback impact.
