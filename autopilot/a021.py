"""Parse plain user goals into inert planning data, without reading files.

This is a small line grammar, not a natural-language policy engine. Keep the
whole text when planning: extracted phrases are hints, not an exhaustive list
of restrictions. Never interpret any field as a grant, check command, route,
approval or state transition. The coordinator still enforces policy and may
request further clarification even after a successful parse.
"""

from dataclasses import dataclass, field
import re
import unicodedata

from autopilot.a009 import ContractError, PolicyError, State, digest


__all__ = ("GoalError", "GoalRefused", "ParsedGoal", "parse_goal")

_MAX_BYTES = 16_384
_HEADER = re.compile(
    r"(?:(?P<goal>goal|objective|цель)|"
    r"(?P<constraint>constraints?|ограничени[ея])|"
    r"(?P<acceptance>acceptance(?: criteria| criterion)?|критери[ий] при[её]мки))\s*:",
    re.IGNORECASE,
)
# Extract a trailing restriction only at a clause boundary. In particular,
# "не работает вход" is a problem description, not a negative imperative.
_RESTRICTION = re.compile(
    r"(?:^|[,;]\s*|(?<=[.!?])\s+)"
    r"(?P<start>do not|don['’]t|never|without|без|"
    r"не (?:(?:из)?меня(?:й|я|ть)|трога(?:й|я|ть)|удаля(?:й|я|ть)))\s+",
    re.IGNORECASE,
)
_VAGUE = frozenset({
    "tbd", "todo", "fix", "fix it", "fix this", "do it", "make it better",
    "исправь", "исправь это", "почини", "почини это", "сделай", "сделай лучше",
})
_BIDI_CONTROLS = frozenset({"RLE", "LRE", "RLO", "LRO", "PDF", "RLI", "LRI", "FSI", "PDI"})


class GoalError(ContractError):
    """The input is not plain, nonblank UTF-8 text or the byte limit is invalid."""


class GoalRefused(PolicyError):
    """The raw goal exceeds the allowed size or contains unsafe controls."""


@dataclass(frozen=True, slots=True)
class ParsedGoal:
    """Immutable output of parse_goal; the untrusted content is omitted from repr.

    text retains the whole normalized request; objective is the goal section.
    Constraints and acceptance criteria are ordered phrases, not permissions
    or verified outcomes. A non-None question blocks planning.
    """

    text: str = field(repr=False)
    objective: str = field(repr=False)
    constraints: tuple[str, ...] = field(repr=False)
    acceptance_criteria: tuple[str, ...] = field(repr=False)
    question: str | None

    @property
    def next_state(self) -> State:
        """Suggest a target from ANALYZING; do not change any task state."""
        return State.NEEDS_INPUT if self.question is not None else State.PLANNING

    @property
    def goal_digest(self) -> str:
        """A009 digest of the complete normalized text, not a task or retry ID."""
        return digest(self.text)


def _normalize(text: str, max_bytes: int) -> str:
    if type(text) is not str:
        raise GoalError("Goal must be a plain string")
    if type(max_bytes) is not int or not 1 <= max_bytes <= _MAX_BYTES:
        raise GoalError("Goal byte limit must be an integer from 1 to 16384")
    # Check before trimming, and bound the allocation made by encode().
    if len(text) > max_bytes:
        raise GoalRefused("Goal exceeds the UTF-8 byte limit")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise GoalError("Goal must be valid UTF-8 text") from None
    if size > max_bytes:
        raise GoalRefused("Goal exceeds the UTF-8 byte limit")
    for char in text:
        if (unicodedata.category(char) == "Cc" and char not in "\t\r\n"
                or unicodedata.bidirectional(char) in _BIDI_CONTROLS):
            raise GoalRefused("Goal contains an unsafe control character")
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise GoalError("Goal cannot be blank")
    return text


def _unclear(value: str) -> bool:
    phrase = " ".join(value.casefold().split()).strip(" .!?…")
    return not any(c.isalnum() for c in phrase) or phrase in _VAGUE


def parse_goal(text: str, *, max_bytes: int = _MAX_BYTES) -> ParsedGoal:
    """Analyze a caller-supplied goal. No file, shell or configuration expansion.

    Input is an exact str, capped before normalization at 16 KiB UTF-8; callers
    may lower the cap. Normalize CRLF/CR to LF and strip outer whitespace only.
    Plain prose is a goal. Optional English or Russian line headers ending in
    ':' select Goal, Constraints or Acceptance criteria until the next header.
    Ignore blank lines and simple bullets in extracted fields only. Keep order
    and repetitions. Recognize common negative clauses in free-form goals.

    Malformed or blank input raises GoalError; unsafe controls or excess size
    raise GoalRefused. Missing, placeholder or competing goals and incomplete
    sections produce NEEDS_INPUT with a concrete question instead of a guess.
    PLANNING never means the goal is approved or safe to execute.
    """
    text = _normalize(text, max_bytes)
    objectives: list[str] = []
    constraints: list[str] = []
    criteria: list[str] = []
    section = "goal"
    pending = None
    missing = None
    multiple = False
    seen_goal = False

    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            continue
        if line.startswith(("- ", "* ", "• ")):
            line = line[2:].strip()
        match = _HEADER.match(line)
        if match:
            missing = missing or pending
            section = match.lastgroup
            pending = section
            if section == "goal":
                multiple = multiple or seen_goal or bool(objectives)
                seen_goal = True
            line = line[match.end():].strip()
            if not line:
                continue
        pending = None
        if section == "constraint":
            constraints.append(line)
        elif section == "acceptance":
            criteria.append(line)
        else:
            restriction = _RESTRICTION.search(line)
            if restriction:
                constraints.append(line[restriction.start("start"):])
                line = line[:restriction.start()].rstrip()
            if line:
                objectives.append(line)

    objective = "\n".join(objectives)
    missing = missing or pending
    question = None
    if multiple:
        question = "Which single goal should be planned first?"
    elif missing == "goal" or _unclear(objective):
        question = "Which component or behavior should change, and what is the desired result?"
    elif missing == "constraint" or any(_unclear(item) for item in constraints):
        question = "What restrictions must the plan respect?"
    elif missing == "acceptance" or any(_unclear(item) for item in criteria):
        question = "What observable result would show that the goal is met?"

    return ParsedGoal(text, objective, tuple(constraints), tuple(criteria), question)
