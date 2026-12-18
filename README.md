# Dot Sandbox

**Give ChatGPT Dot a copy of your code. Keep the original in your hands.**

Choose the files for a task, let Dot work in an offline Docker container, then review the Git diff and test results. Nothing is applied to your project automatically. Start with the included bug and a failing test — no ChatGPT account needed for the local demo.

[Quick start](#quick-start) · [Connect Dot](#connect-chatgpt-dot) · [Use your own project](#use-your-own-project) · [Six-subagent tutorial](#run-six-subagents-in-parallel) · [FAQ](#faq)

## How it works

**Select files → work on a disposable copy → verify the result → decide what to keep.**

| In v0.6.0 | What you can do |
| --- | --- |
| Core | Build locally on Linux, run the demo and connect Dot through a private tunnel. The container runs offline; the connection to ChatGPT does not. |
| Local Autopilot | [Record a goal](docs/demo-source.md), inspect its history, pause or cancel it. A queue entry is not a message to Dot. |
| Dot Provider & Autopilot v2 · experimental | [Test the reference implementation offline](experimental/workspace/README.md). It includes file-based replies, six read-only tools for a supplied snapshot and a queue with bounded corrections. Live use requires a separately configured host. |

## Autopilot (offline candidate)

[Local queue](docs/autopilot/README.md) · [Launcher installation and removal](docs/autopilot/install.md) · [Public Bridge](docs/public-bridge/README.md) · [Hermes Tools](docs/hermes-tools/README.md)

The standard launcher does not start a worker, change Hermes settings or deploy patches. The experimental adapters are separate source examples, not a hosted API. **This release contains source, not a signed updater or prebuilt Docker images.** [Installation and checksums](docs/install-060.md).

## Does it consume usage limits?

In an earlier trial we requested GPT-6.3 Astra with Persistent reasoning and recorded 24 start files across four sessions. That shows activity, not simultaneous execution or the actual model. The walkthrough below requests a different profile (GPT-6.2 Astra, Ultra). Availability varies. Neither a request nor a reply verifies billing or proves unlimited usage.

The following measurements come from two separate experiments, not the six-subagent run.

In [a ChatGPT Plus test](docs/dot-mcp-usage.md), Dot fixed a Python bug through MCP without launching Codex. The usage page showed **100% of the five-hour allowance and 73% of the weekly allowance remaining** both before and after the fix.

In a separate **Dot Lab** trial, our private Autopilot prototype ran 28 research batches through Dot directly over **1 hour 57 minutes**, including gaps between batches. We measured that interval from the first start to the last batch closing. The percentages above apply only to the bug fix, not to the full trial. They don’t establish unlimited usage.

<a name="quick-start--v040"></a>
<a name="local-setup"></a>
<a name="check-out-the-source-and-build-the-matching-image"></a>

## Quick start

Try a small Python bug without a ChatGPT account, API key or your own code. The build downloads dependencies. The example runs offline.

Open a terminal on your Linux PC or VPS (amd64 or arm64). You'll need Python 3.11+, Git, Docker and sudo. Start in a folder that doesn't already contain a `dot-sandbox` directory.

```sh
git clone --branch v0.6.0 https://github.com/persik-77/dot-sandbox.git
cd dot-sandbox
sh ./dot-sandbox --version
sh ./dot-sandbox setup --build --smoke
```

**Run the remaining commands inside `dot-sandbox`** unless a step says otherwise.

<details>
<summary>Why does Git say “detached HEAD”?</summary>

You downloaded a specific release (v0.6.0) rather than a development branch. This is normal. Continue with `cd dot-sandbox`.

</details>

The version command should print `Dot Sandbox 0.6.0`. [No output or “No such file or directory”?](docs/troubleshooting.md#check-your-folder)

Look for `read -> failing test -> patch -> passing test -> Git diff`. The demo fixes a subtraction where the example should add two numbers. **This tests your machine, not the connection to ChatGPT.**

Already built the image? Run `sh ./dot-sandbox setup --check` to check your setup without rebuilding. It expects an image to exist. [Docker access](https://docs.docker.com/engine/install/linux-postinstall/#manage-docker-as-a-non-root-user) gives administrator-level privileges. For a machine without internet, see [the source installation notes](docs/install-060.md).

## Connect ChatGPT Dot

You need access to Dot and a ChatGPT workspace that allows custom MCP servers and tunnels. If you already have a working connection, [try the demo](#test-your-dot-connection) or [use your own project](#use-your-own-project).

### Prepare the OpenAI tunnel

1. **Get a tunnel ID.** In [OpenAI Platform → Tunnels](https://platform.openai.com/settings/organization/tunnels), create a tunnel or select one linked to your ChatGPT workspace. Copy its ID. [Trouble accessing tunnels?](docs/troubleshooting.md#tunnels-access-required)
2. **Create a runtime key.** In [API keys](https://platform.openai.com/settings/organization/api-keys), create a restricted key with **Tunnels Read + Use**. Do not use an admin key.

Enter both values in the terminal the first time you run `sh ./dot-sandbox connect`, not in ChatGPT.

### Install OpenAI’s tunnel client

1. **Download.** Open [Releases → Assets](https://github.com/openai/tunnel-client/releases/latest) and choose the full Linux archive for your native amd64 or arm64 machine. Do not select the runtime-only ZIP.
2. **Extract.** Unzip it on the Linux machine that will run the sandbox, then open a terminal in the extracted folder.
3. **Install.** Run:

   ```sh
   sudo install -m 755 ./tunnel-client /usr/local/bin/tunnel-client
   ```

4. **Check.** Run `tunnel-client --version` to confirm it's on your `PATH`.

### Test your Dot connection

1. **On your PC or VPS**, open a terminal in the `dot-sandbox` folder and run:

   ```sh
   sh ./dot-sandbox connect
   ```

   On the first run, enter your tunnel ID and runtime key **in the terminal**, not in ChatGPT. Wait for `Tunnel ready and OpenAI polling succeeded`, then leave the terminal open.

2. **In [ChatGPT Plugins](https://chatgpt.com/plugins)**, choose **Add → Add custom MCP server → Tunnel** and select your tunnel. If the plugin is already connected, skip this step.

3. **In your Dot chat**, type `@`, select your plugin and ask it to read the random file path printed in the terminal. Look for `Confirmed MCP read through the tunnel`. Then send:

   > Read `sums.py` and run `python -B -m unittest -q`. Fix the bug in `sums.py`, then run the test again. Do not edit the test.

4. **Check the result.** On a fresh demo, the first test run should fail. Dot should change `return a - b` to `return a + b`, and the second run should report `OK`. Press **Ctrl+C** in the terminal when you’re done.

For reconnecting, replacing a key, or troubleshooting, see the [remote guide](remote/README.md). The sandbox does not grant account access.

## Use your own project

### Prepare a task from your own repo

This example assumes your project contains `sums.py` and `test_sums.py`. Replace `/path/to/source` with the full path to your Git project. Change the filenames, task and test command to match it. Use a new task folder each time.

```sh
sudo sh ./dot-sandbox prepare /path/to/source ./my-task \
  --include sums.py --include test_sums.py \
  --operator-gid "$(id -g)" \
  --task 'Fix the addition regression' --check 'python -B -m unittest -q'
```

- **Files.** Each `--include` selects one regular file from the commit chosen by `--revision` (`HEAD` by default). Uncommitted changes are not copied.
- **Task copy.** `prepare` creates a fresh Git baseline, `TASK.md`, and `output/`. Dot cannot change the saved source commit or verification command.
- **Before sharing.** Common credential paths, Git metadata, symlinks, and submodules are rejected. Read the selected files anyway: a credential in an ordinary source file will still be copied.

The group in `--operator-gid` must be trusted. Omit the flag if you will only access the task as root.

### Connect Dot and run the task

1. **Start the tunnel.** As your normal Docker user, run:

   ```sh
   sh ./dot-sandbox connect --task ./my-task
   ```

   Pass the prepared task directory, not your original repo or the `workspace/` subdirectory. Wait for `Tunnel ready and OpenAI polling succeeded`, then leave the terminal open.

2. **In Dot**, select the same plugin with `@`. Confirm the file read as in the [demo](#test-your-dot-connection). Choose a prompt below.

### Prompts to copy

**Find the cause first**

> Use only Dot Sandbox. Read TASK.md, run the project tests and explain the first failure. Show me the relevant code and wait before editing anything.

**Fix the bug**

> Use only Dot Sandbox. Read TASK.md and reproduce the bug. Make the smallest fix in the task copy. Leave the tests unchanged. Run them again and show me the changes and any failures.

### Check what changed

Press **Ctrl+C** in the terminal to stop the tunnel. Make sure nothing else is writing to the task, then run:

```sh
sudo sh ./dot-sandbox export ./my-task
```

The command prints the results directory. It contains:

- `changes.patch` — what Dot changed.
- `tests.log` — output from the verification command.
- `result.json` — the result, source commit, patch SHA-256, check command, and image ID.

Read `changes.patch` and `tests.log` before applying anything. If the fix looks wrong, leave your project as it is. Passing tests only cover what those tests check.

## Run six subagents in parallel

**Try it on one bug first.** Each subagent looks at the same code from a different angle. You get six reports instead of six competing edits. This is a manual ChatGPT Dot workflow, not a feature that the local Autopilot queue starts for you.

1. Follow [Quick start](#quick-start) and [Connect ChatGPT Dot](#connect-chatgpt-dot). The offline demo alone does not connect Dot.
2. [Prepare a task](#prepare-a-task-from-your-own-repo) with the relevant source and tests. In `TASK.md`, include the failing input, expected result and actual result. Allow the six `START-N.txt` and six `REPORT-N.md` files in the task copy only.
3. [Start the tunnel](#connect-dot-and-run-the-task), select your plugin with `@` in Dot and confirm it can read `TASK.md`. Leave the tunnel running. Paste this **in Dot**, not your terminal:

```text
Use only the connected Dot Sandbox. Read TASK.md first.
Start six built-in subagents in parallel. Request model=gpt-6.2-astra
and reasoning_effort=ultra for each. If unavailable, stop and say so. Do not launch Codex or Work.
If six subagents are unavailable, tell me how many started. Do not
simulate extra agents. Report unverified model settings as unknown.

Each agent N writes START-N.txt first, then reads the task copy.
Do not edit project files. Each agent writes only its own REPORT-N.md:
1. Trace the failing input to the relevant function.
2. Describe the expected behavior and cite the source.
3. Find the smallest input that would reproduce the issue.
4. Identify edge cases the existing tests miss.
5. Propose the smallest fix and explain the trade-off.
6. Look for a case where the proposed behavior would break a caller.

Cite files and lines. Label predictions as untested. Once all agents
finish, list the files actually present, summarize disagreements and
suggest one regression test. Do not apply a fix.
```

### Verify the run

- **Starts:** Ask Dot to list `START-1.txt` through `START-6.txt` while work is in progress. Six files alone don’t prove simultaneous execution. For evidence of overlap, compare the workers’ start and finish times if available.
- **Results:** Wait for the six reports. Open them and compare their claims against the cited code. A missing report is an incomplete task, not a successful check.
- **Usage:** Record the five-hour and weekly percentages before and after the run. Note any limit message and whether a reset occurred. Unchanged percentages alone don’t prove zero consumption.
- **Finish:** [Stop the tunnel and export](#check-what-changed). Check the verification log and make sure only the expected report files were added. Don’t apply the reports as a code patch.

## FAQ

**Do I need ChatGPT Plus?** No account is needed for the local demo. For the live connection, check [Dot access](https://help.openai.com/en/articles/20001530-getting-started-with-your-dot) and [tunnel permissions](https://platform.openai.com/settings/organization/tunnels) in your workspace. A plan name alone doesn't confirm both.

**Do I need a paid API key?** The demo makes no model API calls. The ChatGPT connection needs a restricted OpenAI key to use the tunnel. Check your account's billing terms. Never paste the key into chat.

**Do I need Codex?** No. Dot can use the sandbox tools directly.


**Can I use a home PC instead of a VPS?** Yes, on native Linux (amd64 or arm64). The OpenAI tunnel doesn't require opening an inbound port.

**Can Dot damage my project?** The sandbox gives Dot a copy, not your original folder. Other tools you give an agent may still have access. Remote clients can transmit selected files, so leave secrets out. For inspection without edits or commands, use [read-only review](docs/review.md).

**Do I have to write a plugin?** No. [Coding Tools MCP](https://github.com/xyTom/coding-tools-mcp) runs in Docker. You add the existing tunnel in ChatGPT.

**Can I use Hermes, Claude Code or Cursor?** Yes, the [client setup guide](docs/integrations.md) covers configuration for each. Check your client's version and permissions. The Dot demo doesn't test those clients.

## Advanced features

- [Advanced guide](docs/advanced.md): separate tests, save progress, recover a session and build offline environments.
- [First project](docs/quickstart.md) · [Command reference](docs/reference.md) · [Troubleshooting](docs/troubleshooting.md)
- [Architecture](docs/architecture.md) · [Compatibility and updates](docs/compatibility.md)

## Example projects

Try the same task three ways: double a number.

- [Python bot](examples/python-bot/): type `/double 21` in the terminal and check that the bot replies `42`. No account needed.
- [React form](examples/react/): enter a number and calculate the result in the browser.
- [React form with a Python API](examples/fullstack/): follow the request from the form to the server and back.

[Roadmap](ROADMAP.md) · [Contributing](CONTRIBUTING.md)

[![smoke](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml)