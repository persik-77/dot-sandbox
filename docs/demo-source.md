# Record a local task in 30 seconds

For a first run, think of this as a notebook, not a coding agent. You write down one change and how to check it. You can reopen that note later. No account or Docker is needed for this part. Use the complete v0.6.0 checkout on Linux as a regular user with Python 3.11+ and SQLite.

```sh
set -eu
umask 077
export DOT_SANDBOX_AUTOPILOT_ROOT=$(mktemp -d "$HOME/demo.XXXXXXXX")
test -d "$DOT_SANDBOX_AUTOPILOT_ROOT"
sh ./dot-sandbox autopilot status --json
printf '%s\n' 'Fix the addition error in sums.py. Keep the public API unchanged. Run the existing addition tests.' | sh ./dot-sandbox autopilot start my-bot --profile Standard --mode Standard --json
sh ./dot-sandbox autopilot status --json
```

Copy the returned task ID and run `sh ./dot-sandbox autopilot history ID --json` in the same shell, replacing ID. Keep the private state directory out of Git. For an actual code change, use the separate [Core demo](../README.md#try-a-local-demo).

GIF storyboard: show the empty list (0–5 s), paste the example goal (5–15 s), highlight the new local record (15–22 s), then show history (22–30 s). Caption: “Saved locally. Nothing sent.” Record only the disposable example, crop the prompt and mask paths and IDs. Do not show credentials, real goals or browser tabs.