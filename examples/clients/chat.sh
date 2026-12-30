#!/bin/sh
set +x
set -eu
: "${DOT_LOCAL_API_KEY:?Set DOT_LOCAL_API_KEY in the environment}"
case "$DOT_LOCAL_API_KEY" in *[!A-Za-z0-9._-]*) exit 2;; esac
port=${DOT_PORT:-18861}
case "$port" in *[!0-9]*) exit 2;; esac
[ "$port" -gt 0 ] && [ "$port" -le 65535 ] || exit 2
# Keep the bearer out of argv. No .curlrc, proxy, redirects or retry.
printf 'Authorization: Bearer %s\n' "$DOT_LOCAL_API_KEY" | curl -q --noproxy '*' \
    --header @- --header 'Content-Type: application/json' --max-time 210 --retry 0 \
    --silent --show-error --fail-with-body --data-binary \
    '{"model":"astra-6.2-ultra","messages":[{"role":"user","content":"Reply exactly READY"}],"store":false}' \
    "http://127.0.0.1:$port/v1/chat/completions"
