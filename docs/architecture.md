# Trust boundaries

![Data flow](architecture.svg)

The operator chooses explicit committed blobs. Path policy and content scanning run before staging. The original checkout stays outside the container. A read-only Review snapshot exposes a small tool list. A writable task exposes only its disposable tree through stdio MCP. The default runtime has no network, host Docker socket or added capabilities.

Protected checks live alongside the baseline. Verification reconstructs a candidate from that baseline and an inspected patch in a separate directory. Check output is untrusted. Export receipts bind content hashes, image and verifier. Host-side evidence and review remain necessary. Dependency downloads are a separate build operation. Updates use a separate operator-trusted release key.
