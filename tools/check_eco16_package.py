r"""Read-only, offline comparison of v0.4.0 unsigned Core assets (Linux, Python 3.11+).

Only the exact release_pack wire format is in scope. Never import the checkout,
extract a ZIP, trust its own checksums as a reference, sign, or publish anything.
Supply the commit, full inventory SHA and mode-list SHA independently, all for
the SAME approved snapshot. Mode-list lines are '100755  dot\n' or '100644  ...\n',
one per Core member in ASCII filename order. INPUT.sha256 alone omits modes.
"""
import argparse
from binascii import crc32
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from struct import Struct


# Separate policy, not derived from candidate code, a glob or ZIP filenames.
CORE = tuple(sorted("""
.dockerignore Dockerfile LICENSE NOTICE requirements.lock requirements-test.lock
dot dot-sandbox install.sh run.sh remote/connect.py
profiles/manifest.json profiles/package.json examples/profile-smoke.py
examples/demo/README.md examples/demo/sums.py examples/demo/test_sums.py
examples/fullstack/api.py examples/fullstack/test_api.py
examples/fullstack/package.json examples/fullstack/index.html examples/fullstack/src/main.jsx
examples/react/package.json examples/react/index.html examples/react/src/main.jsx
build_env.py checkpoints.py cli040.py compare.py connect_guide.py core.py dashboard.py
dot.py environments.py handoff.py init_wizard.py integrations.py intelligence.py
lifecycle.py policy.py projects.py results.py review.py sessions.py setup_cli.py
smoke.py storage.py updater.py verify.py wire_meter.py
""".split()))
ARCHES = ("amd64", "arm64")
ZIPS = tuple(f"dot-sandbox-linux-{a}.zip" for a in ARCHES)
ASSETS = ("manifest.json", *ZIPS)
MAX_INPUT = 4 * 1024 * 1024
MAX_ZIP = 64 * 1024 * 1024
MAX_TEXT = 65536


class Refused(ValueError):
    """Fixed diagnostics only: never echo untrusted names, paths or file bytes."""


def need(ok, reason):
    if not ok:
        raise Refused(reason)


def digest(data):
    return sha256(data).hexdigest()


def inventory(raw, pin):
    need(type(pin) is str and type(raw) is bytes and 0 < len(raw) <= MAX_INPUT and
         raw.endswith(b"\n") and digest(raw) == pin, "INPUT_PIN")
    rows = {}
    for line in raw[:-1].split(b"\n"):
        hit = re.fullmatch(rb"([0-9a-f]{64})  ([a-zA-Z0-9._/-]+)", line)
        need(hit, "INPUT_RECORD")
        name = hit[2].decode("ascii")
        need(not {"", ".", ".."}.intersection(name.split("/")) and name not in rows
             and len(name) <= 4096 and name.count("/") < 64, "INPUT_PATH")
        rows[name] = hit[1].decode("ascii")
    # A file cannot also be a directory in a coherent checkout.
    for name in rows:
        parts = name.split("/")
        need(not any("/".join(parts[:i]) in rows for i in range(1, len(parts))),
             "INPUT_PATH")
    need(len(CORE) == len(set(CORE)) == 50 and "install.sh" in CORE and
         set(CORE).union({"release_pack.py"}) <= rows.keys(), "INPUT_INCOMPLETE")
    return rows


def projection(rows):
    # This is the *listed* root glob, not a claim about an unobserved worktree.
    roots = {n.partition("/")[0] for n in rows}
    root_py = {n for n in roots if n.endswith(".py")}
    expected = {n for n in CORE if "/" not in n and n.endswith(".py")} | {"release_pack.py"}
    extra = root_py - expected
    bound = {n: rows[n] for n in CORE if n != "install.sh"}
    return {
        "source_glob": "BLOCKED" if extra else "MATCH_LIST_ONLY",
        "source_members": len((set(bound) - expected) | root_py),
        "extra_root_python": len(extra),
        "rc_lifecycle_extra": "rc-lifecycle.py" in extra,
        "selector_members": len(bound),
        "selector_sha256": digest(json.dumps(bound, sort_keys=True).encode()),
    }


# ZIP_STORED, no ZIP64, encryption, descriptor, comments, prepended or extra data.
# Check the local and central records independently, without a general extractor.
LOCAL = Struct("<4s5H3I2H")
CENTRAL = Struct("<4s6H3I5H2I")
END = Struct("<4s4H2IH")
META = (20, 0, 0, 0, 33)  # version needed, flags, compression, time, 1980-01-01


def check_zip(raw, rows, mode_pin):
    buf = memoryview(raw)
    offset = 0

    def take(count):
        nonlocal offset
        start = offset
        offset += count
        need(offset <= len(buf), "ZIP_TRUNCATED")
        return buf[start:offset]

    records = []
    for name in CORE:
        start = offset
        key = name.encode("ascii")
        header = LOCAL.unpack(take(LOCAL.size))
        size = header[8]
        need(header[:6] == (b"PK\x03\x04", *META) and
             header[7:] == (size, size, len(key), 0) and take(len(key)) == key,
             "ZIP_LOCAL")
        payload = take(size)
        need(crc32(payload) == header[6], "ZIP_CRC")
        need(digest(payload) == rows[name], "MEMBER_SHA")
        records.append((key, header[6], size, start))

    directory = offset
    modes = bytearray()
    for key, crc, size, start in records:
        header = CENTRAL.unpack(take(CENTRAL.size))
        attrs = header[-2]
        need(attrs in (0o100644 << 16, 0o100755 << 16), "ZIP_MODE")
        need(header == (b"PK\x01\x02", 3 << 8 | 20, *META, crc, size, size,
                        len(key), 0, 0, 0, 0, attrs, start) and take(len(key)) == key,
             "ZIP_CENTRAL")
        modes.extend(b"%06o  %s\n" % (attrs >> 16, key))
    length = offset - directory
    need(END.unpack(take(END.size)) ==
         (b"PK\x05\x06", 0, 0, len(CORE), len(CORE), length, directory, 0)
         and offset == len(buf), "ZIP_END")
    need(digest(modes) == mode_pin, "MODE_PIN")


def assets(ci):
    return (*ASSETS, "SHA256SUMS") if ci else ASSETS


def check(payload, raw_input, *, input_pin, revision, mode_pin, ci=False):
    """Check immutable bytes. A match is not authentication or release acceptance."""
    rows = inventory(raw_input, input_pin)
    need(type(revision) is str and re.fullmatch("[0-9a-f]{40}", revision), "REVISION")
    need(type(mode_pin) is str and re.fullmatch("[0-9a-f]{64}", mode_pin), "MODE_PIN")
    need(type(ci) is bool and type(payload) is dict and
         set(payload) == set(assets(ci)), "ASSET_SET")
    for name, data in payload.items():
        limit = MAX_ZIP if name in ZIPS else MAX_TEXT
        need(type(data) is bytes and 0 < len(data) <= limit, "ASSET_SIZE")
    archive = payload[ZIPS[0]]
    need(archive == payload[ZIPS[1]], "ARCH_PAIR")
    sha = digest(archive)
    expected = dict(version="0.4.0", revision=revision, settings_schema=1,
                    sha256={a: sha for a in ARCHES})
    # Exact canonical bytes also reject duplicate keys, true, 1.0 and extra fields.
    need(payload["manifest.json"] == (json.dumps(expected, sort_keys=True) + "\n").encode(),
         "MANIFEST")
    if ci:
        sums = "".join(f"{digest(payload[n])}  {n}\n" for n in ASSETS)
        need(payload["SHA256SUMS"] == sums.encode("ascii"), "CI_SUMS")
    check_zip(archive, rows, mode_pin)
    return {
        **projection(rows), "artifact": "MATCH_UNSIGNED_ONLY", "members": len(CORE),
        "zip_sha256": sha, "manifest_sha256": digest(payload["manifest.json"]),
        "input_sha256": input_pin, "modes_sha256": mode_pin, "revision": revision,
        "layout": "ci" if ci else "build", "live_acceptance": "NOT_RUN",
    }


@contextmanager
def directory(path):
    # Pin each path component; do not follow a symlink even in the parent path.
    need(".." not in path.parts, "INDIRECT_PATH")
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open("/" if path.is_absolute() else ".", flags)
    try:
        for part in path.parts[int(path.is_absolute()):]:
            parent, fd = fd, os.open(part, flags, dir_fd=fd)
            os.close(parent)
        yield fd
    finally:
        os.close(fd)


def stamp(fd, name):
    s = os.stat(name, dir_fd=fd, follow_symlinks=False)
    need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, "NOT_SINGLE_REGULAR")
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def read(fd, name, limit):
    before = stamp(fd, name)
    need(0 < before[2] <= limit, "FILE_SIZE")
    child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(child, "rb") as stream:
        meta = os.fstat(child)
        need(stat.S_ISREG(meta.st_mode) and (meta.st_dev, meta.st_ino) == before[:2],
             "FILE_CHANGED")
        data = stream.read(before[2] + 1)
    need(len(data) == before[2] and before == stamp(fd, name), "FILE_CHANGED")
    return data


def from_disk(source, package, *, input_pin, revision, mode_pin, ci=False):
    """Only for externally frozen, separate inputs. No checkout traversal."""
    names = assets(ci)
    with directory(source.parent) as ref, directory(package) as out:
        def snapshot():
            need(set(os.listdir(out)) == set(names), "ASSET_SET")
            return stamp(ref, source.name), [stamp(out, n) for n in names]

        start = snapshot()
        raw = read(ref, source.name, MAX_INPUT)
        need(digest(raw) == input_pin, "INPUT_PIN")
        files = {n: read(out, n, MAX_ZIP if n in ZIPS else MAX_TEXT) for n in names}
        result = check(files, raw, input_pin=input_pin, revision=revision,
                       mode_pin=mode_pin, ci=ci)
        need(snapshot() == start, "INPUT_CHANGED")
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("source", type=Path, help="external full INPUT.sha256")
    parser.add_argument("package", type=Path, help="frozen unsigned output directory")
    for flag in ("input-pin", "revision", "mode-pin"):
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--ci", action="store_true", help="require CI's exact SHA256SUMS")
    try:
        result = from_disk(**vars(parser.parse_args()))
    except (Refused, OSError) as exc:
        reason = str(exc) if isinstance(exc, Refused) else "INPUT_IO"
        print(json.dumps({"artifact": "BLOCKED", "reason": reason, "live_acceptance": "NOT_RUN"}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 1 if result["source_glob"] == "BLOCKED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
