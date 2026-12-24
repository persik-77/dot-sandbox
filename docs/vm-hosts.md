# Run the Linux features on Windows and macOS

Preview. `dot-sandbox vm` keeps Provider on your computer and runs the Linux-only features in a separate Linux VM: WSL2 on Windows, Lima on macOS.

| Feature | Windows | macOS |
| --- | --- | --- |
| Provider | Native preview | Native preview, Apple Silicon |
| Sandbox | VM | VM |
| Autopilot `run` | VM | VM |
| Native MCP workers | VM | VM |
| MP4 decoding | VM | VM |
| PDF, Office and large text files | Native | VM |
| Watcher | Unavailable | Unavailable |

Watcher needs Linux x86-64 with X11 and AT-SPI. The Autopilot `direct` executor needs a Linux desktop and is refused.

## Requirements

- The full source, not the Core updater ZIP, and Python 3.11 or newer.
- About 10 GB of free disk space and a network connection for setup.
- **Windows:** WSL 2.4.4 or newer with virtualization turned on. If `wsl --version` fails, run `wsl --install --no-distribution` as administrator and restart. WSL1 is refused.
- **macOS:** [Lima](https://lima-vm.io/docs/installation/), for example `brew install lima`. `sysctl kern.hv_support` must print 1; a Mac that is itself a VM often prints 0.

## Set up

On Windows, use `.\dot-sandbox.cmd` instead of `./dot-sandbox`.

```sh
./dot-sandbox vm setup
./dot-sandbox vm setup --yes
./dot-sandbox vm status
```

The first command only prints the plan. The second creates the VM, installs packages inside it and builds the `dot-sandbox:local` image. It does not change your other VMs or WSL distributions.

Your folders are not shared with the VM. Only the files you select are copied in, after a check for secrets. Results come back as a patch, which is never applied for you.

On Windows this is not a barrier against root inside the VM. WSL2 always lets root mount your Windows drives, and the VM's default user can become root through Docker. Do not run untrusted programs in the VM yourself. Task code, MCP workers and file parsers run without root, added privileges or access to Docker.

## Sandbox

```sh
./dot-sandbox vm prepare ./my-project ./my-task --include app.py --check-include test_app.py --task "Fix the total" --check "python -B -m unittest discover -s /checks"
./dot-sandbox vm connect ./my-task
./dot-sandbox vm export ./my-task
./dot-sandbox vm remove ./my-task
```

`prepare` reads committed files only. `export` runs the check and copies `changes.patch`, `tests.log` and `result.json` into the task folder. `remove` deletes the VM copy and keeps the exported results.

## Autopilot

Write a plan as in the [project guide](autopilot/project061.md), with `source` as a path on your computer. You can leave out `image`.

```sh
./dot-sandbox vm autopilot start my-job --config plan.json --goal "Change the greeting"
./dot-sandbox vm autopilot run --all
./dot-sandbox vm autopilot status
./dot-sandbox vm autopilot export TASK_ID ./result
```

A saved job has not run yet. For Git projects, `source.json` in the exported folder names your commit. The `commit` in `result.json` belongs to the copy in the VM.

## Native MCP

```sh
./dot-sandbox vm mcp-prepare ./my-project ./my-mcp --file app.py --edit app.py
./dot-sandbox vm mcp-serve ./my-mcp
```

The first command asks you to review the files. The second is a stdio server, so set it as the command in your MCP client. No tunnel or port is opened.

## MP4 and documents

Provider uses the VM automatically once it is ready. Without it, MP4 stays unavailable on macOS, and macOS documents stay limited to small text files.

## Stop or delete the VM

Deleting the VM also deletes every task in it. Export your results first.

| | Stop | Delete |
| --- | --- | --- |
| Windows | `wsl --terminate DotSandbox` | `wsl --unregister DotSandbox` |
| macOS | `limactl stop dot-sandbox` | `limactl delete dot-sandbox` |

On macOS, start it again with `limactl start dot-sandbox`. WSL starts on demand.
