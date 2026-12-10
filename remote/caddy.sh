#!/bin/sh
# Run as the dedicated proxy user; Caddy handles certificates and HTTPS.
set -eu
test "$#" -eq 2 || { printf '%s\n' 'Usage: sh remote/caddy.sh mcp.example.com /private/path/bearer.token' >&2; exit 2; }
case "$1" in ''|*[!a-zA-Z0-9.-]*) printf '%s\n' 'Use a bare DNS hostname.' >&2; exit 2;; esac
test "$(id -u)" -ne 0 || { printf '%s\n' 'Run Caddy as its unprivileged service account.' >&2; exit 2; }
test -f "$2" && test ! -L "$2" && test "$(stat -c '%a:%u' "$2")" = "600:$(id -u)" || {
    printf '%s\n' 'The token file must be owned by the proxy user with mode 600.' >&2; exit 2;
}
DOT_MCP_BEARER=$(cat -- "$2")
case "$DOT_MCP_BEARER" in ''|*[!a-zA-Z0-9_-]*) exit 2;; esac
test "${#DOT_MCP_BEARER}" -ge 32 && test "${#DOT_MCP_BEARER}" -le 128 || exit 2
DOT_MCP_SITE=$1
export DOT_MCP_BEARER DOT_MCP_SITE
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
exec caddy run --config "$here/Caddyfile" --adapter caddyfile