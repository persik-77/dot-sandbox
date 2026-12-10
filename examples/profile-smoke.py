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


if __name__ == '__main__':
    {'python-tests': python_tests, 'pdf-ocr': pdf}[sys.argv[1]]()