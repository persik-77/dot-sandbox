#!/usr/bin/env python3
"""Publish reviewed Git bytes and serve one read-only local MCP snapshot."""
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT if ROOT != Path('/') else Path('/review-lib')))
import intelligence
import policy

OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")
COMPONENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")
BLOCKED = frozenset("""
    config configs configuration configurations settings dotenv env environment environments
    credential credentials secret secrets token tokens password passwords private vault auth
    key keys cert certs certificate certificates session sessions db database databases data
    runtime state cache caches __pycache__ log logs tmp temp build dist venv node_modules vendor
    local production prod setup conftest
""".split())
MAX_FILE, MAX_TOTAL, MAX_FILES = 512 * 1024, 16 * 1024 * 1024, 1000
MAX_REQUEST, MAX_MANIFEST = 64 * 1024, 512 * 1024
MAX_TREE = 8 * 1024 * 1024
FORMATS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SELF_CONTAINED = "2026-07-28"
META = "io.modelcontextprotocol/"
SERVER_INFO = {"name": "dot-local-review", "version": "0.3.0"}
INSTRUCTIONS = ("Review only. Inspect the approved snapshot, cite file and line evidence, "
                "and state what was not read or verified. Do not edit or execute source.")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def safe_path(name, *, source=False):
    if not isinstance(name, str) or not 1 <= len(name) <= 240:
        return False
    parts = name.split("/")
    if len(parts) > 24 or not all(COMPONENT.fullmatch(p) for p in parts):
        return False
    for part in parts:
        stem = part.lower().removesuffix(".py").strip("_")
        if not stem or BLOCKED.intersection(re.split(r"[._-]+", stem)):
            return False
    return not source or PurePosixPath(name).suffix in intelligence.LANG


def text_source(data):
    text = data.decode("utf-8")
    if any(ord(c) < 32 and c not in "\t\r\n" or 127 <= ord(c) <= 159 for c in text):
        raise ValueError("Binary control bytes are not allowed")
    return text


def load_profile(path):
    with open(path, "rb") as stream:
        raw = stream.read(16385)
    if len(raw) > 16384:
        raise ValueError("Profile exceeds 16 KiB")
    obj = json.loads(raw)
    if not isinstance(obj, dict) or set(obj) != {"repo", "store", "include", "approved_revision"}:
        raise ValueError("Profile must have repo, store, include and approved_revision")
    if any(not isinstance(obj[k], str) or not Path(obj[k]).is_absolute() for k in ("repo", "store")):
        raise ValueError("Use absolute repository and store paths")
    repo, store = (Path(obj[k]).resolve() for k in ("repo", "store"))
    if repo.is_relative_to(store) or store.is_relative_to(repo):
        raise ValueError("Use a separate snapshot store outside the repository")
    inc, approved = obj["include"], obj["approved_revision"]
    if not isinstance(inc, list) or not 1 <= len(inc) <= 64 or not all(map(safe_path, inc)):
        raise ValueError("Specify 1–64 explicit eligible paths; no project-root selection or globs")
    for name in inc:
        policy.scan(name.encode())
    if not isinstance(approved, str) or not OID.fullmatch(approved):
        raise ValueError("Set approved_revision to the full commit hash after reviewing its selected bytes")
    return repo, store, sorted(set(inc)), approved


def git(repo, *args, limit=4096):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="",
               GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0")
    cmd = ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(repo), *args]
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env) as process:
        data = process.stdout.read(limit + 1)
        if len(data) > limit:
            process.kill()
            raise ValueError("Git output exceeds snapshot limits")
        if process.wait():
            raise ValueError(f"Git {args[0]} failed")
    return data


def committed_sources(repo, revision, includes):
    tree = git(repo, "ls-tree", "-r", "-z", "-l", revision, "--", *includes, limit=MAX_TREE)
    files, total, found, skipped = {}, 0, set(), []
    for entry in tree.split(b"\0")[:-1]:
        fields, raw_name = entry.split(b"\t", 1)
        mode, kind, oid, size = fields.split()
        matched = {path for path in includes if raw_name == os.fsencode(path)
                   or raw_name.startswith(os.fsencode(path + "/"))}
        if not matched:
            continue
        found.update(matched)
        try:
            name = raw_name.decode("utf-8")
        except UnicodeDecodeError:
            skipped.append(("[non-UTF-8 path]", "invalid_path_encoding"))
            continue

        def omit(reason):
            shown = name
            try:
                policy.scan(raw_name)
                if any(ord(ch) < 32 or ord(ch) == 127 for ch in name) or len(name) > 240:
                    shown = "[redacted path]"
            except ValueError:
                shown = "[redacted path]"
            skipped.append((shown, reason))

        if mode == b"120000":
            omit("symlink")
        elif mode == b"160000" or kind == b"commit":
            omit("submodule")
        elif mode not in (b"100644", b"100755") or kind != b"blob":
            omit("not_a_regular_file")
        elif not safe_path(name):
            omit("excluded_or_invalid_path")
        elif not safe_path(name, source=True):
            omit("unsupported_source_extension")
        else:
            pass
        if mode not in (b"100644", b"100755") or kind != b"blob" or not safe_path(name, source=True):
            continue
        if int(size) > MAX_FILE:
            raise ValueError("Selected source exceeds the per-file limit")
        blob = git(repo, "cat-file", "blob", oid.decode("ascii"), limit=MAX_FILE)
        if len(blob) != int(size):
            raise ValueError("Git blob length mismatch")
        try:
            text_source(blob)
        except ValueError:
            omit("binary_or_invalid_utf8")
            continue
        policy.scan_file(name, blob)
        total += len(blob)
        if total > MAX_TOTAL or len(files) >= MAX_FILES:
            raise ValueError("Selected source exceeds the snapshot size or file-count limit")
        files[name] = blob
    missing = sorted(set(includes) - found)
    skipped_paths = [{"path": path, "reason": reason} for path, reason in sorted(set(skipped))]
    if not files:
        raise ValueError("No eligible committed source text files; " +
                         json.dumps({"missing": missing, "skipped": skipped_paths}))
    return files, missing, skipped_paths


def pointer(store):
    path = store / "current"
    with path.open("rb") as stream:
        value = stream.read(34)
    if not re.fullmatch(rb"[a-f0-9]{32}\n", value):
        raise ValueError("Invalid snapshot pointer")
    snap = store / value[:-1].decode("ascii")
    if snap.is_symlink() or not snap.is_dir():
        raise ValueError("Snapshot pointer does not name a snapshot directory")
    return snap


def check_store(store):
    info = store.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("The snapshot store must be owned by the operator and private (0700)")


def write_once(path, data, mode):
    with path.open("xb") as stream:
        os.fchmod(stream.fileno(), mode)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def update(config):
    repo, store, includes, approved = config
    if Path(os.fsdecode(git(repo, "rev-parse", "--show-toplevel").rstrip(b"\n"))) != repo:
        raise ValueError("repo must be the root of a Git working tree")
    store.mkdir(mode=0o700, exist_ok=True)
    check_store(store)
    with (store / ".publish.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        revision = git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
        if revision != approved:
            raise ValueError("HEAD differs from approved_revision; review the new committed source first")
        project = digest(os.fsencode(repo))
        try:
            old = pointer(store)
        except FileNotFoundError:
            old = None
        prior = None
        if old is not None:
            prior = json.loads(open_member(old, "manifest.json", MAX_MANIFEST))
            if prior.get("project") != project:
                raise ValueError("Store already belongs to a different project")
        files, missing, skipped = committed_sources(repo, revision, includes)
        if missing or skipped:
            print("Review exclusions: " + json.dumps({"missing": missing, "skipped": skipped}), file=sys.stderr)
        manifest = {"version": 1, "project": project, "revision": revision, "include": sorted(includes),
                    "missing": missing, "skipped": skipped,
                    "files": [{"path": name, "bytes": len(data), "sha256": digest(data)}
                              for name, data in sorted(files.items())]}
        manifest_bytes = (json.dumps(manifest, separators=(",", ":"), sort_keys=True) + "\n").encode()
        if len(manifest_bytes) > MAX_MANIFEST:
            raise ValueError("Snapshot manifest exceeds size limit")
        if prior == manifest:
            arm(old)  # Do not silently reuse a damaged snapshot.
            return revision, len(files)
        ident = uuid.uuid4().hex
        build = Path(tempfile.mkdtemp(prefix=".build-", dir=store))
        new_pointer = store / (".current-" + ident)
        try:
            for name, data in files.items():
                target = build / "files" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                write_once(target, data, 0o444)
            write_once(build / "manifest.json", manifest_bytes, 0o444)
            for directory, _, _ in os.walk(build, topdown=False):
                os.chmod(directory, 0o555)
            write_once(new_pointer, (ident + "\n").encode("ascii"), 0o600)
            build.rename(store / ident)
            os.replace(new_pointer, store / "current")
        finally:
            if build.exists():
                for directory, _, _ in os.walk(build, topdown=True):
                    os.chmod(directory, 0o700)
                shutil.rmtree(build)
            new_pointer.unlink(missing_ok=True)
        return revision, len(files)


def open_member(root, name, limit):
    """Descend through directory FDs: no symlinks or special files."""
    parts = name.split("/")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        leaf = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(leaf, "rb") as stream:
            meta = os.fstat(stream.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > limit:
                raise ValueError("Invalid snapshot member")
            data = stream.read(limit + 1)
            if len(data) > limit or len(data) != meta.st_size or os.fstat(leaf).st_ctime_ns != meta.st_ctime_ns:
                raise ValueError("Snapshot member exceeds size limit")
            return data
    finally:
        os.close(fd)


def selected_snapshot(config):
    repo, store, includes, approved = config
    check_store(store)
    snapshot = pointer(store)
    manifest = json.loads(open_member(snapshot, "manifest.json", MAX_MANIFEST))
    if not isinstance(manifest, dict) or manifest.get("project") != digest(os.fsencode(repo)):
        raise ValueError("Store already belongs to a different project")
    if manifest.get("revision") != approved or manifest.get("include") != sorted(includes):
        raise ValueError("Publish an approved snapshot for this exact revision and selection before serving")
    return snapshot


def snapshot_id(entries):
    return digest(json.dumps(entries, sort_keys=True, separators=(',', ':')).encode())


def arm(root):
    manifest = json.loads(open_member(root, "manifest.json", MAX_MANIFEST))
    if (manifest["version"] != 1 or not OID.fullmatch(manifest["revision"])
            or not 1 <= len(manifest["files"]) <= MAX_FILES):
        raise ValueError("Invalid snapshot manifest")
    if manifest.get('source') == 'selection071' and (
            snapshot_id(manifest['files']) != manifest['revision'] or
            manifest['include'] != [item['path'] for item in manifest['files']]):
        raise ValueError('Reviewed selection changed')
    files, total = {}, 0
    for entry in manifest["files"]:
        name = entry["path"]
        if not safe_path(name, source=True) or name in files:
            raise ValueError("Invalid snapshot path")
        data = open_member(root, "files/" + name, MAX_FILE)
        expected = entry["bytes"]
        if type(expected) is not int or len(data) != expected or digest(data) != entry["sha256"]:
            raise ValueError("Snapshot integrity check failed")
        total += len(data)
        if total > MAX_TOTAL:
            raise ValueError("Snapshot exceeds size limit")
        policy.scan_file(name, data)
        files[name] = text_source(data)
    return manifest["revision"], files

def schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


PATH = {"type": "string", "minLength": 1, "maxLength": 240}
OFFSET = {"type": "integer", "minimum": 0, "maximum": 1000000, "default": 0}
LIMIT = {"type": "integer", "minimum": 1, "maximum": 100, "default": 50}
TOOLS = [
    {"name": "read_file", "description": "Read up to 100 lines of a snapshot file.",
     "inputSchema": schema({"path": PATH,
                            "start_line": {"type": "integer", "minimum": 1,
                                           "maximum": MAX_FILE + 1, "default": 1},
                            "limit": LIMIT}, ["path"])},
    {"name": "list_dir", "description": "List immediate entries in an eligible snapshot directory.",
     "inputSchema": schema({"path": {**PATH, "default": "."}, "offset": OFFSET, "limit": LIMIT})},
    {"name": "search_text", "description": "Find a case-sensitive literal substring by line.",
     "inputSchema": schema({"query": {"type": "string", "minLength": 1, "maxLength": 200},
                            "path": {**PATH, "default": "."}, "offset": OFFSET, "limit": LIMIT},
                           ["query"])},
]
TOOLS += intelligence.specs(schema, PATH, LIMIT, OFFSET)
TOOL_SCHEMAS = {spec["name"]: spec["inputSchema"] for spec in TOOLS}
for spec in TOOLS:
    spec["annotations"] = {"readOnlyHint": True, "openWorldHint": False}


def arguments(name, given):
    spec = TOOL_SCHEMAS[name]["properties"]
    required = TOOL_SCHEMAS[name]["required"]
    if not isinstance(given, dict) or set(given) - spec.keys() or set(required) - given.keys():
        raise ValueError("Invalid tool arguments")
    result = {}
    for key, rule in spec.items():
        val = given[key] if key in given else rule.get("default")
        if rule["type"] == "integer":
            valid = type(val) is int and rule["minimum"] <= val <= rule["maximum"]
        else:
            valid = isinstance(val, str) and rule["minLength"] <= len(val) <= rule["maxLength"]
        if not valid:
            raise ValueError("Invalid tool arguments")
        result[key] = val
    return result


def page(entries, offset, limit):
    rows = entries[offset:offset + limit]
    return {"entries": rows, "next_offset": offset + len(rows) if offset + len(rows) < len(entries) else None}


def invoke(name, args, files):
    path = args["path"]
    if path != "." and not safe_path(path):
        raise ValueError("Path must be relative to the snapshot")
    limit = args["limit"]
    if name == "read_file":
        if path not in files:
            raise ValueError("File is not included in the snapshot")
        lines = files[path].splitlines(keepends=True)
        start = args["start_line"] - 1
        end, size = start, 0
        while end < min(start + limit, len(lines)):
            count = len(lines[end].encode("utf-8"))
            if size + count > 32768 and end > start:
                break
            end += 1
            size += count
        return {"path": path, "start_line": start + 1, "total_lines": len(lines),
                "content": "".join(lines[start:end]),
                "next_start_line": end + 1 if end < len(lines) else None}
    prefix = "" if path == "." else path + "/"
    names = [p for p in sorted(files) if p.startswith(prefix)]
    if not names and not (name == "search_text" and path in files):
        raise ValueError("Directory is not included in the snapshot")
    if name == "list_dir":
        children = {}
        for file in names:
            head, slash, _ = file[len(prefix):].partition("/")
            children[head] = "directory" if slash else "file"
        return page([{"name": key, "type": children[key]} for key in sorted(children)],
                    args["offset"], limit)
    query, offset = args["query"], args["offset"]
    if path in files:
        names = [path]
    rows = []
    skipped = 0
    for file in names:
        for index, line in enumerate(files[file].splitlines(keepends=True), 1):
            at = line.find(query)
            if at < 0:
                continue
            if skipped < offset:
                skipped += 1
                continue
            if len(rows) == limit:
                return {"matches": rows, "next_offset": offset + limit}
            start = max(0, at - 100)
            end = min(len(line), start + 320)
            rows.append({"path": file, "line": index, "text": line[start:end].rstrip("\r\n"),
                         "excerpt": start > 0 or end < len(line)})
    return {"matches": rows, "next_offset": None}


def send(message):
    wire = json.dumps({"jsonrpc": "2.0", **message}, separators=(",", ":")) + "\n"
    sys.stdout.write(wire)
    sys.stdout.flush()
    return len(wire.encode("utf-8"))


def fail(ident, code, message):
    send({"id": ident, "error": {"code": code, "message": message}})


def serve_mcp(snapshot):
    revision, files = arm(snapshot)
    index = intelligence.Index(files)
    initialized = ready = False

    def counted(message):
        index.wire_bytes += send(message)

    def rejected(ident, code, message):
        counted({"id": ident, "error": {"code": code, "message": message}})

    stream = sys.stdin.buffer
    while raw := stream.readline(MAX_REQUEST + 1):
        if len(raw) > MAX_REQUEST:
            while not raw.endswith(b"\n") and (raw := stream.readline(MAX_REQUEST + 1)):
                pass
            rejected(None, -32700, "Request too large")
            continue
        try:
            request = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            rejected(None, -32700, "Parse error")
            continue
        if not isinstance(request, dict):
            rejected(None, -32600, "Invalid Request")
            continue
        ident = request.get("id")
        method = request.get("method")
        notify = "id" not in request
        valid_id = type(ident) in (str, int)
        if request.get("jsonrpc") != "2.0" or not isinstance(method, str) or not (notify or valid_id):
            rejected(ident if valid_id else None, -32600, "Invalid Request")
            continue
        params = request.get("params", {})
        if notify:
            if initialized and method == "notifications/initialized" and isinstance(params, dict):
                ready = True
            continue
        if not isinstance(params, dict):
            rejected(ident, -32602, "Invalid params")
            continue
        meta = params.get("_meta")
        # Since 2026-07-28 a request carries its version and capabilities. There is no initialize.
        modern = isinstance(meta, dict) and META + "protocolVersion" in meta
        if modern:
            version = meta[META + "protocolVersion"]
            if not isinstance(version, str) or not isinstance(meta.get(META + "clientCapabilities"), dict):
                rejected(ident, -32602, "Invalid request metadata")
                continue
            if version != SELF_CONTAINED:
                counted({"id": ident, "error": {"code": -32022, "message": "Unsupported protocol version",
                         "data": {"supported": [SELF_CONTAINED], "requested": version[:32]}}})
                continue
        if modern and method == "server/discover":
            result = {"supportedVersions": [SELF_CONTAINED], "capabilities": {"tools": {}},
                      "instructions": INSTRUCTIONS}
        elif method == "initialize" and not modern:
            version = params.get("protocolVersion")
            client = params.get("clientInfo")
            # The tunnel may reuse this stdio process for discovery and a later client handshake.
            if (not isinstance(version, str) or
                    not isinstance(params.get("capabilities"), dict) or not isinstance(client, dict) or
                    not all(isinstance(client.get(key), str) for key in ("name", "version"))):
                rejected(ident, -32602, "Invalid initialize params")
                continue
            initialized = True
            result = {"protocolVersion": version if version in FORMATS else FORMATS[0],
                      "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": SERVER_INFO,
                      "instructions": INSTRUCTIONS}
        elif method == "ping" and not modern:
            result = {}
        elif method not in ("tools/list", "tools/call"):
            rejected(ident, -32601, "Method not found")
            continue
        elif not ready and not modern:
            rejected(ident, -32002, "Server not initialized")
            continue
        elif method == "tools/list":
            if params.get("cursor") is not None:
                rejected(ident, -32602, "Invalid cursor")
                continue
            result = {"tools": TOOLS}
        else:
            name = params.get("name")
            if not isinstance(name, str) or name not in TOOL_SCHEMAS:
                rejected(ident, -32602, "Unknown tool")
                continue
            try:
                args = arguments(name, params.get("arguments", {}))
            except ValueError as exc:
                rejected(ident, -32602, str(exc))
                continue
            try:
                payload = index.query(name, args) if name in intelligence.TOOLS else invoke(name, args, files)
                index.observed(name, payload)
                output = {"revision": revision, **payload}
                result = {"content": [{"type": "text", "text": json.dumps(output, ensure_ascii=True)}]}
            except ValueError as exc:
                result = {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
        if modern:
            result.update(resultType="complete", _meta={META + "serverInfo": SERVER_INFO})
            if method != "tools/call":
                result.update(ttlMs=0, cacheScope="private")
        counted({"id": ident, "result": result})


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--mcp":
        serve_mcp(Path(sys.argv[2]))
        return
    if sys.argv[1:] in (["--self-test"], ["--self-test-docker"]):
        self_test(container=sys.argv[1] == "--self-test-docker")
        return
    if len(sys.argv) != 3 or sys.argv[1] not in ("update", "serve"):
        raise ValueError("Usage: python3 -I -B review.py {update|serve} PROFILE")
    config = load_profile(sys.argv[2])
    if sys.argv[1] == "update":
        revision, count = update(config)
        print(f"Published {revision} ({count} source files)")
    else:
        snapshot = selected_snapshot(config)
        runner = Path(__file__).resolve().with_name("run.sh")
        os.execvp("sh", ["sh", str(runner), "--review-snapshot", str(snapshot)])

def self_test(*, container=False):
    """Exercise the host publisher and real stdio endpoint on disposable synthetic Git data."""
    with tempfile.TemporaryDirectory(prefix="dot-review-check-") as tmp:
        base = Path(tmp)
        repo, store, profile = (base / name for name in ("fixture", "store", "profile.json"))
        repo.mkdir()

        def run_git(*command):
            return subprocess.check_output(
                ["git", "-c", "user.name=Review Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "-C", str(repo), *command], text=True
            ).strip()

        def approve(rev, includes=None):
            profile.write_text(json.dumps({"repo": str(repo), "store": str(store),
                                          "include": includes or ["src", "tests"],
                                          "approved_revision": rev}))
            return load_profile(profile)

        cli = [sys.executable, "-I", "-B", str(Path(__file__).resolve())]
        run_git("init", "-q")
        src, tests = repo / "src", repo / "tests"
        src.mkdir()
        tests.mkdir()
        source = src / "value.py"
        source.write_text("answer = 'version-one'\n")
        (tests / "test_value.py").write_text("assert True\n")
        for bad in (".hidden.py", "settings.py", "api_keys.py", "runtime/state.py", "notes.txt"):
            denied = src / bad
            denied.parent.mkdir(exist_ok=True)
            denied.write_text("synthetic blocked marker\n")
        (src / "binary.py").write_bytes(b"\x00\xff")
        (src / "link.py").symlink_to("../outside.py")
        (repo / "outside.py").write_text("synthetic unselected marker\n")
        run_git("add", ".")
        run_git("commit", "-qm", "snapshot one")
        rev1 = run_git("rev-parse", "HEAD")
        # A Git link must not be dereferenced, even if its name looks like source.
        run_git("update-index", "--add", "--cacheinfo", f"160000,{rev1},src/submodule.py")
        run_git("commit", "-qm", "add synthetic gitlink")
        rev1 = run_git("rev-parse", "HEAD")
        approve(rev1)
        source.write_text("answer = 'dirty-tree'\n")
        (src / "untracked.py").write_text("synthetic untracked marker\n")
        first = subprocess.check_output([*cli, "update", str(profile)], text=True).strip()
        assert first == f"Published {rev1} (2 source files)"
        snap1 = pointer(store)
        assert selected_snapshot(load_profile(profile)) == snap1
        try:
            selected_snapshot((base / "other-project", store, ["src"], rev1))
        except ValueError:
            pass
        else:
            raise AssertionError("Profile for another repository selected the snapshot")
        revision, files = arm(snap1)
        assert revision == rev1 and set(files) == {"src/value.py", "tests/test_value.py"}
        assert files["src/value.py"] == "answer = 'version-one'\n"
        assert stat.S_IMODE((snap1 / "files/src/value.py").stat().st_mode) == 0o444
        print("PASS committed bytes and SHA-256 manifest; hidden/config/runtime/binary/symlink/gitlink/unselected/untracked excluded")

        def start(snap):
            argv = ["serve", str(profile)] if container else ["--mcp", str(snap)]
            return subprocess.Popen([*cli, *argv], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, text=True, encoding="utf-8")

        def request(proc, method, params=None, ident=17):
            message = {"jsonrpc": "2.0", "method": method, "params": params or {}}
            if ident is not None:
                message["id"] = ident
            print(json.dumps(message), file=proc.stdin, flush=True)
            if ident is not None:
                response = json.loads(proc.stdout.readline())
                assert response["id"] == ident and response["jsonrpc"] == "2.0"
                return response

        def init(proc):
            r = request(proc, "initialize", {"protocolVersion": FORMATS[0], "capabilities": {},
                                            "clientInfo": {"name": "self-test", "version": "1"}})
            assert r["result"]["protocolVersion"] == FORMATS[0]
            request(proc, "notifications/initialized", ident=None)

        def call(proc, name, args):
            return request(proc, "tools/call", {"name": name, "arguments": args})

        def result(response):
            return json.loads(response["result"]["content"][0]["text"])

        def content(proc):
            return result(call(proc, "read_file", {"path": "src/value.py"}))["content"]

        original = start(snap1)
        try:
            init(original)
            assert [x["name"] for x in request(original, "tools/list")["result"]["tools"]] == [
                "read_file", "list_dir", "search_text", *intelligence.TOOLS]
            assert result(call(original, "list_dir", {}))["entries"] == [
                {"name": "src", "type": "directory"}, {"name": "tests", "type": "directory"}]
            assert result(call(original, "search_text", {"query": "version-one"}))["matches"][0]["line"] == 1
            assert content(original) == "answer = 'version-one'\n"
            for name in ("apply_patch", "exec_command", "write_file", "network", "not_a_tool"):
                assert call(original, name, {})["error"]["code"] == -32602
            assert request(original, "resources/read")["error"]["code"] == -32601
            assert call(original, "list_dir", {"limit": True})["error"]["code"] == -32602
            for path in ("../outside.py", str(repo / "outside.py"), "outside.py", "src/link.py",
                         "src/.hidden.py", "src/submodule.py", "manifest.json", "src/untracked.py"):
                assert call(original, "read_file", {"path": path})["result"]["isError"]
            print("{", file=original.stdin, flush=True)
            assert json.loads(original.stdout.readline())["error"]["code"] == -32700
            print("PASS real stdio MCP list/read/search; write/exec/network/unknown and out-of-scope requests denied")

            source.write_text("answer = 'version-two'\n")
            run_git("add", "src/value.py")
            run_git("commit", "-qm", "snapshot two")
            rev2 = run_git("rev-parse", "HEAD")
            denied = subprocess.run([*cli, "update", str(profile)], capture_output=True, text=True)
            assert denied.returncode == 2 and "HEAD differs" in denied.stderr
            approve(rev2, ["absent"])
            denied = subprocess.run([*cli, "update", str(profile)], capture_output=True, text=True)
            assert denied.returncode == 2 and "No eligible" in denied.stderr and pointer(store) == snap1
            approve(rev2)
            subprocess.check_output([*cli, "update", str(profile)], text=True)
            snap2 = pointer(store)
            assert snap2 != snap1 and content(original) == "answer = 'version-one'\n"
            current = start(snap2)
            try:
                init(current)
                assert content(current) == "answer = 'version-two'\n"
            finally:
                current.stdin.close()
                assert current.wait(timeout=5) == 0
            print("PASS failed updates preserve current; live process stays pinned; restart sees new committed snapshot")
        finally:
            original.stdin.close()
            assert original.wait(timeout=5) == 0

        target = snap2 / "files/src/value.py"
        target.parent.chmod(0o755)
        target.unlink()
        target.symlink_to(source)
        argv = ["serve", str(profile)] if container else ["--mcp", str(snap2)]
        rejected = subprocess.run([*cli, *argv], input="", capture_output=True, text=True)
        assert rejected.returncode == 2 and not rejected.stdout
        print("PASS snapshot arming rejects a symlink substituted for a manifest member")
        for p in (snap1, snap2):
            for directory, _, _ in os.walk(p):
                os.chmod(directory, 0o700)


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        sys.exit(1)
    except (OSError, KeyError, TypeError, RecursionError, json.JSONDecodeError):
        print("Review failed: invalid or unavailable local profile, snapshot, or runner", file=sys.stderr)
        sys.exit(2)
    except ValueError as exc:
        print(f"Review failed: {exc}", file=sys.stderr)
        sys.exit(2)
