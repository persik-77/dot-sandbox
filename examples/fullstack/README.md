# fullstack number demo

From the repository root, prepare the image on a trusted builder with registry access:

```sh
docker build --target fullstack -t dot-sandbox:fullstack .
```

Run the following offline. The test copies the bundled sources to temporary storage, links the prepared modules, runs Vite and the API tests, and checks 21 → 42 through headless Chromium on container loopback. Nothing is published or mounted from your project.

```sh
docker run --rm --pull=never --network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges --user=65532:65532 --init --pids-limit=192 --memory=256m --cpus=1 --tmpfs /tmp:rw,noexec,nosuid,nodev,size=128m --entrypoint python -i dot-sandbox:fullstack -B - fullstack < examples/profile-smoke.py
```

Only the isolated browser and fullstack profile smoke runs use Docker init to reap orphaned children and a 192-task ceiling for Chromium processes and threads. Normal agent and verification containers still have a 64-task ceiling; Chromium can exhaust it. Memory, CPU, filesystem and network restrictions are unchanged.

For interactive development in a separate disposable copy of this folder with the listed dependencies installed locally:
Run `npm run build` then `python3 -B api.py` and open http://127.0.0.1:8080. The Python server serves dist and /double on the same origin. Run `python3 -B -m unittest -v` to test the API logic.
Enter 21 and check for 42. A practice task is to support negative integers.
