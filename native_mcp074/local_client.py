"""Local owner only: run inside the private native worker container, never as HTTP."""
import os
from pathlib import Path
import select
import subprocess
import sys
import time

from native_mcp074.private_relay import RelayClient
from native_mcp074.workspace import FRAME, decode, digest, encode, identifier, private_dir, receipt, require
import policy

SERVER = Path(__file__).resolve().with_name('serve.py')


def _wait(fd, writing, deadline):
    pending = deadline - time.monotonic()
    if pending <= 0 or not select.select([] if writing else [fd], [fd] if writing else [], [], pending)[int(writing)]:
        raise TimeoutError


def _rpc(proc, deadline, method, params, rid=None):
    request = dict(jsonrpc='2.0', method=method, params=params)
    if rid is not None:
        request['id'] = rid
    data = memoryview(encode(request) + b'\n')
    require(len(data) <= FRAME)
    fd = proc.stdin.fileno()
    while data:
        _wait(fd, True, deadline)
        n = os.write(fd, data)
        require(n > 0)
        data = data[n:]
    if rid is None:
        return
    buf = bytearray()
    fd = proc.stdout.fileno()
    while not buf.endswith(b'\n'):
        _wait(fd, False, deadline)
        part = os.read(fd, min(8192, FRAME-len(buf)))
        require(part and len(buf)+len(part)<=FRAME)
        buf.extend(part)
    response = decode(bytes(buf))
    require(set(response)=={'jsonrpc','id','result'} and response['jsonrpc']=='2.0'
            and type(response['id']) is int and response['id']==rid)
    return response['result']


class _Local:
    def __init__(self, project, state, task, recipient):
        private_dir(state)
        self.task, self.recipient = identifier(task), identifier(recipient)
        self.state, self.project = state, project
        require(project.is_absolute() and project.resolve(strict=True)==project and project.is_dir())
        raw = policy.read_member(state,task+'.json')[0]
        grant = decode(raw,65536)
        require(grant['recipient']==recipient and grant['task']==task and 'prompt' in grant)
        self.binding = digest(raw)

    def authenticated_peer(self):
        # Identity comes from a pinned, owner-controlled checkout + inherited
        # anonymous pipes. Never use clientInfo, labels or remote peer claims.
        require(sys.platform=='linux' and os.geteuid()!=0 and not SERVER.is_symlink())
        return digest(SERVER.read_bytes())

    def exchange(self, request):
        task, state = self.task, self.state
        require(request['recipient']==self.recipient and request['task_id']==task)
        deadline = time.monotonic()+120
        args=[sys.executable,'-ISB',str(SERVER),'--task',task,'--disposable',str(self.project),'--state',str(state)]
        with subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                              cwd=state,close_fds=True,env={'PATH':'/usr/bin:/bin','HOME':str(state)}) as p:
            assert p.stdin is not None and p.stdout is not None
            try:
                for pipe in (p.stdin,p.stdout):os.set_blocking(pipe.fileno(),False)
                seq=iter(range(1,260))
                def rpc(method, **params):
                    reply=_rpc(p,deadline,method,params,next(seq))
                    if not isinstance(reply,dict):raise ValueError
                    return reply
                hello=rpc('initialize',protocolVersion='2025-11-25',capabilities={},clientInfo=dict(name='private-owner',version='1'))
                require(hello['protocolVersion']=='2025-11-25' and hello['serverInfo']['name']=='dot-native-mcp')
                require(policy.read_member(state,task+'.claim')[0]==self.binding.encode())
                _rpc(p,deadline,'notifications/initialized',{})
                tools={entry['name'] for entry in rpc('tools/list')['tools']}
                def call(name, **kwargs):
                    require(name in tools)
                    result=rpc('tools/call',name=name,arguments=kwargs)
                    require(result['isError'] is False and result['structuredContent']['ok'] is True)
                    return result['structuredContent']
                context=call('read_task')
                require(context['task']==task)
                def tool(name, **kwargs):
                    require(name not in ('read_task','return_result'))
                    return call(name,**kwargs)
                answer=request['payload'](context['prompt'],tool)
                result=call('return_result',task=task,challenge=context['challenge'],answer=answer,operation_id='owner-final')
                record=receipt(state,task,self.recipient)
                require(record['grant']==self.binding and record['answer']==answer and digest(encode(record))==result['sha256'])
                return dict(recipient=self.recipient,task_id=task,result=record)
            finally:
                p.stdin.close()
                try:p.wait(timeout=2)
                except subprocess.TimeoutExpired:p.kill();p.wait(timeout=2)


def execute(project, state, task, recipient, expected_server_sha256, work):
    """One trusted local callback, never deserialize user-supplied code or retry."""
    require(callable(work))
    session=_Local(project,state,task,recipient)
    return RelayClient(session=session,expected_peer=expected_server_sha256,
                       recipient=recipient,task_id=task).send(work)
