"""One read-only-by-default local page over the dashboard view model: project cards, then the stages of one task.

Loopback GET/HEAD server; a separately authorized lease enables POST /control.
It reads state through dashboard_model.collect, which uses the public Autopilot CLI and exported receipts.
`--snapshot FILE` writes a self-contained page with the model embedded, for sharing or offline review.
"""
import argparse
import secrets
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from sandbox import dashboard_model

PAGE = Path(__file__).with_name('panel') / 'panel.html'
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
       "img-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
LOOPBACK = ('127.0.0.1', 'localhost', '[::1]')


def page(model=None):
    html = PAGE.read_text(encoding='utf-8')
    if model is None:
        return html
    data = json.dumps(model, separators=(',', ':')).replace('</', '<\\/').replace('<!--', '<\\!--')
    return html.replace('<script type="application/json" id="model">null</script>',
                        f'<script type="application/json" id="model">{data}</script>', 1)


class Source:
    """Caches one collect() result briefly so several open tabs do not each run the CLI."""

    def __init__(self, collect, ttl=5.0):
        self.collect, self.ttl, self.lock, self.value, self.at = collect, ttl, threading.Lock(), None, 0.0

    def get(self):
        with self.lock:
            if self.value is None or time.monotonic() - self.at > self.ttl:
                self.value, self.at = self.collect(), time.monotonic()
            return self.value


def handler(source, lease=None):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'DotSandboxPanel'
        sys_version = ''

        def log_message(self, *args):
            pass

        def send(self, code, body, kind):
            data = body.encode('utf-8')
            self.send_response(code)
            for k, v in (('Content-Type', kind), ('Content-Length', str(len(data))), ('Cache-Control', 'no-store'),
                         ('Content-Security-Policy', CSP), ('X-Content-Type-Options', 'nosniff'),
                         ('Referrer-Policy', 'no-referrer'), ('X-Frame-Options', 'DENY'),
                         ('Cross-Origin-Resource-Policy', 'same-origin')):
                self.send_header(k, v)
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)

        def refuse(self, code, text):
            self.send(code, json.dumps({'error': text}), 'application/json')

        def do_GET(self):
            host = (self.headers.get('Host') or '').rsplit(':', 1)[0]
            if host not in LOOPBACK:  # blocks DNS-rebinding pages from reading the model
                return self.refuse(421, 'loopback host required')
            path = self.path.split('?', 1)[0]
            if path in ('/', '/index.html'):
                return self.send(200, page(), 'text/html; charset=utf-8')
            if path == '/model.json':
                auth=self.headers.get_all('Authorization',[])
                if (len(auth)!=1 or time.monotonic()>=self.server.view_until or not auth[0].isascii()
                        or not secrets.compare_digest(auth[0],'Bearer '+self.server.view_key)):
                    return self.refuse(401,'open the current private panel link')
                try:
                    model = source.get()
                except Exception as ex:  # noqa: BLE001 - shown to the owner as an error state, never a traceback
                    return self.refuse(503, f'state unreadable: {type(ex).__name__}')
                return self.send(200, json.dumps(model, separators=(',', ':')), 'application/json')
            return self.refuse(404, 'not found')

        do_HEAD = do_GET

        def not_allowed(self):
            self.send_response(405)
            self.send_header('Allow', 'GET, HEAD')
            self.send_header('Content-Length', '0')
            self.end_headers()

        do_PUT = do_DELETE = do_PATCH = do_OPTIONS = not_allowed

        def do_POST(self):
            if not lease or self.path!='/control':
                return self.not_allowed()
            host = '127.0.0.1:'+str(self.server.server_address[1])
            if (self.headers.get_all('Host') != [host] or self.headers.get_all('Origin') != ['http://'+host]
                    or self.headers.get('Content-Type')!='application/json' or self.headers.get('Transfer-Encoding')
                    or len(self.headers.get_all('Content-Length',[]))!=1):
                return self.refuse(403,'not authorized')
            try:
                n=int(self.headers.get('Content-Length'))
                if not 0<n<=32768:raise ValueError()
                self.connection.settimeout(4)
                doc=json.loads(self.rfile.read(n))
                result=lease.request(self.headers.get('X-Dot-Owner',''),doc)
                with source.lock:source.value=None
                return self.send(200,json.dumps(result),'application/json')
            except PermissionError:
                return self.refuse(403,'denied or expired')
            except Exception:
                return self.refuse(409,'state unavailable or changed; inspect before retry')

    return Handler


def merge(models):
    """Several state roots shown as one page; any unreachable root marks the whole view offline."""
    first = dict(models[0])
    first['projects'] = sorted((p for m in models for p in m['projects']), key=lambda p: p['name'])
    if any(m.get('offline') for m in models):
        first['offline'] = True
    first['generated_ms'] = min(m['generated_ms'] for m in models)
    return first


def serve(collect, port=0, host='127.0.0.1', *, lease=None):
    if host not in ('127.0.0.1', '::1', 'localhost'):
        raise ValueError('the panel listens on loopback only')
    server=ThreadingHTTPServer((host, port), handler(Source(collect),lease))
    server.view_key=secrets.token_urlsafe(32)
    server.view_until=time.monotonic()+3600
    return server


def pool_summary(port,key):
    import http.client
    import re
    conn=http.client.HTTPConnection('127.0.0.1',port,timeout=2)
    try:
        conn.request('GET','/metrics',headers={'Authorization':'Bearer '+key})
        res=conn.getresponse()
        if res.status!=200:return None
        data=json.loads(res.read(262144));rows=[]
        for item in data['nodes'][:64]:
            if not re.fullmatch('[a-zA-Z0-9_-]{1,48}',item['name']):continue
            row={'name':item['name'],'online':item['online'] is True,'active':item['active'] is True}
            for k in ('queued','completed','errors','median_ms','p95_ms','estimate_ms'):
                value=item.get(k);row[k]=value if type(value) is int and 0<=value<10**12 else None
            rows.append(row)
        return rows
    except (OSError,ValueError,TypeError,KeyError,AttributeError,http.client.HTTPException):return None
    finally:conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description='Read-only Dot Sandbox panel on 127.0.0.1.')
    parser.add_argument('--state', type=Path, action='append',
                        help='Autopilot state root (DOT_SANDBOX_AUTOPILOT_ROOT); repeat to show several roots')
    parser.add_argument('--model', type=Path, help='serve a saved view-model JSON instead of live state')
    parser.add_argument('--owner-diff-sha',help='allow only this reviewed export digest')
    parser.add_argument('--owner-memory-id',help='owner-approved project ID in DOT_SANDBOX_MEMORY')
    parser.add_argument('--owner-project',help='optional 15 minute queue control lease for one project')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--snapshot', type=Path, help='write a self-contained page and exit')
    parser.add_argument('--pool-port',type=int,help='Optional local pool; enter a client token privately')
    args = parser.parse_args(argv)
    import os
    state = args.state or ([Path(os.environ['DOT_SANDBOX_AUTOPILOT_ROOT'])]
                           if os.environ.get('DOT_SANDBOX_AUTOPILOT_ROOT') else None)
    if args.model:
        collect = lambda: json.loads(args.model.read_text(encoding='utf-8'))  # noqa: E731
    elif state:
        collect = lambda: merge([dashboard_model.collect(root) for root in state])  # noqa: E731
    else:
        print('Set --state, --model or DOT_SANDBOX_AUTOPILOT_ROOT', file=sys.stderr)
        return 2
    if args.snapshot:
        args.snapshot.write_text(page(collect()), encoding='utf-8')
        print(args.snapshot)
        return 0
    lease=None
    if args.owner_project:
        if args.model or len(state)!=1 or not sys.stdin.isatty():
            parser.error('owner mode needs one real state and a private terminal')
        from sandbox.panel_control import Lease
        import getpass
        notes=None
        if args.owner_memory_id:
            if not os.environ.get('DOT_SANDBOX_MEMORY'):parser.error('memory not configured')
            notes=(os.environ['DOT_SANDBOX_MEMORY'],args.owner_memory_id)
        lease=Lease(state[0],args.owner_project,getpass.getpass('New temporary control key (32+ characters): '),
                    diff_sha=args.owner_diff_sha,notes=notes)
        read=collect
        collect=lambda:dict(read(),control_project=args.owner_project)
    if args.pool_port is not None:
        if not sys.stdin.isatty() or not 1024<=args.pool_port<=65535:parser.error('expected a local pool port and private terminal')
        import getpass
        token=getpass.getpass('Local pool client token: ')
        base_collect=collect
        collect=lambda:dict(base_collect(),pool=pool_summary(args.pool_port,token))
    server = serve(collect, args.port,lease=lease)
    print(f'Local panel: http://127.0.0.1:{server.server_address[1]}/#view={server.view_key}  (private, 1 hour; Ctrl+C to stop)', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
