# Troubleshooting

## Check your folder

If `sh ./dot-sandbox --version` prints nothing or says `No such file or directory` or `cannot open ./dot-sandbox`, check where you are:

```sh
pwd
ls -ld ./dot-sandbox
```

`./` means “in the current folder.” If the listing starts with `d`, `dot-sandbox` is a directory, not the launcher. If it's the repository you just cloned, run `cd dot-sandbox`. If the file is missing, open the folder where you downloaded or extracted the project.

Inside the project, `ls -ld ./dot-sandbox` should start with `-` (a file). Run `sh ./dot-sandbox --version` again. For v0.4.0, expect `Dot Sandbox 0.4.0`.

## Tunnels access required

If [OpenAI Platform → Tunnels](https://platform.openai.com/settings/organization/tunnels) shows **Tunnels access required**, check that you selected the organization linked to your ChatGPT workspace. Ask the organization owner for access. If you own the organization and still see the message, [contact OpenAI Support](https://help.openai.com/en/articles/6614161-how-can-i-contact-support).

[Return to tunnel setup](../README.md#prepare-the-openai-tunnel)

## Other issues

|Symptom|Next check|
|---|---|
|Wrong dot program|Use sh ./dot-sandbox --help or the project shell.|
|Image unavailable|Check the daemon, architecture, saved image and env list. Build the named target before disconnecting.|
|No sources|Check HEAD, explicit relative paths and restricted Review file types.|
|Tests fail at baseline|Inspect doctor output and build missing locked dependencies separately.|
|No tunnel polling|Check official tunnel-client, rotation and duplicate session locks. Keep runtime keys private.|
|Polling with pending read|Select the intended plugin and ask for the exact random path again.|
|Task access denied|Use the operator group chosen at prepare time. Never relax task manifest permissions.|
|Interrupted export|Restart export --resume. Only matching complete successful receipts are reusable.|
