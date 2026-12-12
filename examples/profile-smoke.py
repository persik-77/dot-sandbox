"""Run inside the selected offline profile; no project data required."""
from pathlib import Path
import subprocess
import sys


def pdf():
    stream = b'BT /F1 48 Tf 75 440 Td (SANDBOX CHECK) Tj ET'
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>',
               b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources'
               b' << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
               b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
               b'<< /Length %d >>\nstream\n' % len(stream) + stream + b'\nendstream']
    out = bytearray(b'%PDF-1.4\n')
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += b'%d 0 obj\n' % i + obj + b'\nendobj\n'
    start = len(out)
    out += b'xref\n0 6\n0000000000 65535 f \n'
    for offset in offsets:
        out += b'%010d 00000 n \n' % offset
    out += b'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n' % start
    Path('/tmp/demo.pdf').write_bytes(out)
    subprocess.run(['pdftoppm', '-r', '110', '-singlefile', '-png', '/tmp/demo.pdf', '/tmp/page'], check=True)
    text = subprocess.check_output(['tesseract', '/tmp/page.png', 'stdout', '-l', 'eng'], text=True)
    assert 'SANDBOX CHECK' in text, repr(text)
    print('pdf-ocr: rendered a PDF and recognized its text')


def python_tests():
    source = Path('/tmp/test_demo.py')
    source.write_text('def test_addition():\n    assert 3 + 5 == 8\n')
    subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', str(source)], check=True)


def build(example):
    import json
    import shutil
    path = Path('/tmp') / example
    shutil.copytree(Path('/opt/examples') / example, path)
    cache = Path('/opt/dot-web')
    def dependencies(folder):
        return json.loads((folder/'package.json').read_bytes())['dependencies']
    if dependencies(path) != dependencies(cache):
        raise ValueError('Example needs a different dependency cache')
    (path/'node_modules').symlink_to(cache/'node_modules', target_is_directory=True)
    subprocess.run(['npm','--offline','run','build'], cwd=path, check=True)
    if not (path/'dist/index.html').is_file() or not list((path/'dist/assets').glob('*.js')):
        raise ValueError('Vite did not produce the application')
    return path


def browser(path):
    import threading
    from http.server import ThreadingHTTPServer
    sys.path.insert(0,str(path))
    from api import Handler
    os.chdir(path)
    with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
        worker = threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            subprocess.run(['node','--v8-pool-size=1','-e', '''
const {chromium} = require('playwright');
(async () => {
  const browser = await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH,
    headless:true, args:['--disable-dev-shm-usage','--renderer-process-limit=1',
      '--num-raster-threads=1','--disable-gpu','--js-flags=--single-threaded-gc']});
  try {
    const page = await browser.newPage({viewport:{width:640,height:480}});
    page.setDefaultTimeout(10000);
    await page.goto(process.argv[1]);
    await page.fill('input','21');
    await page.click('button');
    await page.waitForFunction(() => document.querySelector('output').textContent === '42');
  } finally { await browser.close(); }
})().catch(err => {console.error(err); process.exitCode = 1;});
''', 'http://127.0.0.1:%s/' % server.server_port],check=True,timeout=45)
        finally:
            server.shutdown()
            worker.join()


if __name__ == '__main__':
    import os
    import sqlite3
    if os.getuid()!=65532:
        raise SystemExit("Expected the offline executor UID")
    profile = sys.argv[1]
    if profile in {"python-tests","python","telegram","fullstack"}:
        python_tests()
    if profile in {"python","telegram","fullstack"}:
        subprocess.run(['ruff','check','--no-cache','/tmp/test_demo.py'],check=True)
        subprocess.run(['mypy','--no-incremental','--cache-dir=/dev/null','/tmp/test_demo.py'],check=True)
    if profile=="telegram":
        import aiogram, pyrogram, redis
    if profile in {"javascript","typescript","frontend","browser","fullstack"}:
        subprocess.run(["node","-e","if (2+2 !== 4) process.exit(1)"],check=True)
        for tool in ("npm","pnpm"):
            subprocess.run([tool,"--version"],check=True)
    if profile in {"typescript","frontend","browser","fullstack"}:
        Path('/tmp/demo.test.ts').write_text('test("sum", () => expect(21*2).toBe(42));')
        Path('/tmp/demo.ts').write_text('const n: number = 42;')
        subprocess.run(['tsc','--noEmit','demo.ts'],cwd='/tmp',check=True)

        subprocess.run(['eslint','--no-config-lookup','--stdin'],input=b'const n = 42;',cwd='/tmp',check=True)
        subprocess.run(['vitest','run','--globals','--maxWorkers=1','--minWorkers=1','demo.test.ts'],cwd='/tmp',check=True)
    if profile in {"frontend","browser","fullstack"}:
        subprocess.run(["node","-e","for (const n of ['react','react-dom','next','vite']) require.resolve(n)"],check=True)
        build('react')
        web = build('fullstack')
    if profile in {"browser","fullstack"}:
        subprocess.run([sys.executable,'-B','-m','unittest','-v'],cwd=web,check=True)
        browser(web)
    if profile=="go":
        subprocess.run(['/opt/go-probe','-test.v'],check=True)
    if profile=="rust":
        subprocess.run(['/opt/rust-probe'],check=True)
    if profile=="database":
        assert subprocess.check_output(["sqlite3",":memory:","SELECT 21*2;"]).strip()==b"42"
    if profile=="pdf-ocr":
        pdf()
    if profile not in {"python-tests","python","telegram","javascript","typescript","frontend",
                       "browser","fullstack","go","rust","database","pdf-ocr"}:
        raise SystemExit("Unknown profile")