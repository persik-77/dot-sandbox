#!/bin/sh
# Configure the official OpenAI connector without exposing a VPS port.
set -eu
if [ "${1:-}" = --task ]; then
    [ "$#" -eq 3 ] || { printf '%s\n' 'Usage: sh remote/tunnel.sh --task TASK SESSION' >&2; exit 2; }
    root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
    exec sh "$root/dot-sandbox" connect --task "$2" --session "$3"
fi
test "$#" -eq 1 || { printf '%s\n' 'Usage: sh remote/tunnel.sh /absolute/path/to/workspace' >&2; exit 2; }
test "$(id -u)" -ne 0 || { printf '%s\n' 'Run the connector as your trusted non-root Docker operator.' >&2; exit 2; }
command -v tunnel-client >/dev/null
case "${DOT_TUNNEL_ID:-}" in tunnel_?*) ;; *) printf '%s\n' 'Set DOT_TUNNEL_ID to your Platform tunnel ID.' >&2; exit 2;; esac
test -n "${CONTROL_PLANE_API_KEY:-}" || { printf '%s\n' 'Load the Platform runtime key in CONTROL_PLANE_API_KEY privately.' >&2; exit 2; }
here=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
work=$(CDPATH= cd -- "$1" && pwd -P)
image=${DOT_SANDBOX_IMAGE:-dot-sandbox:local}
case "$here:$work:$image" in *[!a-zA-Z0-9._:/@-]*) printf '%s\n' 'Use paths and image names without spaces or shell punctuation.' >&2; exit 2;; esac
tunnel-client init --sample sample_mcp_stdio_local --profile dot-sandbox --tunnel-id "$DOT_TUNNEL_ID" \
    --mcp-command "env -u CONTROL_PLANE_API_KEY DOT_SANDBOX_IMAGE=$image sh $here/run.sh $work"
tunnel-client doctor --profile dot-sandbox
exec tunnel-client run --profile dot-sandbox