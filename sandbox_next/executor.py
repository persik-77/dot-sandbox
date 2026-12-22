"""One explicit local owner test. Not an RPC, grant issuer or generic shell."""
from hashlib import sha256
import json
import os
import re
import selectors
import subprocess as sp
import sys
import time

from .owner_check import review


# No inherited remote engine, plugins, credentials, mounts, project path or environment.
_DOCKER = ['/usr/bin/docker', '--host=unix:///var/run/docker.sock']
_ENV = {'HOME':'/nonexistent', 'PATH':'/usr/bin:/bin'}


def require(value):
    if not value:
        raise ValueError('copy test refused')


def docker(*args):
    return sp.run(_DOCKER + list(args), env=_ENV, stdin=sp.DEVNULL, capture_output=True,
                  cwd='/', timeout=5, check=True).stdout


def verify(cid, image):
    item, = json.loads(docker('inspect','--type=container',cid))
    host = item['HostConfig']
    require(item['Id'] == cid and item['Image'] == image and not item['Mounts']
            and item['Config']['User'] == '65532:65532' and not host['Privileged']
            and host['ReadonlyRootfs'] and host['NetworkMode'] == 'none'
            and host['CapDrop'] == ['ALL'] and not host['CapAdd']
            and host['PidsLimit'] == 16 and host['Memory'] == host['MemorySwap'] == 134217728
            and host['NanoCpus'] == 500000000 and host['LogConfig']['Type'] == 'none'
            and 'no-new-privileges' in host['SecurityOpt'] and not host.get('Binds')
            and not host.get('Devices') and host['PidMode'] != 'host')
    return item['State']


def execute(image, source, check, job=None):
    check()
    labels = ['--label','dot.copy.job='+job] if job else []
    cid = docker('create',*labels,'--pull=never','-i','--network=none','--read-only','--cap-drop=ALL',
                 '--security-opt=no-new-privileges','--user=65532:65532','--memory=128m',
                 '--memory-swap=128m','--pids-limit=16','--cpus=0.5','--ipc=none',
                 '--no-healthcheck','--log-driver=none','--ulimit','cpu=3:3',
                 '--ulimit','core=0:0','--ulimit','nofile=64:64','--workdir=/',
                 '--entrypoint=/usr/bin/timeout',image,'-k','1','7','/usr/local/bin/python','-IBS','-').decode().strip()
    require(re.fullmatch('[a-f0-9]{64}',cid))
    try:
        require(verify(cid,image)['Status']=='created')
        check()
        end = time.monotonic()+10
        with sp.Popen(_DOCKER+['start','-ai',cid],cwd='/',env=_ENV,stdin=sp.PIPE,
                      stdout=sp.PIPE,stderr=sp.PIPE,bufsize=0) as proc:
            try:
                with selectors.DefaultSelector() as sel:
                    sel.register(proc.stdin,selectors.EVENT_WRITE)
                    sel.register(proc.stdout,selectors.EVENT_READ)
                    sel.register(proc.stderr,selectors.EVENT_READ)
                    data = bytearray()
                    pending = memoryview(source)
                    while sel.get_map() or proc.poll() is None:
                        require(time.monotonic()<end)
                        check()
                        for event,_ in sel.select(.2):
                            if event.fileobj is proc.stdin:
                                pending = pending[os.write(proc.stdin.fileno(), pending[:4096]):]
                                if not pending:
                                    sel.unregister(proc.stdin)
                                    proc.stdin.close()
                            else:
                                block = event.fileobj.read(4096)
                                if not block:
                                    sel.unregister(event.fileobj)
                                else:
                                    require(event.fileobj is proc.stdout)
                                    data.extend(block)
                                    require(len(data)<=65536)
                    require(not pending and proc.returncode==0)
            finally:
                if proc.poll() is None:
                    proc.kill()
        state = verify(cid,image)
        require(state['Status']=='exited' and not state['OOMKilled'] and state['ExitCode']==0)
        check()
        return sha256(data).hexdigest()
    finally:
        require(docker('rm','-f','-v',cid).decode().strip()==cid)


def run(book, project, actor, task, path, image, expected, *, proposal=None, job=None):
    require(sys.platform=='linux' and re.fullmatch('sha256:[a-f0-9]{64}',image)
            and re.fullmatch('[a-f0-9]{64}',expected))
    args = project, actor, task, path
    if proposal is None:
        proposal = sys.stdin.buffer.read(65537)
    grant, original = book.review_source(*args)
    deadline = time.monotonic()+min(30,grant['expires']-time.time())
    def check():
        require(time.monotonic()<deadline and book.review_source(*args)==(grant,original))
    result = review(book,*args,proposal=proposal)
    require(result['before_sha']==sha256(original).hexdigest())
    require(execute(image,original,check,job)!=expected)
    digest = execute(image,proposal,check,job)
    require(digest==expected)
    check()
    result.update(tests_run=True, baseline_matched=False, stdout_sha256=digest, image=image)
    return result
