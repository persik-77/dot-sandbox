"""Synthetic PDFs: no downloads or fixture files. All tests run with unittest discovery."""
import io
import os
from pathlib import Path
import unittest
import zlib


def pdf(pages, scan=None):
    """One (optional) text line per page; an optional real raster XObject."""
    def stream(meta, content):
        return (b'<< ' + meta + b' /Length %d >>\nstream\n' % len(content)
                + content + b'\nendstream')

    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'',
               b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    if scan is not None:
        from PIL import Image, ImageDraw, ImageFont
        im = Image.new('L', (1000, 280), 'white')
        font = None
        candidates = ['DejaVuSans.ttf']
        if os.name == 'nt':
            windir = os.environ.get('WINDIR', r'C:\Windows')
            candidates.append(str(Path(windir) / 'Fonts' / 'arial.ttf'))
        for name in candidates:
            try:
                font = ImageFont.truetype(name, 66)
                break
            except OSError:
                font = None
        if font is None:
            raise OSError('cannot open resource')
        ImageDraw.Draw(im).multiline_text((50, 20), scan, fill=0, font=font, spacing=20)
        objects.append(stream(b'/Type /XObject /Subtype /Image /Width 1000 /Height 280 '
                              b'/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode',
                              zlib.compress(im.tobytes())))
    refs = []
    for line in pages:
        idx = len(objects) + 1
        refs.append(b'%d 0 R' % idx)
        content = b'BT /F1 23 Tf 25 300 Td (' + line.encode() + b') Tj ET' if line else b''
        resources = b'/Font << /F1 3 0 R >>'
        if scan is not None:
            resources += b' /XObject << /Im 4 0 R >>'
            content += b'\nq 500 0 0 140 10 40 cm /Im Do Q'
        objects.extend([b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 540 360] /Resources << '
                        + resources + b' >> /Contents %d 0 R >>' % (idx + 1), stream(b'', content)])
    objects[1] = b'<< /Type /Pages /Count %d /Kids [' % len(refs) + b' '.join(refs) + b'] >>'
    data = io.BytesIO(b'')
    data.write(b'%PDF-1.4\n')
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(data.tell())
        data.write(b'%d 0 obj\n' % i + obj + b'\nendobj\n')
    xref = data.tell()
    data.write(b'xref\n0 %d\n0000000000 65535 f \n' % (len(objects) + 1))
    for off in offsets:
        data.write(b'%010d 00000 n \n' % off)
    data.write(b'trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n' %
               (len(objects) + 1, xref))
    return data.getvalue()


class Pdf(unittest.TestCase):
    def setUp(self):
        import documents070
        self.extract = documents070.extract

    def test_text(self):
        result = self.extract('reports/run.pdf', pdf(['ALPHA', 'OMEGA']))
        self.assertEqual(set(result), {'text', 'images', 'warnings'})
        self.assertEqual(result['images'], [])
        for i, line in enumerate(('ALPHA', 'OMEGA'), 1):
            self.assertIn(f'[reports/run.pdf | page {i}]\n{line}', result['text'])

    def test_scan(self):
        result = self.extract('scan.pdf', pdf([''], 'OMEGA 742'))
        self.assertIn('page 1', result['text'])
        self.assertIn('OCR', result['text'])
        self.assertIn('OMEGA 742', result['text'])
        self.assertIn('Vision #1', result['text'])
        self.assertTrue(result['images'][0].startswith(b'\x89PNG\r\n\x1a\n'))

    def test_mixed(self):
        result = self.extract('both.pdf', pdf(['ALPHA'], 'ALPHA\nOMEGA 742'))
        self.assertEqual(result['text'].count('ALPHA'), 1)
        self.assertIn('OMEGA 742', result['text'])
        self.assertEqual(len(result['images']), 1)

    def test_unreadable(self):
        result = self.extract('blank.pdf', pdf([''], ''))
        self.assertIn('unreadable', result['text'])
        self.assertIn('page 1', str(result['warnings']))

    def test_broken_xref(self):
        data = pdf(['ok']).replace(b'xref\n0 6', b'junk\n0 6')
        with self.assertRaisesRegex(ValueError, 'damaged'):
            self.extract('broken.pdf', data)

    def test_bad(self):
        for bad, msg in [(b'%PDF-error', 'damaged'), (pdf(['ok'])[:-15], 'damaged'),
                         (pdf([''] * 301), 'page limit'), (b'x' * (13 << 20), 'size limit')]:
            with self.subTest(msg=msg), self.assertRaisesRegex(ValueError, msg):
                self.extract('bad.pdf', bad)
