# Dot Provider and Autopilot v2 — experimental source

These modules are separate from the [standard local queue](../../docs/demo-source.md). Installing Core does not enable them. They are intended for developers who can supply their own trusted desktop bindings. There is no supported unattended browser installer in this release.

## Run the offline checks

From the repository root, as a regular Linux user with Python 3.11+ and SQLite:

```sh
python3 -IB experimental/workspace/test_return.py
python3 -IB experimental/workspace/test_fleet.py
python3 -IB experimental/workspace/test_repair.py
```

Expect `OK` for each suite. These exercises use temporary files or memory, not browser sessions. If you have pytest, run `cd experimental/workspace && python3 -m pytest -q test_policy.py` for the file access checks. Run these modules separately from the top-level Bridge package: the reference adapter has its own `bridge.py`.

## What the sources do

- **Provider:** `return_channel.py` writes one input to an isolated workspace. A connected Dot can write a reply through MCP. The adapter verifies its request ID and challenge, then records the result in a private SQLite ledger. A file reply is not a verified ChatGPT transcript. A missing or ambiguous reply must not be sent again. `service.py` illustrates bearer-authenticated loopback Chat Completions, not the complete OpenAI API. Streaming wraps the finished response, not individual tokens. The adapter drops system messages; do not rely on them for policy enforcement. The optional Events code is not proof of a live subscription.
- **Hermes:** `hermes_snapshot.py` is a host-specific example, not a plugin installed in your default profile. It uses a separate Hermes configuration and an owner-supplied JSON snapshot, up to 32 files of 4096 bytes each. The six read-only tools list names, read text, calculate SHA-256, find literal text, count bytes and lines, and list top-level JSON keys. They do not read arbitrary paths or run shell commands. File contents and replies can be visible to the connected workspace, chat and local logs. Use non-sensitive fixtures.
- **Autopilot v2:** `ap_service` makes decisions. `fleet.py` selects a reachable, least-assigned slot, records a claim before dispatch and looks up receipts after interruption. A missing receipt holds the slot. `repair.py` checks an explicitly supplied exact text answer after trimming whitespace. On mismatch it queues a separate revision using the owner's correction brief, at most twice. It preserves rejected attempts. It does not evaluate arbitrary code, apply patches or deploy. A returned answer without an acceptance rule is not automatically accepted.

## Live boundaries

The reference host uses dedicated Linux X11 desktops, an English browser interface, OCR, a preselected ChatGPT account and a previously connected MCP workspace. Window title and pixel checks cannot establish account identity. UI changes, stale sessions or another focused window may break delivery. Never attach a personal desktop, public listener or unrestricted toolset. The requested `astra-6.2-ultra` profile is not proof of model execution, quota consumption or availability.

The host-specific launch scripts have side effects at startup. Do not import them as libraries or run them from an untrusted checkout. The operator must supply isolated users, private keys, X authorization, trusted mount points, a protected ledger outside the workspace and a single queue writer. Review the paths and slot map before adapting the examples. No credentials, account profiles, live queues, system units or private provisioning scripts ship here.

During development four browser sessions were exercised on one host. A second host ran the queue and validator against those existing sessions. This was not a fresh installation of four authenticated browsers on another machine. The offline checks above do not test external delivery.
