# react number demo

From the repository root, prepare the trusted example dependencies once on a networked Docker builder:

```sh
docker build --target frontend -t dot-sandbox:frontend .
```

Then build both bundled examples from fresh copies offline. No checkout is mounted:

```sh
docker run --rm --pull=never --network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges --user=65532:65532 --pids-limit=64 --memory=256m --cpus=1 --tmpfs /tmp:rw,noexec,nosuid,nodev,size=128m --entrypoint python -i dot-sandbox:frontend -B - frontend < examples/profile-smoke.py
```

For interactive development in a separate disposable copy of this folder with the listed dependencies installed locally:
Run `npm run build` or `npm run dev`. Open the loopback address printed by Vite.
Enter 21 and check for 42. A practice task is to support negative integers.
