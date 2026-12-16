# Dot Sandbox v0.5.0 — source distribution

This release adds the local Autopilot task journal and checkout launcher. Start a task, close the terminal, then inspect its status and history. Starting a task does not contact an agent or apply code. Personal Bridge, public Bridge and Hermes Tools are optional and off by default.

Use the full source archive, not the Core updater. Core retains its 0.4.0 version string and archive format; this checkout also changes launcher probing, setup and update validation. Do not substitute these unsigned builds for published 0.4.0 artifacts. Keep the prior checkout and private state backup; use separate prefixes and state roots for trials. Switching launchers does not migrate or restore a database.

See [the local walkthrough](docs/demo-source.md) and [launcher instructions](docs/autopilot/install.md).

## Dot Sandbox v0.4.0

Run an MCP task against selected committed files, then inspect the patch and verification evidence before applying it. The original checkout is not the agent's workspace.

## What's new

- `init` and `preview` help select committed inputs. The dashboard shows task and session information.
- `env` adds Python, Telegram, JavaScript, TypeScript, frontend, browser, fullstack, Go, Rust and database recipes alongside base, python-tests and pdf-ocr.
- `verify`, comparison and handoff tools distinguish observed test results from missing evidence. Only a matching, conclusive suite receipt can skip execution on `export --resume`.
- Scoped checkpoints, storage inventory and targeted recovery support longer tasks. Check the cleanup plan with `clean --dry-run` first.
- A user launcher supports signed updates and switching back to the previous installation.

## Start or upgrade

From the trusted v0.4.0 source directory on native Linux amd64 or arm64, run `sh ./dot-sandbox setup --build --smoke` with Git, Python 3.11+, Docker and sudo. The build downloads dependencies; the local demo does not need ChatGPT. [Matching offline archives](docs/compatibility.md#optional-offline-archives) are optional, not part of the updater ZIP.

Keep the old checkout, image and private state. Stop active sessions. For checkout-based installations use a separate trusted source directory and rebuild or restore the matching image. Switch back to the old checkout and image to undo that change. Re-export older results with the current verifier.

For managed installations, obtain the trusted public key independently. If signed assets are available, follow [verification, activation and rollback](docs/compatibility.md#managed-installation). An unsigned CI artifact is not a signed update. The selector switches code only; it does not revert settings, task data or Docker images.

## Limits

Review selected files for secrets and inspect patches even after passing tests. Docker access is privileged. Remote clients require separate authorization and may transmit selected content. Runtime networking is disabled; cached examples do not supply arbitrary project dependencies. Native binaries built in non-executable scratch space may not run. Image builds are not byte-reproducible, and timing comparisons include container overhead.
