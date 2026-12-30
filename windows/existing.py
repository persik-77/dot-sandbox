"""Existing-chat boundary. CAPTURE stays in the renderer. Persist is Windows-safe."""
from __future__ import annotations

from pathlib import Path

# Reuse the verified 0.7.3 CAPTURE text when the fixture is on sys.path / рядом.
CAPTURE = None


def load_capture(fixture_dir=None):
    global CAPTURE
    if CAPTURE:
        return CAPTURE
    candidates = []
    if fixture_dir:
        candidates.append(Path(fixture_dir) / "existing_browser.py")
    here = Path(__file__).resolve().parent
    candidates.append(here / "fixtures" / "existing_browser.py")
    for path in candidates:
        if path.is_file():
            ns = {}
            exec(path.read_text(encoding="utf-8"), ns)
            CAPTURE = ns["CAPTURE"]
            return CAPTURE
    raise FileNotFoundError("existing_browser.py fixture missing")


async def capture(page, fixture_dir=None):
    script = load_capture(fixture_dir)
    handle = await page.evaluate_handle(script)
    try:
        stamp = await handle.evaluate("x=>x && x.hash()")
        if not stamp or not await handle.evaluate("x=>x.base()"):
            raise ValueError("Unstable or unsupported conversation boundary")
        return handle, stamp
    except BaseException:
        await handle.dispose()
        raise


def persist(root, stamp):
    from .win_os import atomic_write, ensure_private_dir
    root = ensure_private_dir(root)
    if not isinstance(stamp, str) or not stamp.isascii():
        raise ValueError("boundary stamp must be ascii")
    atomic_write(Path(root) / "existing-boundary", stamp.encode("ascii"))
    return Path(root) / "existing-boundary"
