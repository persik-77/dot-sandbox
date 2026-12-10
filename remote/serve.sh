#!/bin/sh
# Rootful local Docker only: join the private network namespace, not the mount namespace.
set -eu
test "$#" -eq 1 || { printf '%s\n' 'Usage: sudo sh remote/serve.sh /path/to/disposable-task' >&2; exit 2; }
test "$(id -u)" -eq 0 || { printf '%s\n' 'Root is required to join the private network namespace.' >&2; exit 2; }
here=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
work=$(python3 -I -B "$here/dot.py" workspace "$1")
case "$work" in *,*) printf '%s\n' 'Workspace path must not contain commas.' >&2; exit 2;; esac
gid=${DOT_RELAY_GID:-$(getent group caddy | cut -d: -f3)}
case "$gid" in ''|*[!0-9]*|0) printf '%s\n' 'Set DOT_RELAY_GID to the non-root proxy group ID.' >&2; exit 2;; esac
docker_local() { docker --host unix:///var/run/docker.sock "$@"; }
state=/run/dot-sandbox-mcp
cid= relay=
umask 022
mkdir -m 0755 "$state" || { printf '%s\n' 'Relay already running or state directory needs operator review.' >&2; exit 1; }
cleanup() {
    if [ -n "$relay" ]; then kill "$relay" 2>/dev/null || true; wait "$relay" 2>/dev/null || true; fi
    if [ -n "$cid" ]; then docker_local stop --time 2 "$cid" >/dev/null 2>&1 || true; fi
    if [ -S "$state/relay/mcp.sock" ]; then unlink "$state/relay/mcp.sock"; fi
    rmdir "$state/relay" "$state" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
install -d -m 0750 -o 65533 -g "$gid" "$state/relay"
cid=$(docker_local run --detach --rm --init --pull=never --network=none --read-only --cap-drop=ALL \
    --security-opt=no-new-privileges --pids-limit=64 --memory=256m --cpus=1 --user=65532:65532 \
    --tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m \
    --mount "type=bind,src=$work,dst=/workspace" \
    "${DOT_SANDBOX_IMAGE:-dot-sandbox:local}" --host 127.0.0.1 --port 8765)
pid=$(docker_local inspect --format '{{.State.Pid}}' "$cid")
case "$pid" in ''|*[!0-9]*) exit 1;; esac
test "$pid" -gt 1
test "$(readlink "/proc/$pid/ns/net")" != "$(readlink /proc/self/ns/net)"
# Only this unprivileged process can bridge host ingress to isolated loopback.
nsenter --target "$pid" --net -- setpriv --reuid=65533 --regid="$gid" --clear-groups \
    --no-new-privs --bounding-set=-all --inh-caps=-all --ambient-caps=-all \
    socat "UNIX-LISTEN:$state/relay/mcp.sock,mode=0660,fork,max-children=8" TCP4:127.0.0.1:8765 &
relay=$!
wait "$relay"