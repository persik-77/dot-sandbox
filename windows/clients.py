"""Disposable client config adapters. Never touches real user profiles."""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

from provider import provider_api
from provider.clients_profiles import entries, thinking
from .win_os import atomic_write, ensure_private_dir

CLIENTS = ("hermes", "opencode", "openclaw", "continue", "cline")


def write_disposable(root, client, port, key_env="DOT_LOCAL_API_KEY", *, pairs=None, preset=None):
    if client not in CLIENTS:
        raise ValueError("unknown client")
    # Offline setup has compatibility syntax only, never implied 6.3 access.
    levels = provider_api.EFFORTS if pairs is None else provider_api.caps.sanitized(pairs)
    models = provider_api.caps.presets(levels)
    if preset is None:
        preset = os.environ.get(provider_api.caps.PRESET_ENV, provider_api.caps.DEFAULT)
    preset = provider_api.caps.select_preset(models, preset)
    if key_env != "DOT_LOCAL_API_KEY":
        raise ValueError("Unsupported credential reference")
    namespace = client + '-' + secrets.token_hex(12)
    root = ensure_private_dir(root)
    base = f"http://127.0.0.1:{int(port)}/v1"
    if client == "hermes":
        path = root / "config.yaml"
        local = entries(client, namespace, port, models, preset=preset)
        providers = {"dot-local": local}
        if any(v in ("high", "xhigh", "max") for values in levels.values() for v in values):
            providers["dot-thinking"] = thinking(port, local["extra_headers"], pairs=levels, preset=preset)
        atomic_write(path, json.dumps({"providers": providers}, indent=2))
    elif client == "opencode":
        path = root / "opencode.json"
        local = entries(client, namespace, port, models)
        atomic_write(path, json.dumps({"provider": {"dot-local": local}}, indent=2))
    elif client == "openclaw":
        path = root / "openclaw.json"
        local = entries(client, namespace, port, models)
        atomic_write(path, json.dumps({"models": {"providers": {"dot-local": local}}}, indent=2))
    elif client == "continue":
        path = root / "config.yaml"
        local = entries(client, namespace, port, models)
        atomic_write(path, json.dumps({"schema": "v1", "models": local}, indent=2))
    else:
        path = root / "cline.json"
        atomic_write(path, json.dumps({
            "apiProvider": "openai",
            "openAiBaseUrl": base,
            "openAiModelId": preset,
            "headers": {"X-Dot-Client": namespace, "X-Dot-Binding": "dot-auto"},
        }, indent=2))
    return path


def load(path):
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        return json.loads(text)
    return text
