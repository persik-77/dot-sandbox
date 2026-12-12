"""Trusted profile recipes. Never send the user's checkout as build context."""
import argparse
import json
import os
import platform
import subprocess as sp
import tempfile
from pathlib import Path

import dot
from core import ARCHES, atomic_json, locked, private, state_root, bounded_read

ROOT = Path(__file__).resolve().parent
SMOKE = json.loads((ROOT / "profiles/manifest.json").read_text())
PROFILES = {p: "dot-sandbox:" + p for p in SMOKE}


FILES = ('Dockerfile','requirements.lock','requirements-test.lock','profiles/manifest.json',
         'examples/profile-smoke.py','.dockerignore','LICENSE','NOTICE','profiles/package.json',
         'examples/fullstack/api.py','examples/fullstack/test_api.py',
         *(f'examples/{example}/{file}' for example in ('react','fullstack')
           for file in ('package.json','index.html','src/main.jsx')))


def context(dest):
    for n in FILES:
        src = ROOT/n
        if src.resolve(strict=True) != src:
            raise ValueError('Unsafe recipe path')
        (dest/n).parent.mkdir(parents=True,exist_ok=True)
        (dest/n).write_bytes(bounded_read(src,16*1024*1024))


def key(profile, dependencies, root=None):
    recipe = {n: dot.sha(((root or ROOT)/n).read_bytes()) for n in FILES}
    return dot.sha(json.dumps([profile, ARCHES[platform.machine()], dependencies, recipe], sort_keys=True).encode())


def main(argv):
    import projects
    from init_wizard import inspect, drift
    parser = argparse.ArgumentParser(prog="dot env")
    parser.add_argument("action", choices=["auto","rebuild","list"])
    parser.add_argument("name", nargs="?")
    parser.add_argument("--profile", choices=projects.PROFILES)
    parser.add_argument("--build", action="store_true")
    a = parser.parse_args(argv)
    if a.action == "list":
        print(json.dumps(projects.PROFILES, indent=2))
        return
    p = projects.profile(a.name) if a.name else None
    d = (drift(p) if p.get('wizard') else {}) if p else inspect(Path.cwd())
    profile = a.profile or (p['profile'] if p else d['profile'])
    if p and not a.profile and a.action=='auto':
        profile=p.get('recommended_profile',profile)
    if profile not in projects.PROFILES:
        raise ValueError('Unknown saved profile')
    if p and not p.get('wizard'):
        from init_wizard import DEPS
        _, blobs = dot.source_files(Path(p['repo']),p['revision'],p['include'])
        d['dependencies'] = {str(n):dot.sha(data) for n,data,_ in blobs if n.name in DEPS}
    digest = key(profile, d["dependencies"])
    image = "dot-sandbox:env-" + digest
    print(profile, image)
    if not a.build and a.action != "rebuild":
        return
    with locked(state_root()/'clean.lock',wait=False):
        build(a,p,profile,d['dependencies'],image,digest)


def smoke_flags(profile):
    if profile not in ('browser','fullstack'):
        return dot.FLAGS
    # Chromium threads count against the PID cgroup. Reap orphaned build helpers.
    return ['--init', *('--pids-limit=192' if arg=='--pids-limit=64' else arg for arg in dot.FLAGS)]


def build(a,p,profile,dependencies,image,digest):
    import projects
    receipt = private(state_root()/'images')/(digest+'.json')
    matches = sp.check_output(['docker','image','ls','--no-trunc','-q',image],timeout=10).split()
    found = dot.image_id(image) if matches else None
    if found:
        label = sp.check_output(["docker","image","inspect","--format",
             '{{index .Config.Labels "io.dot-sandbox.key"}}',found],text=True,timeout=10).strip()
        if label != digest or json.loads(bounded_read(receipt,4096,owner=os.getuid(),private_file=True)) != {'id':found,'key':digest}:
            raise ValueError("Cache tag does not match the trusted recipe key")
    built=None
    if not found or a.action == "rebuild":
        with tempfile.TemporaryDirectory() as tmp:
            context(Path(tmp))
            if key(profile,dependencies,Path(tmp)) != digest:
                raise ValueError('Recipe changed')
            iid=Path(tmp)/'image.id'
            sp.run(["docker","build","--target",profile,"--label","io.dot-sandbox.key="+digest,
                    '--iidfile',str(iid),"-t", image, tmp], check=True, env=dict(os.environ, DOCKER_BUILDKIT="1"))
            built=bounded_read(iid,128).decode('ascii').strip()
    identity = found if found and a.action != "rebuild" else dot.image_id(image)
    if (not found or a.action=='rebuild') and identity!=built:
        raise ValueError('Built image no longer owns the tag')
    info = json.loads(sp.check_output(["docker","image","inspect",identity],timeout=10))[0]
    if (info["Os"]!="linux" or info["Architecture"]!=ARCHES[platform.machine()]
            or info["Config"]["User"]!="65532:65532"
            or info["Config"]["Labels"].get("io.dot-sandbox.key")!=digest):
        raise ValueError("Expected the selected native non-root recipe")
    if not found or a.action=='rebuild':
        atomic_json(receipt,{'key':digest,'id':identity})
    sp.run(["docker","run","--rm","--pull=never",*dot.FLAGS,"--entrypoint","/bin/sh",
            identity,"-ec",SMOKE.get(profile,"git --version")], check=True, timeout=60)
    if profile!="base":
        sp.run(["docker","run","--rm","--pull=never",*smoke_flags(profile),"--entrypoint","python","-i",
                identity,"-B","-",profile],input=(ROOT/"examples/profile-smoke.py").read_bytes(),
               check=True,timeout=90)
    if p and not (p['mode']=='review' and not a.profile and profile!=p['profile']):
        path = projects.profiles() / (a.name + ".json")
        with locked(path.with_suffix(".lock")):
            if p != projects.profile(a.name):
                raise ValueError("Project changed during build")
            atomic_json(path, dict(p, image=identity, profile=profile, environment_key=digest))
    print("Built" if not found or a.action == "rebuild" else "Cache hit", identity)
