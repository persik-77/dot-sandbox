# Troubleshooting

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
