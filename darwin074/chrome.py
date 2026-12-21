"""Discover the installed Google Chrome app. No browser download."""
import os
from pathlib import Path

APP = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')


def executable():
    candidates = [APP, Path.home() / 'Applications/Google Chrome.app/Contents/MacOS/Google Chrome']
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK) and not path.is_symlink():
            return path.resolve(strict=True)
    raise FileNotFoundError('Google Chrome is not installed at the macOS app path')
