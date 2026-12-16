"""Offline release verification. No automatic dispatch or live runner.

Construct Verifier with independent local ports and a protected suite catalog.
Feed verify() a fresh approved A032 workspace and the frozen Git text patch.
Only a passing attempt can be published by export(parent, binding=...). The
trusted observer pins the separate private store by its (st_dev, st_ino).
Persist the returned exact path and binding as the external validation pins.
"""

from ._export import validate_export
from ._flow import Applied, Attempt, Feedback, Receipt, Replay, Run, Snapshot, Verifier
from ._schema import VerificationError

__all__ = ("Applied", "Attempt", "Feedback", "Receipt", "Replay", "Run",
           "Snapshot", "Verifier", "VerificationError", "validate_export")
