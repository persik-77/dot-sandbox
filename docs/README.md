# Dot Sandbox operator guide

**To try it without Docker or an account**, [record a local goal](quickstart.md#record-a-local-goal). You will get a task ID and a history, not a patch. **To see a bug fixed and tested**, use the [Core smoke demo](quickstart.md#run-the-core-demo) on a separate, approved Linux machine. The demo edits a disposable fixture, not your repository.

## Choose a workflow

| What you want | Start here | Where it stops |
| --- | --- | --- |
| Save, inspect or cancel a goal | [Autopilot commands](autopilot/README.md) | Local state only. No worker starts, and no agent receives the goal. |
| Use a command outside the checkout | [Preview the private launcher](autopilot/install.md) | One checkout-bound wrapper. Its removal does not erase tasks. |
| Review or change selected code | [First project](quickstart.md) or [read-only review](review.md) | Core works on committed inputs. Review forbids execution. You decide whether to apply an exported patch. |
| Understand an existing Core installation | [Compatibility and updates](compatibility.md) · [Operator reference](reference.md) | The managed Core selector is independent of the Autopilot launcher. |
| Connect a client | [Core connection guide](../remote/README.md) · [Client configuration](integrations.md) | Requires separate authorization. A local demo is not a connection test. |
| Evaluate optional integrations | [Public Bridge](public-bridge/README.md) · [Hermes Tools](hermes-tools/README.md) | Off by default. A handler is not a listener; a tool request is not permission to execute it. |

## Check what you received

Start with the exact revision and file list from an independent review. A filename, version banner or checksum supplied only by the download itself does not establish trust. If you have only an overlay, apply it **to the reviewed base in a disposable copy** before checking the result. Do not mix files from different revisions.

| Delivery | How to recognize it | What is not included |
| --- | --- | --- |
| Complete candidate checkout | Top-level `dot-sandbox`, `dot.py`, Core modules, `install-autopilot.sh`, the full `autopilot/` tree with `runtime/` and `verification/`, `bridge/`, docs, examples and tests | No evidence of live service access, a signed upgrade or a verified deployment. |
| Core v0.4.0 updater | [The packer](../release_pack.py) selects 50 paths from a Git commit. The portable ZIP has two architecture names, with a separate manifest. | No Autopilot tree, private launcher installer, Bridge, Python bot example or Docker images. The packer does not sign the manifest. |
| Autopilot launcher | [The installer](../install-autopilot.sh) checks 31 required paths in this revision before installing a wrapper. | It does not copy those files. That preflight is neither a complete inventory nor a check of their contents. |
| Optional Public Bridge | [Package metadata](../bridge/pyproject.toml) describes the standalone `bridge` package. | No personal coordinator, credentials, Hermes adapter, listener or model. The personal coordinator and Hermes contracts are separate source modules. |

A Core version string of `Dot Sandbox 0.4.0` does **not** identify this candidate. Cloning the v0.4.0 tag or activating the Core ZIP is not an Autopilot upgrade. Keep the old checkout and its private state intact. Use a separate source directory, launcher prefix and state root for the candidate. To return to the old version, use its original launcher and state. Do not let an older CLI open a newer database. See [launcher removal](autopilot/install.md#remove-or-roll-back) and [managed Core rollback](compatibility.md#managed-installation).

## Before accepting a delivery

1. Check the trusted file inventory and the revision, including hidden build inputs. If a reviewed digest differs, stop and investigate the origin of the replacement. Do not refresh an expected digest just to clear a failing test.
2. In a clean, disposable source copy containing this guide, run the focused static check below using Python 3.11+. It parses manifests, example paths and local links without importing the application or running commands from the guides.

   ```sh
   python3 -I -B -S tests/test_distribution_delivery.py -v
   ```

3. Check actual archives independently against the authorized revision, matching architecture, file list, hashes and signature where required. A static source check cannot validate an archive you have not received. Review any source archive separately: a full Git archive does not use the narrower Core ZIP allowlist.
4. Require the relevant operational evidence separately: a clean install and removal, a rollback, the native image checks, or an approved client exercise. Record unperformed checks as `NOT_RUN`. Do not count them as passes or infer zero usage from missing data.

If a task or command is interrupted, preserve its original ID, directory and history. Reconcile what happened before starting anything again. For a failed local check, see [Troubleshooting](troubleshooting.md).
