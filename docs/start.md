# Getting started

Choose one path. Start with the [requirements](../README.md#requirements) for your operating system.

- **Coding assistant:** [Connect Dot to your editor](provider.md). No separate model API key or Docker required for standalone Provider.
- **Isolated code changes:** [Use selected project files](../README.md#use-your-own-project) or [a plain folder](walkthroughs072.md#use-a-plain-folder-without-github-or-a-source-repository).
- **No account yet:** [Try an offline bug fix](../README.md#try-a-local-demo).

## Linux menu

After [downloading the full source](../README.md#quick-install), run `sh ./bootstrap071.sh` in the project directory. The digits are part of the filename, not the version you are installing. Option 5 checks requirements. Options 1–4 install signed release files. Verify the publisher fingerprint independently. Do not pipe downloaded scripts into a root shell.

## Queue a project

[Configure a project and run an offline regression](autopilot/project061.md). Saving a task is local. It does not start a model, merge a patch or deploy a change.
