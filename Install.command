#!/bin/sh
set -eu
cd -P "$(dirname "$0")"
for py in python3.14 python3.13 python3.12 python3.11 python3; do
  if "$py" -I -c 'import sys; sys.exit(sys.version_info < (3,11))' 2>/dev/null; then
    exec "$py" -I -B ./scripts/launch111.py "$@"
  fi
done
echo 'Install Python 3.11+ from python.org and retry.' >&2
exit 1