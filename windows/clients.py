"""Disposable client config adapters. Never touches real user profiles."""
from __future__ import annotations

import json
from pathlib import Path

from .win_os import atomic_write, ensure_private_dir

CLIENTS = ("hermes", "opencode", "openclaw", "continue", "cline")


def write_disposable(root, client, port, key_env="DOT_LOCAL_API_KEY"):
    if client not in CLIENTS:
        raise ValueError("unknown client")
    root = ensure_private_dir(root)
    base = f"http://127.0.0.1:{int(port)}/v1"
    if client == "hermes":
        path = root / "config.yaml"
        text = (
            "providers:\n"
            "  dot-local:\n"
            f"    base_url: {base}\n"
            "    key_env: DOT_LOCAL_API_KEY\n"
            "    model: astra-6.2-ultra\n"
        )
        atomic_write(path, text)
    elif client == "opencode":
        path = root / "opencode.json"
        atomic_write(path, json.dumps({
            "provider": {
                "dot-local": {
                    "npm": "@ai-sdk/openai-compatible",
                    "options": {"baseURL": base, "apiKey": "{env:DOT_LOCAL_API_KEY}"},
                    "models": {"astra-6.2-ultra": {}},
                }
            }
        }, indent=2))
    elif client == "openclaw":
        path = root / "openclaw.json"
        atomic_write(path, json.dumps({
            "models": {"providers": {"dot-local": {"baseUrl": base, "apiKey": "${DOT_LOCAL_API_KEY}"}}}
        }, indent=2))
    elif client == "continue":
        path = root / "config.yaml"
        atomic_write(path, f"schema: v1\nmodels:\n  - name: dot\n    provider: openai\n    apiBase: {base}\n    apiKey: ${{{{ secrets.DOT_LOCAL_API_KEY }}}}\n")
    else:
        path = root / "cline.json"
        atomic_write(path, json.dumps({
            "apiProvider": "openai",
            "openAiBaseUrl": base,
            "openAiModelId": "astra-6.2-ultra",
            "headers": {"X-Dot-Client": "cline-disposable", "X-Dot-Binding": "dot-auto"},
        }, indent=2))
    return path


def load(path):
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        return json.loads(text)
    return text
