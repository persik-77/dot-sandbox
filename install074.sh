#!/bin/sh
# Clean Darwin setup for this checkout. No sudo, no global install, no service load.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
if [ "$(uname -s)" != Darwin ]; then
    printf '%s\n' 'install074.sh supports Darwin only.' >&2
    exit 2
fi
umask 077
prefix="$here/.venv074"
if [ -L "$prefix" ] || { [ -e "$prefix" ] && [ ! -f "$prefix/.dot074-owned" ]; }; then
    printf '%s\n' 'Refusing to overwrite an unrelated environment.' >&2
    exit 2
fi
installed=
# Prefer interpreters that have wheels for the pinned Provider packages.
# A newer python3, such as 3.15, is tried only after 3.11 through 3.14.
for candidate in python3.14 python3.13 python3.12 python3.11 python3; do
    command -v "$candidate" >/dev/null 2>&1 || continue
    if ! "$candidate" -I -S -c 'import sys; sys.exit(not ((3, 11) <= sys.version_info[:2] <= (3, 14)))' >/dev/null 2>&1; then
        continue
    fi
    if [ ! -d "$prefix" ]; then
        mkdir "$prefix" || exit 2
        : > "$prefix/.dot074-owned"
    fi
    if [ ! -x "$prefix/bin/python" ]; then
        "$candidate" -I -B -m venv "$prefix" || exit 2
    fi
    if "$prefix/bin/python" -I -B -m pip --isolated install --only-binary=:all: -r "$here/provider061/requirements.txt" PyYAML==6.0.3; then
        installed=$candidate
        break
    fi
    break
done
if [ -z "$installed" ]; then
    printf '%s\n' 'Python 3.11 through 3.14 with binary wheels for the pinned Provider packages is required.' >&2
    exit 127
fi
printf '%s\n' "Installed project-local environment at $prefix"
printf '%s\n' "Run: $here/dot-sandbox --version"
