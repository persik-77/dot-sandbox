"""Verify an operator-pinned signing key before activating a versioned zip."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import stat
import subprocess as sp
import sys
import tempfile
import urllib.request
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from core import ARCHES, RECIPE_FILES, atomic_json, bounded_read, locked, private, state_root

BASE = "https://api.github.com/repos/persik-77/dot-sandbox/releases/latest"
LIMIT = 64*1024*1024
SELECTOR_LIMIT = 4096


def member(raw):
    path = PurePosixPath(raw)
    if (path.is_absolute() or str(path)!=raw or ".." in path.parts or not path.parts
            or "\\" in raw or not raw.isprintable()):
        raise ValueError("Invalid archive member")
    return path


def core_files():
    # Keep the 0.7.0 launcher's fixed digest for updates AND recovery. Consent
    # and task handlers live in connect_guide and integrations, not sidecars.
    required = set(RECIPE_FILES) | {'dot','dot-sandbox','run.sh','remote/connect.py','examples/demo/sums.py',
                             'examples/demo/test_sums.py','examples/demo/README.md'}
    required.update(n+'.py' for n in ('build_env checkpoints cli compare connect_guide core dashboard '
        'dot environments handoff init_wizard integrations intelligence lifecycle policy projects results '
        'review sessions setup_cli smoke storage updater verify wire_meter').split())
    return required


def validate_tree(dest):
    if not dest.is_absolute() or dest.resolve()!=dest:
        raise ValueError('Unsafe installation path')
    hashes={}
    if os.path.lexists(dest/'cli.py') and os.path.lexists(dest/'cli040.py'):
        raise ValueError('Ambiguous CLI layout')
    for n in sorted(core_files()):
        if n=='cli.py' and not os.path.lexists(dest/n):
            n='cli040.py'  # Older installed Core layout and signed update archives.
        path=dest/n
        if not path.is_file() or path.resolve()!=path:
            raise ValueError('Incomplete installation: '+n)
        data=bounded_read(path,LIMIT)
        if n.endswith('.py'):
            compile(data,n,'exec')
        if n == "profiles/manifest.json":
            json_object(data)
        hashes[n]=hashlib.sha256(data).hexdigest()
    return hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest()


def json_object(raw):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("Repeated metadata field")
            obj[key] = value
        return obj

    def reject_constant(_):
        raise ValueError("Invalid metadata number")

    try:
        result = json.loads(raw, object_pairs_hook=unique, parse_constant=reject_constant)
    except RecursionError:
        raise ValueError("Excessively nested metadata") from None
    if type(result) is not dict:
        raise ValueError("Expected a metadata object")
    return result


def digest_string(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def validate_selector(choice):
    # A missing selector is the only hashless bootstrap. Never silently treat
    # a partially written or hand-edited selector as a trusted installation.
    fields = {"current", "previous"}
    invalid = "Invalid installation selector"
    if (choice.keys() != fields | {"hashes"} or type(choice["hashes"]) is not dict
            or choice["hashes"].keys() != fields or choice["current"] == choice["previous"]):
        raise ValueError(invalid)
    for field in fields:
        path = choice[field]
        if (type(path) is not str or not path.isprintable() or not path.startswith("/")
                or any(part in ("", ".", "..") for part in path.split("/")[1:])
                or not digest_string(choice["hashes"][field])):
            raise ValueError(invalid)
    return choice


def activate(root,current,previous,*,hashes=None):
    choice = dict(current=current,previous=previous,hashes=hashes)
    if hashes is not None:
        validate_selector(choice)
    # The v0.4.0 launcher must be able to read and roll back this selector.
    # Match core.atomic_json's exact serialization, including the final LF.
    encoded = (json.dumps(choice,sort_keys=True,indent=2,allow_nan=False)+"\n").encode()
    if len(encoded)>SELECTOR_LIMIT:
        raise ValueError("Installation selector exceeds the v0.4.0 size limit")
    atomic_json(root/"active.json",choice)


def checked(selection,field):
    dest=Path(selection[field])
    if validate_tree(dest)!=selection['hashes'][field]:
        raise ValueError('Installation has changed; refusing activation')
    return dest


def selected(root):
    try:
        raw = bounded_read(root/"active.json",SELECTOR_LIMIT,owner=os.getuid(),private_file=True)
    except FileNotFoundError:
        return dict(current=str(Path(__file__).resolve().parent),previous=None)
    return validate_selector(json_object(raw))


def extract(data,dest):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if len(archive.infolist())>2000 or sum(i.file_size for i in archive.infolist())>LIMIT:
            raise ValueError("Release too large")
        # A ZIP may not add an unbound Python package that shadows a hashed
        # Core module. The packer ships install.sh; older source-based archives
        # can contain release_pack.py instead. Neither is imported by the CLI.
        allowed = core_files() | {"install.sh", "release_pack.py"}
        if 'cli040.py' in archive.namelist():
            allowed.remove('cli.py')
            allowed.add('cli040.py')
        directories = {p for name in allowed for p in PurePosixPath(name).parents}
        seen = set()
        files = []
        for info in archive.infolist():
            if info.orig_filename != info.filename or info.flag_bits & 1:
                raise ValueError("Ambiguous or encrypted release entry")
            rel = member(info.filename.removesuffix("/"))
            if rel in seen:
                raise ValueError("Duplicate release entry")
            seen.add(rel)
            kind = stat.S_IFMT(info.external_attr >> 16)
            if info.is_dir():
                if kind not in (0, stat.S_IFDIR) or info.file_size or rel not in directories:
                    raise ValueError("Invalid release directory")
                continue
            if kind not in (0, stat.S_IFREG) or str(rel) not in allowed:
                raise ValueError("Unexpected release entry")
            files.append((info, rel))
        for info, rel in files:
            path = dest/rel
            path.parent.mkdir(parents=True,exist_ok=True)
            with path.open("xb") as out:
                out.write(archive.read(info))
            if info.external_attr>>16 & 0o111:
                path.chmod(0o700)


class HTTPS(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,url):
        if not url.startswith("https://"):
            raise ValueError("Insecure redirect")
        return super().redirect_request(req,fp,code,msg,headers,url)


def get(url,limit):
    with urllib.request.build_opener(urllib.request.ProxyHandler({}),HTTPS()).open(url,timeout=30) as reply:
        data = reply.read(limit+1)
        if len(data)>limit:
            raise ValueError("Download too large")
        return data


def package(a,root):
    arch = ARCHES[platform.machine()]
    if a.from_dir:
        def read(n,limit):
            return bounded_read(a.from_dir/n,limit)
    else:
        if not a.online:
            raise ValueError("Choose --from-dir or explicitly enable --online")
        tag = json_object(get(BASE,1048576))["tag_name"]
        if not re.fullmatch(r"v\d+\.\d+\.\d+",tag):
            raise ValueError("Unexpected release tag")
        def read(n,limit):
            return get("https://github.com/persik-77/dot-sandbox/releases/download/"+tag+"/"+n,limit)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        path = Path(tmp)
        for f in ("manifest.json","manifest.sig"):
            (path/f).write_bytes(read(f,65536))
        (path/"public.pem").write_bytes(bounded_read(a.key,16384))
        sp.run(["openssl","dgst","-sha256","-verify",str(path/"public.pem"),"-signature",
                str(path/"manifest.sig"),str(path/"manifest.json")],check=True,capture_output=True,timeout=10)
        m = json_object((path/"manifest.json").read_bytes())
        version = m.get("version")
        if (type(version) is not str or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",version)
                or type(m.get("settings_schema")) is not int or m["settings_schema"] != 1
                or type(m.get("sha256")) is not dict or not digest_string(m["sha256"].get(arch))
                or not a.from_dir and tag!="v"+version):
            raise ValueError("Incompatible release metadata")
        print("Signed release",version,arch)
        data = read("dot-sandbox-linux-"+arch+".zip",LIMIT)
        digest = hashlib.sha256(data).hexdigest()
        if digest!=m["sha256"][arch]:
            raise ValueError("Release digest mismatch")
        old=selected(root)
        previous=Path(old['current'])
        if 'hashes' in old:
            checked(old,'current')
            previous_digest=old['hashes']['current']
        else:
            previous_digest=validate_tree(previous)
        # A fresh immutable directory needs no directory rename. Publish only
        # the small selector, atomically, after all compatibility checks.
        dest = Path(tempfile.mkdtemp(prefix="v"+version+"-"+digest[:16]+"-",dir=root if a.apply else path))
        try:
            extract(data,dest)
            tree=validate_tree(dest)
            for f in dest.rglob("*.py"):
                compile(f.read_bytes(),str(f),"exec")
            # Never re-pin a changed rollback target, even on first activation.
            if (validate_tree(previous) != previous_digest or validate_tree(dest) != tree
                    or selected(root) != old):
                raise ValueError('Installation has changed; refusing activation')
        except BaseException:
            shutil.rmtree(dest)
            raise
        if a.apply:
            activate(root,str(dest),str(previous),hashes=dict(current=tree,previous=previous_digest))


def main(op,argv):
    p = argparse.ArgumentParser(prog="dot "+op,allow_abbrev=False)
    p.add_argument("--apply",action="store_true")
    if op=="update":
        p.add_argument("--key",required=True,type=Path)
        source = p.add_mutually_exclusive_group(required=True)
        source.add_argument("--from-dir",type=Path)
        source.add_argument("--online",action="store_true")
    a = p.parse_args(argv)
    root = private(state_root()/"versions")
    with locked(root/"lock"):
        if op=="rollback":
            d = selected(root)
            if not d["previous"] or not (Path(d["previous"])/"dot.py").is_file():
                raise ValueError("No previous installation")
            checked(d,'previous')
            print("Previous installation",d["previous"])
            if a.apply:
                # A damaged current installation must not prevent recovery.
                # Preserve its old digest so it cannot be trusted on reversal.
                checked(d, "previous")
                if selected(root) != d:
                    raise ValueError("Installation selector changed; refusing rollback")
                activate(root,d["previous"],d["current"],hashes=dict(current=d['hashes']['previous'],previous=d['hashes']['current']))
        else:
            try:
                package(a,root)
            except OSError as exc:
                raise ValueError(f"Release staging failed (OS error {exc.errno}: {exc.strerror})") from None
            except (zipfile.BadZipFile, SyntaxError, TypeError) as exc:
                raise ValueError("Invalid release contents") from exc


if __name__=="__main__":
    try:
        # Use the launcher's recovery code, never the unverified current CLI.
        if sys.argv[1:2]==['rollback']:
            try:
                main('rollback',sys.argv[2:])
            except ValueError as exc:
                raise SystemExit('dot-sandbox: '+str(exc)) from None
            raise SystemExit(0)
        root = private(state_root()/"versions")
        with locked(root/'lock'):
            choice=selected(root)
            current=Path(__file__).resolve().parent
            if 'hashes' in choice:
                current=checked(choice,'current')
            exe=current/'dot.py'
        os.execv(sys.executable,[sys.executable,"-IB",str(exe),*sys.argv[1:]])
    except (OSError, ValueError, RuntimeError, SyntaxError):
        raise SystemExit("Cannot verify or open the selected Core installation; inspect its state.") from None
