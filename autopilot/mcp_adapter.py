"""A037: scoped tools on an existing, initialized Dot Sandbox MCP session.

The caller supplies the bounded, ID-correlating client and a trusted coordinator.
This is not another transport. No shell, Dot messaging, discovery of endpoints,
or authority derived from file contents, tool descriptions or model output.
"""

from dataclasses import dataclass, field
import json
import re
from threading import Lock
from typing import Protocol

from autopilot.contracts import ConflictError, ContractError, PolicyError, canonical_json, digest
from autopilot.access_rules import authorize
from autopilot.workspace_tree import Workspace, prepare_workspace
from policy import patch_scan, scan

__all__ = (
    "MCPAdapter", "MCPClient", "MCPGuard", "MCPIntent", "MCPReceipt",
    "MCPError", "MCPDenied", "MCPConflict", "MCPUncertain", "MCPTimeout",
)


class MCPError(ContractError):
    """Invalid local request or incompatible contract."""


class MCPDenied(MCPError, PolicyError):
    """No positive permission or an explicit tool refusal."""


class MCPConflict(MCPError, ConflictError):
    """A reserved action or busy session cannot be reused."""


class MCPUncertain(MCPError):
    """Stop, reconcile the original intent, or request input. Never auto-retry."""


class MCPTimeout(MCPUncertain):
    """A timed out operation has no reliable receipt."""


class MCPClient(Protocol):
    """Existing smoke.Protocol.send shape; return result, not a JSON-RPC envelope."""

    def send(self, method: str, params: dict) -> dict: ...


@dataclass(frozen=True, slots=True)
class MCPIntent:
    attempt_id: str
    workspace_id: str
    action: str
    tool: str
    path: str | None = field(repr=False)
    input_digest: str
    request_bytes: int


class MCPGuard(Protocol):
    """Trusted, live policy and journal boundary, never supplied by the agent.

    Before *each* call check the exact session, isolated no-link workspace,
    stage, ownership, permissions and budgets (including transport deadlines).
    Only return a fresh A016 (request_id, True) after committing its intent.
    Refuse unresolved writes even under a different action ID or after restart.
    Return exactly True after committing a matching acknowledgement.
    """

    def reserve(self, client: MCPClient, intent: MCPIntent) -> tuple[str, bool]: ...

    def acknowledge(self, intent: MCPIntent, request_id: str, result_digest: str,
                    response_bytes: int) -> bool: ...


@dataclass(frozen=True, slots=True)
class MCPReceipt:
    request_id: str
    input_digest: str
    result_digest: str
    tools: tuple[str, ...] = ()
    content: str | None = field(default=None, repr=False)


def _identifier(value: object) -> bool:
    return type(value) is str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}", value) is not None


def _unique(items: list) -> dict:
    obj = dict(items)
    if len(obj) != len(items):
        raise MCPError("Duplicate MCP field")
    return obj


def _capabilities(result: dict, writable: bool) -> dict[str, str]:
    # Only the required string argument of a known tool can enter a request.
    tools = result.get("tools")
    if type(tools) is not list or result.get("nextCursor") is not None:
        raise MCPError("Incomplete MCP discovery")
    known = {}
    seen = set()
    for entry in tools:
        name = entry.get("name") if type(entry) is dict else None
        if type(name) is not str or not name or name in seen:
            raise MCPError("Ambiguous MCP discovery")
        seen.add(name)
        if name != "read_file" and not (writable and name == "apply_patch"):
            continue
        schema = entry.get("inputSchema")
        if type(schema) is not dict or schema.get("type") != "object":
            raise MCPError("Invalid MCP input schema")
        args, properties = schema.get("required"), schema.get("properties")
        if (type(args) is not list or len(args) != 1 or not _identifier(args[0])
                or type(properties) is not dict or type(properties.get(args[0])) is not dict
                or properties[args[0]].get("type") != "string"
                or (name == "read_file" and args[0] != "path")):
            raise MCPError("Unsupported MCP input schema")
        known[name] = args[0]
    if "read_file" not in known:
        raise MCPError("MCP read_file unavailable")
    return known


def _read(result: dict, path: str, commit: str) -> str:
    if "structuredContent" in result:
        body = result["structuredContent"]
        if type(body) is not dict or body.get("ok") is not True:
            raise MCPError("Missing Core read confirmation")
    else:
        # The existing review server emits one JSON-encoded text block.
        blocks = result.get("content")
        if (type(blocks) is not list or len(blocks) != 1 or type(blocks[0]) is not dict
                or blocks[0].get("type") != "text" or type(blocks[0].get("text")) is not str):
            raise MCPError("Missing MCP read result")
        body = json.loads(blocks[0]["text"], object_pairs_hook=_unique)
        canonical_json(body)
        if type(body) is not dict or body.get("revision") != commit:
            raise MCPError("Unbound Review snapshot")
    if (body.get("ok", True) is not True or "error" in body
            or body.get("isError", False) is not False
            or body.get("path") != path or type(body.get("content")) is not str
            or body.get("truncated", False) is not False or body.get("next_start_line") is not None
            or type(body.get("start_line", 1)) is not int or body.get("start_line", 1) != 1):
        raise MCPError("Mismatched or partial MCP read")
    scan(body["content"].encode("utf-8"))
    return body["content"]


def _patch(path: str, before: str, after: str) -> str:
    # Construct one Update File hunk, never forward a caller's patch envelope.
    for block in (before, after):
        if (type(block) is not str or not block or block.endswith("\n")
                or any(c in block for c in "\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")):
            raise MCPError("Expected LF-delimited, nonempty lines without a final newline")
    if before == after or not before.strip():
        raise MCPError("Expected a concrete change")
    removed = "\n".join("-" + line for line in before.split("\n"))
    added = "\n".join("+" + line for line in after.split("\n"))
    patch = f"*** Begin Patch\n*** Update File: {path}\n@@\n{removed}\n{added}\n*** End Patch\n"
    try:
        patch_scan(patch.encode("utf-8"))
    except ValueError:
        raise MCPDenied("Patch refused by Core preflight") from None
    return patch


def _patched(result: dict, path: str) -> None:
    body = result.get("structuredContent")
    if (type(body) is not dict or body.get("ok") is not True or "error" in body
            or body.get("clean", True) is not True or body.get("isError", False) is not False
            or any(body.get(k, False) is not False for k in
                   ("already_applied", "dry_run", "idempotent_replay"))):
        raise MCPError("Missing patch confirmation")
    files = body.get("affected_files")
    if (type(files) is not list or len(files) != 1 or type(files[0]) is not dict
            or files[0].get("path") != path or files[0].get("old_path") is not None
            or files[0].get("operation") not in ("edit", "update")
            or files[0].get("match_quality") != "exact"):
        raise MCPError("Ambiguous patch confirmation")


class MCPAdapter:
    """One trusted A032 preparation, exact stage paths and JSON A018 policy.

    Discover first. Patches are off by default. Every action_id must be stable
    across retries; use a different ID for each distinct logical operation.
    max_bytes bounds canonical payloads, not total transport use. The injected
    session/guard enforce wire limits and deadlines before and during I/O.
    """

    def __init__(self, client: MCPClient, *, guard: MCPGuard, workspace: Workspace,
                 policy: dict, allowed_paths: list | tuple, max_bytes: int,
                 allow_patch: bool = False):
        if (type(allow_patch) is not bool or type(max_bytes) is not int
                or not 1 <= max_bytes <= (64 << 20)):
            raise MCPError("Invalid MCP limits or write switch")
        try:
            if not all(map(callable, (client.send, guard.reserve, guard.acknowledge))):
                raise ValueError
        except Exception:
            raise MCPDenied("A bound MCP client and coordinator are required") from None
        try:
            if type(workspace) is not Workspace or type(policy) is not dict:
                raise ValueError
            rules = json.loads(canonical_json(policy))
            # Reuse A032's path, protected-file, manifest and policy binding checks.
            pinned = prepare_workspace(
                task_id=workspace.task_id, stage_id=workspace.stage_id,
                attempt_id=workspace.attempt_id, source_commit=workspace.source_commit,
                expected_commit=workspace.source_commit, blobs=workspace.blobs,
                baseline_files=workspace.manifest()["baseline_files"], policy=rules,
                workspace_bytes=workspace.workspace_bytes, editable=workspace.editable,
                creatable=workspace.creatable, expected_workspace_id=workspace.workspace_id,
            )
            if (type(allowed_paths) not in (list, tuple) or not allowed_paths
                    or any(type(p) is not str or set("*?[]").intersection(p)
                           for p in allowed_paths)):
                raise ValueError
            paths = frozenset(allowed_paths)
            if (len(paths) != len(allowed_paths) or paths.difference(pinned.files, pinned.creatable)
                    or not paths.intersection(pinned.files)):
                raise ValueError
        except Exception:
            raise MCPDenied("Invalid MCP workspace, stage scope or policy binding") from None
        self._client, self._guard = client, guard
        self._attempt, self._workspace = pinned.attempt_id, pinned.workspace_id
        self._commit = pinned.source_commit
        self._policy, self._limit = rules, max_bytes
        self._reads = paths.intersection(pinned.files)
        self._edits = paths.intersection(pinned.editable) if allow_patch else frozenset()
        self._tools: dict[str, str] = {}
        self._actions: set[str] = set()
        self._requests: set[str] = set()
        self._lock = Lock()
        self._uncertain = False

    def discover(self, action_id: str) -> MCPReceipt:
        return self._run(action_id, "tools/list")

    def read_file(self, action_id: str, path: str) -> MCPReceipt:
        return self._run(action_id, "read_file", path)

    def apply_patch(self, action_id: str, path: str, *, before: str, after: str) -> MCPReceipt:
        """Replace one contiguous block; supply LF text without the final LF."""
        return self._run(action_id, "apply_patch", path, before, after)

    def _request(self, tool, path, before, after):
        if tool == "tools/list":
            return "tools/list", {}
        if tool not in ("read_file", "apply_patch") or tool not in self._tools:
            raise MCPDenied("MCP capability not enabled or not discovered")
        if type(path) is not str or path not in self._reads:
            raise MCPDenied("Path outside the readable stage scope")
        try:
            authorize("read", path, self._policy)
            if tool == "apply_patch":
                if path not in self._edits:
                    raise PolicyError
                authorize("edit", path, self._policy)
        except PolicyError:
            raise MCPDenied("MCP operation not authorized") from None
        if tool == "apply_patch" and (type(before) is not str or type(after) is not str
                                      or len(before) + len(after) > self._limit):
            raise MCPDenied("Expected bounded patch text")
        value = path if tool == "read_file" else _patch(path, before, after)
        return "tools/call", {"name": tool, "arguments": {self._tools[tool]: value}}

    def _reserve(self, intent: MCPIntent) -> str:
        try:
            grant = self._guard.reserve(self._client, intent)
        except ConflictError:
            raise MCPConflict("Conflicting MCP reservation") from None
        except TimeoutError:
            self._uncertain = True
            raise MCPTimeout("MCP reservation timed out; reconcile first") from None
        except Exception:
            raise MCPDenied("MCP authorization refused or unavailable") from None
        if (type(grant) is not tuple or len(grant) != 2 or not _identifier(grant[0])
                or type(grant[1]) is not bool):
            raise MCPDenied("Missing committed MCP permission")
        key, fresh = grant
        if not fresh or key in self._requests:
            raise MCPConflict("MCP request already reserved")
        self._actions.add(intent.action)
        self._requests.add(key)
        return key

    def _run(self, action_id, tool, path=None, before=None, after=None):
        if not _identifier(action_id):
            raise MCPError("Invalid MCP action ID")
        if not self._lock.acquire(blocking=False):
            raise MCPConflict("MCP session already busy")
        try:
            if self._uncertain:
                raise MCPUncertain("MCP session requires reconciliation")
            action = "mcp." + action_id
            if action in self._actions:
                raise MCPConflict("MCP action already used")
            method, params = self._request(tool, path, before, after)
            payload = {"method": method, "params": params}
            size = len(canonical_json(payload).encode("utf-8"))
            if size > self._limit:
                raise MCPDenied("MCP request exceeds the byte limit")
            fingerprint = digest({"workspace_id": self._workspace, "action": action, **payload})
            intent = MCPIntent(self._attempt, self._workspace, action, tool, path, fingerprint, size)
            key = self._reserve(intent)
            # Even a disconnect or interruption leaves the adapter closed.
            self._uncertain = True
            try:
                raw = self._client.send(method, params)
                wire = canonical_json(raw)
                count = len(wire.encode("utf-8"))
                if count > self._limit:
                    raise MCPError("Oversized MCP response")
                result = json.loads(wire)
                if (type(result) is not dict or "error" in result or "result" in result
                        or "jsonrpc" in result or result.get("ok", True) is not True):
                    raise MCPError("Invalid MCP response")
                if result.get("isError", False) is not False:
                    raise PermissionError
                content, capabilities = None, {}
                if tool == "tools/list":
                    capabilities = _capabilities(result, bool(self._edits))
                elif tool == "read_file":
                    content = _read(result, path, self._commit)
                else:
                    _patched(result, path)
                proof = digest({"request_id": key, "input_digest": fingerprint, "result": result})
                if self._guard.acknowledge(intent, key, proof, count) is not True:
                    raise MCPError("Missing MCP acknowledgement")
            except TimeoutError:
                raise MCPTimeout("MCP timed out; reconcile the original request") from None
            except PermissionError:
                if tool != "apply_patch":
                    raise MCPDenied("MCP request refused") from None
                raise MCPUncertain("Patch refused; reconcile before another write") from None
            except Exception:
                raise MCPUncertain("Unconfirmed MCP outcome; reconcile before reuse") from None
            if capabilities:
                self._tools = capabilities
            self._uncertain = False
            return MCPReceipt(key, fingerprint, proof, tuple(sorted(capabilities)), content)
        finally:
            self._lock.release()
