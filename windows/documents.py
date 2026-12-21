"""Local document extraction for synthetic fixtures. No OCR, no remote fetch."""
from __future__ import annotations

from pathlib import Path

from .win_os import atomic_write, ensure_private_dir

TEXT_SUFFIXES = {".txt", ".md", ".py", ".json", ".csv", ".html"}


def extract(path):
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(str(path))
    suffix = path.suffix.lower()
    if suffix not in TEXT_SUFFIXES:
        return {
            "ok": False,
            "path": str(path),
            "reason": "unsupported_or_needs_ocr",
            "text": None,
        }
    text = path.read_text(encoding="utf-8")
    return {
        "ok": True,
        "path": str(path),
        "suffix": suffix,
        "chars": len(text),
        "text": text,
        "backend": "local-text",
    }


def extract_to(path, dest):
    result = extract(path)
    dest = ensure_private_dir(dest)
    atomic_write(dest / "extract.json", __import__("json").dumps({k: v for k, v in result.items() if k != "text"}, indent=2))
    if result.get("text") is not None:
        atomic_write(dest / "extract.txt", result["text"])
    return result
