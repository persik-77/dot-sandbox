"""Strict, side-effect-free Autopilot configuration for the direct route."""

from collections.abc import Mapping

from autopilot.contracts import ContractError, PolicyError


_FIELDS = ("mode", "profile", "route", "limits")
_MODES = ("Quick", "Standard", "Deep", "Research", "Continuous", "Custom")
_MIB = 1024 * 1024
_METRICS = (
    "time_s",
    "stages",
    "attempts_per_stage",
    "tool_calls",
    "transfer_bytes",
    "workspace_bytes",
    "parallelism",
)
# Tuple order follows _METRICS. Caps never double as caller-owned output.
_CAPS = {
    "Conservative": (900, 3, 1, 50, 8 * _MIB, 128 * _MIB, 1),
    "Standard": (2700, 8, 2, 150, 32 * _MIB, 256 * _MIB, 1),
    "Extended": (7200, 16, 3, 300, 64 * _MIB, 512 * _MIB, 1),
}


def _key_snapshot(view, allowed: tuple[str, ...]) -> dict[str, str]:
    # The value retains the exact original object for direct lookup.
    keys = {}
    for key in view:
        if type(key) is not str or key not in allowed or key in keys:
            raise ValueError("Invalid or duplicate key")
        keys[key] = key
    return keys


def _value_snapshot(key: str, value: object) -> str | int | dict:
    if key == "limits":
        return _fields(value, _METRICS, "limits")
    if key in _METRICS:
        if type(value) is int:
            return value
    elif type(value) is str:
        return value
    raise ValueError("Invalid value type")


def _fields(raw: object, allowed: tuple[str, ...], scope: str) -> dict:
    """Snapshot only after size, key views, item pairs and lookup agree."""
    if not isinstance(raw, Mapping):
        raise ContractError(f"{scope} must be a mapping")
    try:
        size = len(raw)
        keys = _key_snapshot(raw, allowed)
        named_keys = _key_snapshot(raw.keys(), allowed)
        if len(keys) != size or named_keys.keys() != keys.keys():
            raise ValueError("Key views and size disagree")

        item_keys = {}
        snapshot = {}
        for key, value in raw.items():
            if type(key) is not str or key not in keys or key in item_keys:
                raise ValueError("Invalid, unlisted or duplicate item")
            item_keys[key] = key
            # Copy nested limits now, before lookups can change the input.
            snapshot[key] = _value_snapshot(key, value)
        if item_keys.keys() != keys.keys():
            raise ValueError("Missing item")

        for name, iter_key in keys.items():
            originals = (iter_key, named_keys[name], item_keys[name])
            seen_ids = set()
            for original in originals:
                identity = id(original)
                if identity in seen_ids:
                    continue
                seen_ids.add(identity)
                lookup = _value_snapshot(name, raw[original])
                # Both sides now contain only exact builtin strings, integers
                # or detached dicts of those types. No caller equality runs.
                if lookup != snapshot[name]:
                    raise ValueError("Item and lookup values disagree")
    except Exception:
        # Mapping hooks can fail; do not echo their exception text.
        raise ContractError(f"{scope} mapping has conflicting or unreadable fields") from None
    return snapshot


def _resolve(profile: str, overrides: Mapping) -> tuple[dict, dict]:
    if type(profile) is not str or profile not in _CAPS:
        raise ContractError("Unknown or invalid profile")
    caps = dict(zip(_METRICS, _CAPS[profile], strict=True))
    supplied = _fields(overrides, _METRICS, "limits")
    for key, value in supplied.items():
        # A bool is an int subclass, but not a budget quantity.
        if type(value) is not int or value < 1:
            raise ContractError(f"limits.{key} must be a positive integer")
        if value > caps[key]:
            raise PolicyError(f"limits.{key} exceeds the selected profile")
    return caps, supplied


def effective_limits(profile: str, overrides: Mapping) -> dict:
    """Expand explicit restrictions into all seven limits (seconds, counts, bytes)."""
    caps, supplied = _resolve(profile, overrides)
    return caps | supplied


def validate_config(raw: Mapping) -> dict:
    """Return a detached config; limits contains only the supplied overrides.

    Use effective_limits(config["profile"], config["limits"]) for enforcement.
    A mode never chooses a different route or raises budget ceilings.
    """
    fields = _fields(raw, _FIELDS, "configuration")
    mode = fields.get("mode", "Standard")
    profile = fields.get("profile", "Standard")
    route = fields.get("route", "direct")
    if type(mode) is not str or mode not in _MODES:
        raise ContractError("Unknown or invalid mode")
    if type(route) is not str:
        raise ContractError("route must be a string")
    if route != "direct":
        raise PolicyError("Only the direct route is supported")
    _, limits = _resolve(profile, fields.get("limits", {}))
    return {"mode": mode, "profile": profile, "route": route, "limits": limits}
