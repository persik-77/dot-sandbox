"""Exact lexical access decisions. A027 must separately enforce filesystem safety."""

from collections.abc import Mapping

from autopilot.contracts import PolicyError


_MODES = frozenset({"Quick", "Standard", "Deep", "Research", "Continuous", "Custom"})
_GRANTS = {"read": "readable", "edit": "editable", "create": "creatable"}
_SCOPES = (*_GRANTS.values(), "protected")
_REQUIRED = frozenset({"mode", *_SCOPES})
_KEYS = _REQUIRED | {"readonly_verified"}


def _path(value: object) -> str:
    """Check the spelling before any operation that could collapse components."""
    if type(value) is not str or "\\" in value or not value.isprintable():
        raise PolicyError("Expected a printable relative POSIX path")
    for part in value.split("/"):
        if not part or part in (".", "..") or part.strip() != part:
            raise PolicyError("Empty or ambiguous path component")
        if len(part) >= 2 and part[1] == ":" and part[0].isascii() and part[0].isalpha():
            raise PolicyError("Drive-qualified components are not allowed")
    return value


def _field(key: object) -> str:
    # Do not hash, compare or stringify user-defined string subclasses.
    if type(key) is not str or key not in _KEYS:
        raise PolicyError("Unknown access policy field")
    return key


def _fields(keys) -> dict[str, str]:
    originals: dict[str, str] = {}
    for entry in keys:
        key = _field(entry)
        if key in originals:
            raise PolicyError("Duplicate access policy field")
        originals[key] = key
    return originals


def _snapshot_value(key: str, value: object) -> tuple[type, object]:
    kind = type(value)
    if key == "mode":
        if kind is not str or value not in _MODES:
            raise PolicyError("Unknown access mode")
        return (str, value)
    if key == "readonly_verified":
        if kind is not bool:
            raise PolicyError("Read-only verification must be boolean")
        return (bool, value)

    # Preserve sequence order and collection type when comparing views; do
    # not serialize to JSON or accept callbacks inside a path collection.
    if kind is list or kind is tuple:
        return (kind, tuple(_path(entry) for entry in value))
    if kind is set or kind is frozenset:
        return (kind, frozenset(_path(entry) for entry in value))
    raise PolicyError("Expected an explicit collection of paths")


def _snapshot_policy(policy: Mapping) -> dict:
    if not isinstance(policy, Mapping):
        raise PolicyError("Expected an access policy mapping")
    try:
        declared = _fields(policy)
        keyed = _fields(policy.keys())
        names = declared.keys()
        if not _REQUIRED <= names:
            raise PolicyError("Missing access policy fields")
        if names != keyed.keys() or len(policy) != len(declared):
            raise PolicyError("Inconsistent access policy keys")

        entries = []
        seen = set()
        for pair in policy.items():
            if (type(pair) is not tuple and type(pair) is not list) or len(pair) != 2:
                raise PolicyError("Expected access policy key/value pairs")
            key = _field(pair[0])
            if key in seen or key not in declared:
                raise PolicyError("Duplicate or unlisted access policy field")
            seen.add(key)
            entries.append((key, _snapshot_value(key, pair[1])))
        if seen != names:
            raise PolicyError("Missing access policy entries")

        for key, (kind, snapshot) in entries:
            # Text equality establishes coverage but does not prove that a
            # custom Mapping answers consistently for distinct key objects.
            checked_ids = set()
            for original in (declared[key], keyed[key], key):
                identity = id(original)
                if identity in checked_ids:
                    continue
                checked_ids.add(identity)
                indexed_kind, indexed_snapshot = _snapshot_value(key, policy[original])
                if indexed_kind is not kind or indexed_snapshot != snapshot:
                    raise PolicyError("Inconsistent access policy values")
    except PolicyError:
        raise
    except Exception:
        # A custom mapping must never turn a failed read into an allowance.
        raise PolicyError("Cannot inspect access policy mapping") from None
    return {key: snapshot for key, (_, snapshot) in entries}


def authorize(operation: str, path: str | None, policy: Mapping) -> None:
    """Return None on explicit permission, otherwise raise PolicyError.

    Each list grants only its own operation, never a subtree or pattern.
    Protection overrides write grants. A Research read also requires an
    independent, positive read-only proof; no such proof permits a write.
    """
    if type(operation) is not str or operation not in _GRANTS:
        raise PolicyError("Unknown operation")
    target = _path(path)
    rules = _snapshot_policy(policy)
    if rules["mode"] == "Research" and (
        operation != "read" or rules.get("readonly_verified", False) is not True
    ):
        raise PolicyError("Research allows only verified read-only access")
    if operation != "read" and target in rules["protected"]:
        raise PolicyError("Protected path cannot be written")
    if target not in rules[_GRANTS[operation]]:
        raise PolicyError("Operation not explicitly granted")
