"""One disposable OpenCode run, Linux isolated network namespace only."""
import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

from aiohttp.test_utils import TestServer
import server


class Fixture:
    sends = 0
    def __init__(self):
        self.shapes=[]
        self.stdout=False

    async def turn(self,prompt,tag,cancel):
        self.sends+=1
        tools='Never execute calls.' in prompt
        title='title' in prompt.lower() and not tools
        self.shapes.append((tools,title))
        print('dispatch',self.sends,'tools',tools,'title',title,'wire',len(prompt),flush=True)
        if self.sends==2:
            await asyncio.sleep(2)
            print('stdout before main reply:',self.stdout,flush=True)
            assert not self.stdout
        yield tag+'|'+('{"content":"OC074"}' if tools else 'OC074')


async def probe(root):
    work=root/'project'
    work.mkdir()
    env=dict(PATH='/usr/bin:/bin',HOME=str(root),TMPDIR=str(root),XDG_DATA_HOME=str(root/'data'),
             XDG_CONFIG_HOME=str(root/'config'),XDG_CACHE_HOME=str(root/'cache'),XDG_STATE_HOME=str(root/'state'),
             OPENCODE_DISABLE_MODELS_FETCH='1',OPENCODE_DISABLE_AUTOUPDATE='1',OPENCODE_DISABLE_PROJECT_CONFIG='1',
             OPENCODE_DISABLE_DEFAULT_PLUGINS='1',GIT_CEILING_DIRECTORIES=str(root),DOT_HOME=str(root/'dot'),
             DOT_OPENCODE_DIAGNOSTICS='1')
    oc=subprocess.check_output(['opencode','--version'],cwd=work,env=env,timeout=10).strip()
    if oc!=b'1.15.12':raise SystemExit('requires OpenCode 1.15.12')
    print('OpenCode',oc.decode(),flush=True)
    fixture=Fixture()
    api=server.app(root,'f'*48,fixture)
    statuses=[]
    @server.web.middleware
    async def trace(request,handler):
        result=await handler(request)
        statuses.append(result.status)
        print('provider finished',result.status,flush=True)
        return result
    api.middlewares.insert(0,trace)
    async with TestServer(api,host='127.0.0.1') as listener:
        env['DOT_PORT']=str(listener.port)
        manage=[sys.executable,'-IB',str(Path(__file__).with_name('manage.py').resolve())]
        subprocess.run([*manage,'setup'],env=env,cwd=work,check=True,stdout=subprocess.DEVNULL,timeout=10)
        server_key=root/'dot'/'key'
        server_key.write_text('f'*48)
        args=['--pure','run','--format','json','-m','dot-local/astra-6.2-high','Reply only OC074']
        baseline=sys.argv[1:]==['--baseline']
        command=[*manage,'opencode']
        if baseline:
            command=['opencode']
            env.update(OPENCODE_CONFIG=str(root/'dot'/'opencode.json'),DOT_LOCAL_API_KEY='f'*48,DOT_CHAT_BINDING='fixture')
        start=time.monotonic()
        proc=await asyncio.create_subprocess_exec(*command,*args,env=env,cwd=work,
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
        async def watch():
            assert proc.stdout and proc.stderr
            data=await proc.stdout.readline()
            fixture.stdout=bool(data)
            print('first stdout',round(time.monotonic()-start,3),'after',len(statuses),'responses')
            return data+await proc.stdout.read(),await proc.stderr.read()
        output=asyncio.create_task(watch())
        try:
            out,err=await asyncio.wait_for(asyncio.shield(output),15)
        except asyncio.TimeoutError:
            import signal
            os.killpg(proc.pid,signal.SIGKILL)
            out,err=await output
        await proc.wait()
        print('exit',proc.returncode,'seconds',round(time.monotonic()-start,3),'stdout bytes',len(out),flush=True)
        for line in err.splitlines():
            if line.startswith(b'dot-oc '):print(line.decode())
        events=[json.loads(line) for line in out.splitlines()]
        print('events',[event['type'] for event in events])
        if baseline:
            assert statuses==[200,200] and fixture.shapes==[(False,True),(True,False)]
        else:
            assert statuses==[200] and fixture.shapes==[(True,False)]
            assert b' stdout_line' in err and b' stop' in err
        assert proc.returncode==0 and [e['type'] for e in events]==['step_start','text','step_finish']
        assert events[1]['part']['text']=='OC074' and events[-1]['part']['reason']=='stop'
        assert not any(e.get('recovered') for e in events)


if __name__=='__main__':
    if [name for _,name in socket.if_nameindex()]!=['lo']:
        raise SystemExit('run under unshare -n with only lo enabled')
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
        asyncio.run(probe(Path(folder)))
