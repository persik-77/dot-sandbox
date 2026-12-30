import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from sandbox import dashboard_panel as dp

FIXTURE = json.loads((Path(__file__).resolve().parents[1] / 'prototypes' / 'fixture.json').read_text())


class Panel(unittest.TestCase):
    def start(self, collect):
        self.server = server = dp.serve(collect)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_address[1]}'

    def call(self, url, method='GET', host=None):
        req = urllib.request.Request(url, method=method)
        req.add_header('Authorization','Bearer '+self.server.view_key)
        if host:
            req.add_header('Host', host)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as ex:
            return ex.code, dict(ex.headers), ex.read()

    def test_get_page_and_model_with_restrictive_headers(self):
        base = self.start(lambda: FIXTURE)
        code, headers, body = self.call(base + '/')
        self.assertEqual(code, 200)
        self.assertIn("default-src 'none'", headers['Content-Security-Policy'])
        self.assertEqual(headers['X-Frame-Options'], 'DENY')
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertIn(b'id="model">null</script>', body)
        code, _, body = self.call(base + '/model.json')
        self.assertEqual((code, json.loads(body)['schema']), (200, 'dot-sandbox.dashboard/1'))

    def test_no_write_methods_and_no_other_paths(self):
        calls = []
        base = self.start(lambda: calls.append(1) or FIXTURE)
        for method in ('POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS'):
            code, headers, _ = self.call(base + '/model.json', method)
            self.assertEqual((code, headers.get('Allow')), (405, 'GET, HEAD'), method)
        for path in ('/../etc/passwd', '/panel.html', '/model.json/x', '/api'):
            self.assertEqual(self.call(base + path)[0], 404, path)
        self.assertEqual(calls, [])

    def test_foreign_host_header_refused(self):
        base = self.start(lambda: FIXTURE)
        self.assertEqual(self.call(base + '/model.json', host='attacker.example:80')[0], 421)
        self.assertEqual(self.call(base + '/model.json', host='localhost:1')[0], 200)

    def test_unreadable_state_is_an_error_state_without_traceback(self):
        def broken():
            raise ValueError('/home/owner/secret path')
        base = self.start(broken)
        code, _, body = self.call(base + '/model.json')
        self.assertEqual(code, 503)
        self.assertNotIn(b'secret', body)
        self.assertIn(b'ValueError', body)

    def test_collect_is_cached_briefly(self):
        calls = []
        base = self.start(lambda: calls.append(1) or FIXTURE)
        for _ in range(3):
            self.call(base + '/model.json')
        self.assertEqual(len(calls), 1)

    def test_no_anonymous_or_expired_read(self):
        calls=[]
        base=self.start(lambda: calls.append(1) or FIXTURE)
        for method in ('GET','HEAD'):
            with self.assertRaises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(urllib.request.Request(base+'/model.json',method=method),timeout=3)
            self.assertEqual(err.exception.code,401)
        self.server.view_until=0
        self.assertEqual(self.call(base+'/model.json')[0],401)
        self.assertFalse(calls)

    def test_loopback_only(self):
        with self.assertRaises(ValueError):
            dp.serve(lambda: FIXTURE, host='0.0.0.0')

    def test_snapshot_embeds_model_safely(self):
        model = dict(FIXTURE, projects=[dict(FIXTURE['projects'][0], name='</script><script>alert(1)</script>')])
        html = dp.page(model)
        start = html.index('id="model">') + len('id="model">')
        embedded = html[start:html.index('</script>', start)]
        self.assertNotIn('</', embedded)
        self.assertEqual(json.loads(embedded.replace('<\\/', '</'))['projects'][0]['name'], model['projects'][0]['name'])

    def test_page_builds_dom_with_text_only(self):
        html = dp.page()
        script = html[html.index("'use strict'"):]
        for sink in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval(', 'new Function'):
            self.assertNotIn(sink, script)
        for state in ('No projects yet', 'Cannot read Autopilot state', 'not reachable', 'older than a minute', 'All projects'):
            self.assertIn(state, html)


if __name__ == '__main__':
    unittest.main()
