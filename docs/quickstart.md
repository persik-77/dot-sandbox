# First local project

Use a trusted v0.4.0 Linux checkout. Run `sh ./dot-sandbox setup --build --smoke` for the networked build and local demo, or [restore a verified core archive](compatibility.md#optional-offline-archives). `sh ./dot-sandbox setup --check` expects the image to be present. The examples below use **dot** for the checkout's `sh /absolute/path/to/dot`. Check for a Graphviz name collision first.

1. Copy examples/python-bot into a separate disposable Git repository and commit the files. Never use live credentials. Run `dot init practice --repo /absolute/path/to/repo --task "Add a triple command"`. Check every path before typing y.
2. Run `dot preview practice`. Only committed bytes enter the proposal. Edit exclusions with `dot init another-name --interactive --repo /absolute/path/to/repo`. Commit drift requires a new approval.
3. Run `dot env auto practice` to see the tag. On a build machine with registry access, add `--build`. Use `dot doctor practice` to check the original tests before spending a client session.
4. Use `dot start practice --local` for a disposable copy. Use the printed TASK path for operator commands. For the tunnel, run `dot start practice` instead. Confirm the random file read in the selected plugin.
5. Stop editing. Use the trusted operator account for protected state. Run `dot verify TASK`, then `dot export TASK`. Inspect the result patch locally. No automatic merge occurs.

For read-only inspection choose review and eligible source files only. Review refuses execution. See [troubleshooting](troubleshooting.md).
