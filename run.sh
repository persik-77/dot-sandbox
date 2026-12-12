#!/bin/sh
set -eu
if [ "${1:-}" = "--review-snapshot" ]; then
    [ "$#" -eq 2 ] && [ -d "$2" ] || exit 2
    work=$(cd "$2" && pwd -P)
    code=$(cd "$(dirname "$0")" && pwd -P)/review.py
    case "$work:$code" in
        *,*) printf '%s\n' 'Review bind paths must not contain commas.' >&2; exit 2 ;;
    esac
    lib=$(dirname "$code")
    [ -f "$work/manifest.json" ] && [ -f "$code" ] && [ -f "$lib/intelligence.py" ] && [ -f "$lib/policy.py" ] || exit 2
    set --
    if [ -n "${DOT_SANDBOX_SESSION:-}" ]; then
        case "$DOT_SANDBOX_SESSION" in *[!a-zA-Z0-9_-]*) exit 2 ;; esac
        set -- --label "io.dot-sandbox.session=$DOT_SANDBOX_SESSION"
    fi
    exec docker run --rm --pull=never -i --network=none --read-only --cap-drop=ALL \
        --security-opt=no-new-privileges --pids-limit=64 --memory=256m --cpus=1 \
        --user=65532:65532 --tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m \
        "$@" --mount "type=bind,src=$work,dst=/snapshot,readonly" \
        --mount "type=bind,src=$code,dst=/review.py,readonly" \
        --mount "type=bind,src=$lib/intelligence.py,dst=/review-lib/intelligence.py,readonly" \
        --mount "type=bind,src=$lib/policy.py,dst=/review-lib/policy.py,readonly" \
        --entrypoint python "${DOT_SANDBOX_IMAGE:-dot-sandbox:local}" \
        -I -B /review.py --mcp /snapshot
fi
if [ "$#" -ne 1 ] || [ ! -d "$1" ]; then
    printf '%s\n' 'Usage: sh run.sh /path/to/disposable-workspace' >&2
    exit 2
fi
work=$(cd "$1" && pwd -P)
case "$work" in
    /|/root|/home|/srv|/var|*,*) printf '%s\n' 'Use a dedicated workspace without commas in its path.' >&2; exit 2 ;;
esac
set --
if [ -n "${DOT_SANDBOX_SESSION:-}" ]; then
    case "$DOT_SANDBOX_SESSION" in
        *[!a-zA-Z0-9_-]*) printf '%s\n' 'Invalid session label.' >&2; exit 2 ;;
    esac
    set -- --label "io.dot-sandbox.session=$DOT_SANDBOX_SESSION"
fi
exec docker run --rm --pull=never -i --network=none --read-only --cap-drop=ALL \
    --security-opt=no-new-privileges --pids-limit=64 --memory=256m --cpus=1 \
    --user=65532:65532 --tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m \
    "$@" --mount "type=bind,src=$work,dst=/workspace" \
    "${DOT_SANDBOX_IMAGE:-dot-sandbox:local}" --stdio
