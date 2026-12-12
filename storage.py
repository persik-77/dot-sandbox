"""Plan private storage reclamation and recover archived workspaces."""
import argparse
import json
import os
import re
import stat
import subprocess as sp
import time

from core import state_root, locked, bounded_read


def size(p):
    try:
        s = p.lstat()
        if stat.S_ISDIR(s.st_mode):
            return sum(size(child) for child in p.iterdir())
        return s.st_size if stat.S_ISREG(s.st_mode) else 0
    except PermissionError:
        print("Restricted entry excluded from totals")
        return 0


def inventory(root):
    """Keep immutable results and unexported state out of deletion plans."""
    from collections import defaultdict
    rows = defaultdict(int)
    if not root.is_dir() or root.is_symlink():
        return {}
    seen = set()
    for task in root.iterdir():
        if task.is_symlink() or not task.is_dir():
            continue
        try:
            for entry in task.iterdir():
                if entry.is_symlink():
                    continue
                category = "results" if entry.name.startswith("result-") else entry.name
                if category in ("baseline","checks","workspace","checkpoints","results"):
                    rows[category] += size(entry)
                if category=="checkpoints" and entry.is_dir():
                    for d in entry.iterdir():
                        if d.name.startswith(".") or d.is_symlink() or not d.is_dir():
                            continue
                        doc = json.loads(bounded_read(d/"checkpoint.json",262144,owner=0,private_file=True))
                        signature = json.dumps([doc["files"],doc["notes"]], sort_keys=True)
                        if signature in seen:
                            rows["duplicate_checkpoint_bytes_retained"] += size(d)
                        seen.add(signature)
        except PermissionError:
            rows["restricted_tasks"] += 1
    return dict(rows)


def main(op, argv):
    parser = argparse.ArgumentParser(prog="dot "+op)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true")
    group.add_argument("--apply", action="store_true")
    group.add_argument("--recover",metavar="TASK",help="restore an archived managed workspace")
    parser.add_argument("--resource",help="exact resource ID from --dry-run, requires --apply")
    parser.add_argument("--days",type=int,default=30)
    parser.add_argument('--admin-task',type=Path,help='one absolute sudo-prepared task; never escalates')
    parser.add_argument('--operator-uid',type=int)
    parser.add_argument('--config-home',type=Path,help='operator XDG_CONFIG_HOME (or absolute ~/.config)')
    a = parser.parse_args(argv)
    if any(v is not None for v in (a.admin_task,a.operator_uid,a.config_home)):
        if (op!='clean' or not a.admin_task or not a.operator_uid or not a.config_home
                or not a.config_home.is_absolute() or a.days<1):
            parser.error('clean requires --admin-task, --operator-uid, --config-home and positive retention')
        return administer(a)
    root = state_root()
    if op == "storage":
        rows = {p.name:size(p) for p in root.iterdir()}
        rows["task_breakdown"] = inventory(root/"tasks")
        print(json.dumps(rows,indent=2))
        try:
            sp.run(["docker","image","ls","dot-sandbox","--format","{{.Tag}} {{.Size}}"],check=True,timeout=10)
        except (OSError,sp.SubprocessError):
            print("Docker inventory unavailable")
        return
    if a.days < 1:
        raise ValueError("Use a positive retention period")
    with locked(root/"clean.lock",wait=False):
        if a.recover:
            if not re.fullmatch("[a-z0-9-]+-[a-f0-9]{12}",a.recover) or (root/"tasks").is_symlink():
                raise ValueError("Expected managed task name")
            return recover(root/"tasks"/a.recover)
        if a.resource is not None and (not a.apply or not a.resource):
            parser.error("--resource requires --apply")
        if not a.apply or a.resource:
            plan=candidates(root,a.days,a.resource)
            print(json.dumps(plan,indent=2))
            if a.resource:
                return int(len(plan)!=1 or plan[0]["status"]!="applied")
        cache = root/"diagnostics"
        if cache.is_symlink():
            raise ValueError("Unsafe diagnostics root")
        for p in cache.glob("*.json"):
            if not re.fullmatch(r"[a-z0-9-]+\.json",p.name) or p.lstat().st_mtime >= time.time()-86400*a.days:
                continue
            doc = json.loads(bounded_read(p,1048576,owner=os.getuid(),private_file=True))
            if set(doc) == {"commit","image","protected","rows"}:
                print("remove" if a.apply else "eligible",p.name,size(p),"bytes, stale diagnostic")
                if a.apply:
                    with locked(cache/(p.stem+'.lock'),wait=False):
                        if p.lstat().st_mtime < time.time()-86400*a.days and read_record(p,os.getuid())==doc:
                            p.unlink()

import contextlib
import fcntl
import gzip
import hashlib
import io
from pathlib import Path
import shutil
import struct
import tarfile
import tempfile

from core import atomic_json, private

LIMIT = 96*1024*1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pack(work, owner=65532):
    """Only plain single-owner disposable trees, including Git and output."""
    buf = io.BytesIO()
    device = work.lstat().st_dev
    members=0
    def add(parent, name, rel):
        nonlocal members
        members+=1
        st = os.stat(name,dir_fd=parent,follow_symlinks=False)
        directory = stat.S_ISDIR(st.st_mode)
        if (st.st_uid != owner or st.st_dev != device or st.st_mode & 0o7000
                or len(rel.parts)>48 or members>10000
                or not directory and (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1
                    or st.st_size>min(LIMIT-buf.tell(),16*1024*1024))):
            raise ValueError('Unsafe archive member')
        flags=os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK
        fd=os.open(name,flags | (os.O_DIRECTORY if directory else 0),dir_fd=parent)
        try:
            if not os.path.samestat(st,os.fstat(fd)) or os.listxattr(fd):
                raise ValueError('Changed member or unsupported extended attributes')
            info=tarfile.TarInfo(str(rel))
            info.mode,info.uid,info.gid=stat.S_IMODE(st.st_mode),st.st_uid,st.st_gid
            info.mtime=st.st_mtime_ns//1000000000
            info.pax_headers={'dot.mtime_ns':str(st.st_mtime_ns)}
            if directory:
                info.type=tarfile.DIRTYPE
                archive.addfile(info)
                for entry in sorted(os.listdir(fd)):
                    add(fd,entry,rel/entry)
            else:
                info.size=st.st_size
                with os.fdopen(os.dup(fd),'rb') as body:
                    archive.addfile(info,body)
            if os.fstat(fd).st_ctime_ns!=st.st_ctime_ns or buf.tell()>LIMIT:
                raise ValueError('Workspace changed or too large')
        finally:
            os.close(fd)
    with tarfile.open(fileobj=buf,mode='w') as archive:
        add(None,work,Path('.'))
    if buf.tell()>LIMIT:
        raise ValueError('Workspace too large')
    return buf.getvalue()


def unpack(raw,dest,owner=65532):
    """Recreate only our plain archive format in a new private staging area."""
    entries=[]
    with tarfile.open(fileobj=io.BytesIO(raw),mode='r:') as archive:
        for info in archive:
            rel=Path(info.name)
            if (info.uid!=owner or info.mode & ~0o777 or rel.is_absolute() or '..' in rel.parts
                    or not (info.isdir() or info.isreg()) or len(entries)>=10000):
                raise ValueError('Unsafe archive member')
            path=dest/rel
            if info.isdir():
                path.mkdir(mode=0o700)
            else:
                member=archive.extractfile(info)
                if member is None:
                    raise ValueError('Missing member data')
                with path.open('xb') as out, member as body:
                    shutil.copyfileobj(body,out)
            entries.append((path,info))
    for path,info in reversed(entries):
        os.chown(path,owner,info.gid)
        path.chmod(info.mode)
        ns=int(info.pax_headers['dot.mtime_ns'])
        os.utime(path,ns=(ns,ns))
    if pack(dest,owner)!=raw:
        raise ValueError('Recovery verification failed')


def fingerprint(work):
    try:
        return digest(pack(work))
    except (OSError,ValueError,tarfile.TarError):
        return None


def read_record(path, owner=0):
    return json.loads(bounded_read(path,1048576,owner=owner,private_file=True))


@contextlib.contextmanager
def exclusive(directory,mode=fcntl.LOCK_EX):
    fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,mode|fcntl.LOCK_NB)
        if not os.path.samestat(directory.lstat(),os.fstat(fd)):
            raise ValueError("Directory changed")
        yield
    finally:
        os.close(fd)


def workspace_lease(work):
    return exclusive(work,fcntl.LOCK_SH)


@contextlib.contextmanager
def pinned(path,uid):
    """Walk without following links and keep every privileged operation below the opened task."""
    import dot, pwd
    if (os.geteuid()!=0 or uid<=0 or uid==dot.UID or not path.is_absolute() or '..' in path.parts
            or path.parent.name!='tasks' or not re.fullmatch('[a-z0-9-]+-[0-9a-f]{12}',path.name)):
        raise ValueError('Administrator and exact managed operator task required')
    account=pwd.getpwuid(uid)
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
    with contextlib.ExitStack() as stack:
        fd=os.open('/',flags)
        stack.callback(os.close,fd)
        for i,part in enumerate(path.parts[1:],1):
            fd=os.open(part,flags,dir_fd=fd)
            stack.callback(os.close,fd)
            st=os.fstat(fd)
            if i in (len(path.parts)-3,len(path.parts)-2) and (st.st_uid!=uid or st.st_mode & 0o077):
                raise ValueError('State and tasks must be private to the specified operator')
        if (st.st_uid!=0 or st.st_gid!=account.pw_gid or st.st_gid in (0,dot.UID) or stat.S_IMODE(st.st_mode)!=0o710
                or dot._pinned_task is not None):
            raise ValueError('Expected root-owned task with operator group traversal only')
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        task=Path('/proc/self/fd')/str(fd)
        manifest=read_record(task/'task.json')
        if (not isinstance(manifest,dict) or not manifest.get('snapshot') or manifest.get('scopes') is None or manifest.get('mode')=='review'
                or not manifest.get('protected_checks') or task.resolve()!=path):
            raise ValueError('Expected a scoped protected task at the selected path')
        dot._pinned_task=task
        try:
            yield task
        finally:
            dot._pinned_task=None


@contextlib.contextmanager
def operator_idle(a):
    """Inspect operator-owned state only after permanently dropping the child's privileges."""
    import pwd
    uid=a.operator_uid
    gid=pwd.getpwuid(uid).pw_gid
    import socket
    parent,child=socket.socketpair()
    pid=os.fork()
    if pid==0:
        try:
            parent.close()
            os.setgroups([])
            os.setgid(gid)
            os.setuid(uid)
            os.environ['XDG_CONFIG_HOME']=str(a.config_home)
            root=a.admin_task.parent.parent
            with session_guard(),locked(root/'clean.lock',wait=False):
                for name in ('sessions','projects'):
                    folder=root/name
                    if not os.path.lexists(folder):
                        continue
                    for entry in private(folder).iterdir():
                        if entry.is_symlink():
                            raise ValueError('Unsafe reference')
                        if entry.suffix=='.json' and str(a.admin_task) in json.dumps(read_record(entry,uid)):
                            raise ValueError('Referenced task')
                child.sendall(b'K')
                child.recv(1)  # Hold operator locks until the administrator leaves the guard.
        except BaseException:
            os._exit(1)
        os._exit(0)
    child.close()
    try:
        if parent.recv(1)!=b'K':
            raise ValueError('Operator settings busy, referenced or inaccessible; check sessions and locks')
        yield
    finally:
        parent.close()
        os.waitpid(pid,0)


def administer(a):
    name=a.admin_task.name
    if a.recover and (a.recover!=name or a.resource):
        raise ValueError('Recovery requires the exact selected task name only')
    if bool(a.apply)!=(a.resource is not None) or a.resource is not None and a.resource not in ('tasks/'+name,'duplicates/'+name):
        raise ValueError('Apply only one exact tasks/NAME or duplicates/NAME resource')
    with pinned(a.admin_task,a.operator_uid) as task,operator_idle(a):
        if a.recover:
            idle(None,work=a.admin_task/'workspace')
            with locked(task/'checkpoints'/'.lock',wait=False):
                return recover(task)
        rows=[]
        for kind in ('duplicates','tasks'):
            key=kind+'/'+name
            if a.resource and key!=a.resource:
                continue
            if task.resolve()!=a.admin_task:
                raise ValueError('Task moved')
            count=task_action(None,task,time.time()-86400*a.days,a.apply,kind)
            rows.append(dict(resource=key,bytes=count,status=('applied' if a.apply else 'eligible') if count else 'skip',
                             reason='identical blocks' if kind=='duplicates' else 'unchanged protected export'))
        print(json.dumps(rows,indent=2))
        return int(a.apply and not rows[0]['bytes'])


def docker(*args):
    return sp.check_output(["docker",*args],stderr=sp.DEVNULL,text=True,timeout=10).strip()


@contextlib.contextmanager
def session_guard():
    config=Path(os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')/'dot-sandbox'
    if not config.is_absolute() or config.resolve()!=config or (config/'sessions').is_symlink():
        raise ValueError("Unsafe settings")
    with contextlib.ExitStack() as stack:
        sessions=config/'sessions'
        for base in [config,*(sessions.iterdir() if sessions.exists() else [])]:
            if not base.exists() and base==config:
                continue
            private(base)
            lock=base/'connect.lock'
            if lock.exists() or lock.is_symlink():
                stack.enter_context(locked(lock,wait=False))
            if os.path.lexists(base/'active.json'):
                raise ValueError("Active session or stale journal")
        yield


def idle(root,work=None,image=None):
    if work:
        work=work.resolve()
    ids=docker("ps","-aq","--no-trunc").split()
    if ids:
        if not all(re.fullmatch('[a-f0-9]{64}',i) for i in ids):
            raise ValueError('Unexpected container identity')
        containers=json.loads(docker('inspect',*ids))
        if {c['Id'] for c in containers}!=set(ids):
            raise ValueError('Incomplete container inventory')
        for c in containers:
            if image and c["Image"]==image:
                raise ValueError("Image referenced by container")
            for m in c["Mounts"]:
                source=Path(m["Source"]).resolve()
                if work and (work.is_relative_to(source) or source.is_relative_to(work)):
                    raise ValueError("Workspace referenced by container")
    if root is None:
        return  # The explicit administrative route checks operator records as their owner.
    for folder in ("projects","tasks","sessions"):
        path=root/folder
        if path.is_symlink():
            raise ValueError("Unsafe reference directory")
        if not path.exists():
            continue
        private(path)
        for entry in path.iterdir():
            if entry.is_symlink():
                raise ValueError("Unsafe reference")
            p=entry/'task.json' if folder=='tasks' else entry
            if p.suffix!='.json':
                continue
            data=read_record(p,0 if folder=="tasks" else os.getuid())
            if not isinstance(data,dict) or (image and image in json.dumps(data)) or (work and str(work) in json.dumps(data)):
                raise ValueError("Stored reference")
            if image and image.startswith('sha256:') and data.get('image'):
                short=data['image'].removeprefix('sha256:')
                if short and image[7:].startswith(short):
                    raise ValueError('Stored image reference')
            if image and folder=='tasks':
                for child in entry.iterdir():
                    if child.name.startswith('result-'):
                        if child.is_symlink() or read_record(child/'result.json')['image_id']==image:
                            raise ValueError('Export refers to image')


def archived(task):
    archive = task/"workspace.tar.gz"
    record = read_record(task/"archive.json")
    data = bounded_read(archive,LIMIT,owner=0,private_file=True)
    if digest(data)!=record["gzip"]:
        raise ValueError("Invalid archive")
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
        raw=stream.read(LIMIT+1)
    if digest(raw)!=record["workspace"]:
        raise ValueError("Invalid archive contents")
    return raw


def sync_task(task):
    import dot
    if task is dot._pinned_task:
        # pinned() constructed this exact object and owns the locked fd until exit.
        os.fsync(int(task.name))
        return
    fd=os.open(task,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def recover(task):
    import dot
    admin=task is dot._pinned_task
    if ((not admin and task.is_symlink()) or task.stat().st_uid!=0 or task.stat().st_mode & 0o022
            or (task/"workspace").exists() or (task/"workspace").is_symlink()):
        raise ValueError("Need a protected archived task without a workspace")
    with (contextlib.nullcontext() if admin else exclusive(task)), tempfile.TemporaryDirectory(dir=task) as temp:
        dest=Path(temp)/"workspace"
        unpack(archived(task),dest)
        dest.rename(task/"workspace")
        sync_task(task)


def compress(task,raw,compressed):
    import dot
    work=task/"workspace"
    path=task/"workspace.tar.gz"
    with tempfile.TemporaryDirectory(dir=task) as temp:
        unpack(raw,Path(temp)/'probe')
    dot.private_write(path,compressed)
    atomic_json(task/"archive.json",dict(workspace=digest(raw),gzip=digest(compressed)))
    if archived(task)!=raw or pack(work)!=raw:
        raise ValueError("Archive or source changed")
    old=task/".archiving"
    if old.exists() or old.is_symlink():
        raise ValueError("Previous interruption")
    for entry in (path,task/'archive.json'):
        fd=os.open(entry,os.O_RDONLY|os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    sync_task(task)
    work.rename(old)
    try:
        idle(None if task is dot._pinned_task else task.parent.parent,work=work)
        if pack(old)!=raw:
            raise ValueError('Changed during archive')
    except BaseException:
        old.rename(work)
        raise
    shutil.rmtree(old)


def deduplicate(task,apply):
    """Ask the filesystem to share identical blocks, preserving both paths."""
    import checkpoints
    first={}
    total=0
    for cp in sorted((task/"checkpoints").glob("[!.]*")):
        _,_,directory,record=checkpoints.resume(task,cp.name)
        for group in ("files","notes"):
            for key,meta in record[group].items():
                p=directory/group/key
                if p.stat().st_nlink!=1 or p.stat().st_size<4096:
                    continue
                source=first.setdefault(meta["sha256"],p)
                if p==source:
                    continue
                length=p.stat().st_size//4096*4096
                if apply:
                    with source.open("rb") as src,p.open("r+b") as dst:
                        request=bytearray(struct.pack("=QQHHIqQQiI",0,length,1,0,0,dst.fileno(),0,0,0,0))
                        # Linux FIDEDUPERANGE compares the bytes in the kernel.
                        fcntl.ioctl(src.fileno(),0xc0189436,request,True)
                        length,status=struct.unpack_from("=Qi",request,40)
                        if status:
                            continue
                total+=length
    return total


def task_action(root,task,cutoff,apply,kind):
    import results
    import dot
    admin=task is dot._pinned_task
    if not admin and (root is None or task.is_symlink() or task.resolve().parent!=root/"tasks"):
        raise ValueError("Unsafe task")
    work=dot.protected_workspace(task)
    if not (task/'checkpoints'/'.lock').is_file():
        raise ValueError('Missing checkpoint protection')
    private(task/'checkpoints')
    with (contextlib.nullcontext() if admin else exclusive(task)),exclusive(work),locked(task/'checkpoints'/'.lock',wait=False):
        result=max(task.glob("result-*"),key=lambda p:p.lstat().st_mtime)
        record,patch,log=results.receipt(task,result,require_suite=True)
        if (record.get('schema')!=2 or record.get('scopes') is None or record.get('test_exit')!=0
                or record.get("verifier_sha256")!=dot.verifier_digest()
                or result.stat().st_mtime>=cutoff or not record.get("workspace_sha256")):
            raise ValueError("Not an aged completed export")
        raw=pack(work)
        if digest(raw)!=record["workspace_sha256"]:
            raise ValueError("Unexported changes")
        idle(root,work=work)
        if kind=="duplicates":
            return deduplicate(task,apply)
        if any(os.path.lexists(task/f) for f in ('archive.json','workspace.tar.gz','.archiving')):
            raise ValueError("Existing recovery archive")
        compressed=gzip.compress(raw,compresslevel=5,mtime=0)
        saving=size(work)-len(compressed)
        if saving<=0:
            raise ValueError("No estimated space gain")
        if apply:
            idle(root,work=work)
            compress(task,raw,compressed)
        return saving


def image_action(root,receipt,cutoff,apply):
    key=receipt.stem
    if receipt.lstat().st_mtime>=cutoff:
        raise ValueError("Recent build")
    saved=read_record(receipt,os.getuid())
    image=saved["id"]
    tag="dot-sandbox:env-"+key
    if saved!={'key':key,'id':image} or not re.fullmatch("sha256:[0-9a-f]{64}",image):
        raise ValueError("Invalid image record")
    info,=json.loads(docker("image","inspect",tag))
    if (info["Id"]!=image or info["RepoTags"]!=[tag] or info['RepoDigests']
            or type(info['Size']) is not int or info['Size']<=0
            or not isinstance(info['Config']['Labels'],dict)
            or info["Config"]["Labels"].get("io.dot-sandbox.key")!=key):
        raise ValueError("Image has other references or uncertain ownership")
    idle(root,image=image)
    idle(root,image=tag)
    if apply:
        if json.loads(docker('image','inspect',tag))!=[info] or read_record(receipt,os.getuid())!=saved:
            raise ValueError('Image changed')
        # Never force, never prune parents and never resolve a mutable tag for removal.
        docker("image","rm","--no-prune",image)
        receipt.unlink()
    return int(info["Size"])


def candidates(root,days,selection=None):
    import dot
    cutoff=time.time()-days*86400
    rows=[]
    def visit(kind,p,reason,action):
        key=kind+"/"+p.stem
        if selection and selection!=key:
            return
        try:
            with session_guard():
                private(p.parent)
                count=action(False)
                if count<=0:
                    raise ValueError('No recoverable space')
                if selection:
                    count=action(True)
                    if count<=0:
                        raise ValueError('No blocks shared')
            status="applied" if selection else "eligible"
        except (ValueError,OSError,KeyError,TypeError,AttributeError,dot.SetupError,sp.SubprocessError,tarfile.TarError) as error:
            status="skip"
            count=0
            reason=str(error) if isinstance(error,ValueError) else "Cannot confirm ownership, locks, activity or integrity"
        rows.append(dict(resource=key,reason=reason,bytes=count,status=status))
    tasks=root/"tasks"
    if not tasks.is_symlink() and tasks.is_dir():
        for p in tasks.iterdir():
            if not re.fullmatch(r"[a-z0-9-]+-[a-f0-9]{12}",p.name):
                continue
            for kind,why in (("duplicates","identical checkpoint blocks"),("tasks","unchanged exported workspace")):
                visit(kind,p,why,lambda apply:task_action(root,p,cutoff,apply,kind))
    images=root/"images"
    if not images.is_symlink():
        for p in images.glob("*.json"):
            if re.fullmatch("[a-f0-9]{64}",p.stem):
                visit("images",p,"unused managed dependency image",lambda apply:image_action(root,p,cutoff,apply))
    return rows
