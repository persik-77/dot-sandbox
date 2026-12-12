#!/bin/sh
set -eu
cd "$(dirname "$0")"
python_bin=
for candidate in python3 python3.14 python3.13 python3.12 python3.11; do
    command -v "$candidate" >/dev/null 2>&1 || continue
    if "$candidate" -I -S -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
        python_bin=$candidate
        break
    fi
done
if [ -z "$python_bin" ]; then
    echo 'dot-sandbox requires Python 3.11 or newer.' >&2
    exit 127
fi
exec "$python_bin" -IB -c '
from pathlib import Path
import os, shlex, sys
sys.path.insert(0,str(Path.cwd()))
from core import private
if os.getuid()==0:
    raise SystemExit("Install as the operator")
directory = Path.home()/".local/bin"
directory.mkdir(parents=True,exist_ok=True)
s = directory.lstat()
if directory.is_symlink() or s.st_uid!=os.getuid() or s.st_mode & 0o022:
    raise SystemExit("Unsafe bin directory")
with (directory/"dot-sandbox").open("x") as out:
    out.write("#!/bin/sh\nexec "+shlex.join([sys.executable,"-IB",str(Path.cwd()/"updater.py")])+" \"$@\"\n")
    os.fchmod(out.fileno(),0o700)
print("Installed dot-sandbox. Keep this checkout for the launcher.")
'
