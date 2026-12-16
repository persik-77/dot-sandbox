"""Compute the Autopilot database location without touching Core state."""

from pathlib import Path


def state_path(state_root: Path) -> Path:
    """Return a lexical path; the caller owns validation and private directory setup."""
    root = Path(state_root)
    if not root.is_absolute():
        raise ValueError("state_root must be absolute")
    return root / "autopilot" / "state.sqlite3"
