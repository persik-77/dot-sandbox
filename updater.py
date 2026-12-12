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
from core import ARCHES, atomic_json, bounded_read, locked, private, state_root

BASE = "https://api.github.com/repos/persik-77/dot-sandbox/releases/latest"
LIMIT = 64*1024*1024


def member(raw):
    path = PurePosixPath(raw)
    if path.is_absolute() or str(path)!=raw or ".." in path.parts or not path.parts or "\\" in raw:
        raise ValueError("Invalid archive member")
    return path


def validate_tree(dest):
    from environments import FILES
    required = set(FILES) | {'dot','dot-sandbox','run.sh','remote/connect.py','examples/demo/sums.py',
                             'examples/demo/test_sums.py','examples/demo/README.md'}
    required.update(n+'.py' for n in ('build_env checkpoints cli040 compare connect_guide core dashboard '
        'dot environments handoff init_wizard integrations intelligence lifecycle policy projects results '
        'review sessions setup_cli smoke storage updater verify wire_meter').split())
    if not dest.is_absolute() or dest.resolve()!=dest:
        raise ValueError('Unsafe installation path')
    hashes={}
    for n in sorted(required):
        path=dest/n
        if not path.is_file() or path.resolve()!=path:
            raise ValueError('Incomplete installation: '+n)
        data=bounded_read(path,LIMIT)
        if n.endswith('.py'):
            compile(data,n,'exec')
        hashes[n]=hashlib.sha256(data).hexdigest()
    if not isinstance(json.loads((dest/'profiles/manifest.json').read_bytes()),dict):
        raise ValueError('Invalid profile catalog')
    return hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest()


def activate(root,current,previous,*,hashes=None):
    atomic_json(root/"active.json",dict(current=current,previous=previous,hashes=hashes))


def checked(selection,field):
    dest=Path(selection[field])
    if validate_tree(dest)!=selection['hashes'][field]:
        raise ValueError('Installation has changed; refusing activation')
    return dest


def selected(root):
    try:
        return json.loads(bounded_read(root/"active.json",4096,owner=os.getuid(),private_file=True))
    except FileNotFoundError:
        return dict(current=str(Path(__file__).resolve().parent),previous=None)


def extract(data,dest):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if len(archive.infolist())>2000 or sum(i.file_size for i in archive.infolist())>LIMIT:
            raise ValueError("Release too large")
        for info in archive.infolist():
            rel = member(info.filename.rstrip("/"))
            if info.is_dir():
                continue
            if stat.S_IFMT(info.external_attr>>16) not in (0,stat.S_IFREG):
                raise ValueError("Non-file release entry")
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
        tag = json.loads(get(BASE,1048576))["tag_name"]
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
        m = json.loads((path/"manifest.json").read_bytes())
        version = m["version"]
        if (not re.fullmatch(r"\d+\.\d+\.\d+",version) or m["settings_schema"]!=1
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
        previous_digest=validate_tree(previous)
        # A fresh immutable directory needs no directory rename. Publish only
        # the small selector, atomically, after all compatibility checks.
        dest = Path(tempfile.mkdtemp(prefix="v"+version+"-"+digest[:16]+"-",dir=root if a.apply else path))
        try:
            extract(data,dest)
            tree=validate_tree(dest)
            for f in dest.rglob("*.py"):
                compile(f.read_bytes(),str(f),"exec")
        except BaseException:
            shutil.rmtree(dest)
            raise
        if a.apply:
            activate(root,str(dest),str(previous),hashes=dict(current=tree,previous=previous_digest))


def main(op,argv):
    p = argparse.ArgumentParser(prog="dot "+op)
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
                activate(root,d["previous"],d["current"],hashes=dict(current=d['hashes']['previous'],previous=d['hashes']['current']))
        else:
            try:
                package(a,root)
            except OSError as exc:
                raise ValueError(f"Release staging failed (OS error {exc.errno}: {exc.strerror})") from None
            except (zipfile.BadZipFile, SyntaxError, TypeError) as exc:
                raise ValueError("Invalid release contents") from exc


if __name__=="__main__":
    root = private(state_root()/"versions")
    with locked(root/'lock'):
        choice=selected(root)
        current=Path(__file__).resolve().parent
        if 'hashes' in choice and sys.argv[1:2]!=['rollback']:
            current=checked(choice,'current')
        exe=current/'dot.py'
    os.execv(sys.executable,[sys.executable,"-IB",str(exe),*sys.argv[1:]])
