"""Windows launch details for the shared Browser transport.

Linux Browser.start stays unchanged. This module only chooses the Chrome
executable, profile path. It does not submit,
parse or stream conversation text.
"""
from __future__ import annotations

import os
import sys

if sys.platform != "win32":
    raise RuntimeError("chrome_launch is Windows-only")


def launch_options():
    """Chrome flags for the shared Browser."""
    args = [
        "--disable-background-networking",
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--disable-backgrounding-occluded-windows",
    ]
    kwargs = {"headless": False, "chromium_sandbox": True, "args": args}
    exe = os.environ.get("DOT_WIN_CHROME")
    if exe:
        kwargs["executable_path"] = exe
    else:
        kwargs["channel"] = "chrome"
    return kwargs


async def launch_persistent(driver, state):
    return await driver.chromium.launch_persistent_context(str(state / "browser"), **launch_options())
