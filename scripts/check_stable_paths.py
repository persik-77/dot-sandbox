"""Reject release stamps in tracked paths, including directory segments."""
import re
import subprocess
import sys


# File formats, product names, and protocol terms, not release numbers.
TERMS = re.compile(r'(?<![a-z0-9])(?:mp4|n8n|e2e|ps1|ipv[46]|sha256|base64|utf8|arm64|amd64|x86_64)(?![a-z0-9])', re.I)


def stamped(path):
    return bool(re.search(r'\d', TERMS.sub('', path)))


if __name__ == '__main__':
    names = subprocess.check_output(['git', 'ls-files', '-z']).decode().split('\0')
    bad = sorted({p for p in names if stamped(p)})
    if bad:
        print('Use stable descriptive names, not release stamps:', *bad, sep='\n')
        sys.exit(1)
