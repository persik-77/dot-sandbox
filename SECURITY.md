# Security policy

## Report a vulnerability

Do not put exploit details, credentials, cookies, browser history, viewer links or private endpoints in a public issue.

Open **[Report a vulnerability](https://github.com/persik-77/dot-sandbox/security/advisories/new)** to send a private report. If GitHub does not offer that form, open an issue that only asks for a private contact, without details.

Include the output of `./dot-sandbox --version`, the host system, the affected component, the steps to reproduce with a harmless fixture, and what an attacker gains.

## Supported versions

Fixes go into the latest [stable release](https://github.com/persik-77/dot-sandbox/releases/latest). Older versions do not get separate patches.

## What the project protects

- Task code runs in containers without network access, added privileges or the Docker socket. It works on a disposable copy, not your original project.
- Selected files are checked for common secret formats before they are copied. The check can miss unusual ones, so do not select files that hold secrets.
- If Docker or the Linux VM is missing, project code does not run on the host instead.
- Core updates need a signature from a key you verified independently.

A way around any of these is a vulnerability.

## Known limits

- Containers share a kernel with their Linux host or VM. For code you believe is malicious, use a separate machine without personal data.
- On Windows, an administrator inside the WSL2 distribution can mount Windows drives. Task containers and file parsers run without that right, but do not start untrusted programs in the distribution yourself. See the [Linux VM guide](docs/vm-hosts.md).
- Provider drives your signed-in ChatGPT browser session. Anyone with its local API key can send requests as you, so keep the API on loopback. Automating an account can also lead to restrictions on it.
- Pillow 13.0.0 has a published advisory with no fixed version yet. Provider uses Pillow to read images and documents, so open only files you trust.
