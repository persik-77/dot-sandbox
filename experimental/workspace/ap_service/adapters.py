"""Explicit bindings to approved companion packages; no import discovery or provider I/O."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

DecisionPort = Callable[[dict], dict]
RouteProof = Callable[[dict, dict, dict], bool]
FixProof = Callable[[dict, dict], bool]


@dataclass(frozen=True)
class PackageAdapters:
    """All callables must be pure, deterministic, and independently reviewed.

    route_proof(snapshot, core_intent, routed_intent) verifies the exact allowed
    slot and current binding; a recovery RESUME must use that exact proven slot.
    HANDOFF also requires checkpoint, diff, results,
    failures, and next action under the companion's reviewed schema.
    fix_proof(snapshot, intent) verifies a concrete requirement/defect, no
    uncertain retry, changed approach after two same failures, and <=3 fixes.
    No verifier or companion is inferred from keys in untrusted snapshots.
    """

    decide: DecisionPort | None = None
    assign: DecisionPort | None = None
    evaluate: DecisionPort | None = None
    route_proof: RouteProof | None = None
    fix_proof: FixProof | None = None

    @classmethod
    def from_packages(cls, *, ap_core=None, ap_routes=None, ap_accept=None,
                      route_proof: RouteProof | None = None,
                      fix_proof: FixProof | None = None) -> PackageAdapters:
        """Bind already-loaded package objects, only through the agreed names."""
        def entry(package, name):
            if package is None:
                return None
            value = getattr(package, name, None)
            if not callable(value):
                raise ValueError(f"missing companion API {name}")
            return value

        for proof in (route_proof, fix_proof):
            if proof is not None and not callable(proof):
                raise ValueError("invalid proof adapter")
        return cls(entry(ap_core, "decide"), entry(ap_routes, "assign"),
                   entry(ap_accept, "evaluate"), route_proof, fix_proof)
