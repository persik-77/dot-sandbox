"""Closed schemas shared by the independent verifier and artifact reader."""

from dataclasses import asdict, fields
from hashlib import sha256
import re

from autopilot.contracts import Binding, ContractError, canonical_json, digest
from policy import MAX_FILE, scan


class VerificationError(ContractError):
    """Refusal with a stable diagnostic, never a path, command or runner output."""


def require(ok, message="invalid verification evidence"):
    if not ok:
        raise VerificationError(message)


def identifier(value):
    require(type(value) is str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}", value),
            "invalid verification identifier")
    scan(value.encode())
    return value


def fresh_challenge(token, seen):
    require(type(token) is str and re.fullmatch(r"[a-f0-9]{32}", token)
            and token not in seen, "invalid or repeated verification request")
    seen.add(token)
    return token


def hash_id(value):
    require(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value),
            "invalid verification digest")
    return value


def count(value, upper=(1 << 63) - 1, lower=1):
    require(type(value) is int and lower <= value <= upper, "invalid verification count")
    return value


def raw_hash(data):
    return sha256(data).hexdigest()


def encode(record):
    data = (canonical_json(record) + "\n").encode()
    require(len(data) <= MAX_FILE)
    scan(data)
    return data


def pinned(binding):
    require(type(binding) is Binding, "expected a current binding")
    for item in fields(Binding):
        value = getattr(binding, item.name)
        if item.name in ("task_id", "stage_id", "attempt_id"):
            identifier(value)
        elif item.name == "source_commit":
            require(type(value) is str and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", value)
                    and value.strip("0"), "invalid full source commit")
        elif item.name == "image_id":
            require(type(value) is str and re.fullmatch(r"sha256:[a-f0-9]{64}", value),
                    "expected an immutable image id")
        else:
            hash_id(value)
    require(binding.baseline != binding.candidate_digest, "empty candidate")
    return digest(asdict(binding))


def catalog(required):
    """Exactly the approved checks and named tests; never command strings."""
    require(type(required) is dict and 1 <= len(required) <= 128, "empty or large check plan")
    suites = {}
    total = 0
    for name, cases in required.items():
        identifier(name)
        require(type(cases) in (tuple, list) and 1 <= len(cases) <= 2048, "missing test plan")
        total += len(cases)
        require(total <= 2048, "too many required tests")
        ids = tuple(sorted(identifier(case) for case in cases))
        require(len(set(ids)) == len(ids), "duplicate test id")
        suites[name] = ids
    return dict(sorted(suites.items()))


def checks_digest(suites, protected_digest):
    # A009 permits opaque references. This offline profile pins actual required
    # test IDs and protected bytes/modes in addition to the set of check IDs.
    return digest({"required": suites, "protected_digest": hash_id(protected_digest)})
