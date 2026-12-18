import io
import unittest
import zipfile

from documents070 import extract


def package(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        for name, value in files.items():
            z.writestr(name, value)
    return out.getvalue()


def rels(*targets):
    return ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
            ''.join(f'<Relationship Id="rId{i}" Target="{target}"/>'
                    for i, target in enumerate(targets, 1)) + '</Relationships>')


def word(content):
    return '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + content + '</w:body></w:document>'


class Office(unittest.TestCase):
    def test_docx(self):
        para = '<w:p><w:r><w:t>{}</w:t></w:r></w:p>'
        doc = word('<w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>Deploy</w:t></w:r></w:p>'
                   + para.format('before') + '<w:tbl><w:tr><w:tc>' + para.format('foo') +
                   '</w:tc><w:tc>' + para.format('bar') + '</w:tc></w:tr></w:tbl>' + para.format('after'))
        text = extract('plan.docx', package({'word/document.xml': doc}))['text']
        markers = ['[plan.docx | paragraph 1', 'Heading2', 'Deploy', 'before', 'table 1 row 1',
                   'foo', 'bar', 'paragraph 3', 'after']
        offsets = [text.index(m) for m in markers]
        self.assertEqual(offsets, sorted(offsets))

    def test_pptx(self):
        from PIL import Image
        out = io.BytesIO()
        Image.new('RGB', (12, 12), 'red').save(out, 'JPEG', icc_profile=b'synthetic-private')
        ns = ('xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
              'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
              'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"')
        slide = '<p:sld ' + ns + '><p:cSld><p:spTree>{}</p:spTree></p:cSld></p:sld>'
        para = '<a:p><a:r><a:t>{}</a:t></a:r></a:p>'
        files = {'ppt/presentation.xml': '<p:presentation ' + ns + '><p:sldIdLst><p:sldId id="256" r:id="rId2"/><p:sldId id="257" r:id="rId1"/></p:sldIdLst></p:presentation>',
                 'ppt/_rels/presentation.xml.rels': rels('slides/slide1.xml', 'slides/slide2.xml'),
                 'ppt/slides/slide2.xml': slide.format(para.format('intro') + '<a:tbl><a:tr><a:tc>' + para.format('item') + '</a:tc></a:tr></a:tbl>'),
                 'ppt/slides/slide1.xml': slide.format(para.format('endnote') + '<p:pic><a:blip r:embed="rId1"/></p:pic>'),
                 'ppt/slides/_rels/slide1.xml.rels': rels('../media/image1.jpg'),
                 'ppt/media/image1.jpg': out.getvalue()}
        result = extract('talk.pptx', package(files))
        text = result['text']
        self.assertIn('[talk.pptx | slide 1', text)
        self.assertIn('slide 1 table 1 row 1', text)
        self.assertLess(text.index('intro'), text.index('item'))
        self.assertLess(text.index('item'), text.index('slide 2'))
        self.assertLess(text.index('endnote'), text.index('Vision #1'))
        self.assertTrue(result['images'][0].startswith(b'\x89PNG'))
        with Image.open(io.BytesIO(result['images'][0])) as image:
            self.assertNotIn('icc_profile', image.info)
            self.assertGreater(image.tobytes()[0], 240)

    def test_native_slide_graphics(self):
        from PIL import Image
        presentation = ('<presentation xmlns:r="urn:r"><sldIdLst><sldId r:id="rId1"/></sldIdLst>'
                        '<sldSz cx="10000" cy="5000"/></presentation>')
        slide = ('<sld><spTree><sp><spPr><xfrm><off x="5000" y="0"/><ext cx="5000" cy="5000"/></xfrm>'
                 '<prstGeom prst="ellipse"/><solidFill><srgbClr val="008000"/></solidFill>'
                 '</spPr><txBody><p><t>Hello</t></p></txBody></sp></spTree></sld>')
        files = {'ppt/presentation.xml': presentation, 'ppt/_rels/presentation.xml.rels': rels('slides/one.xml'),
                 'ppt/slides/one.xml': slide}
        result = extract('shapes.pptx', package(files))
        self.assertIn('Hello', result['text'])
        self.assertIn('Vision #1', result['text'])
        self.assertIn('shape layer', result['text'])
        with Image.open(io.BytesIO(result['images'][0])) as im:
            self.assertEqual(im.getpixel((im.width * 3 // 4, im.height // 2)), (0, 128, 0))
            self.assertEqual(im.getpixel((im.width // 4, im.height // 2)), (255, 255, 255))
        files['ppt/slides/one.xml'] = slide.replace('ellipse', 'unsupported')
        result = extract('other.pptx', package(files))
        self.assertEqual(result['images'], [])
        self.assertIn('not rendered', str(result['warnings']))

    def test_section_retrieval(self):
        doc = word('<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Rollback</w:t></w:r></w:p>'
                   '<w:p><w:r><w:t>marker_93</w:t></w:r></w:p><w:p><w:r><w:t>LATER_UNRELATED_SECTION</w:t></w:r></w:p>')
        text = extract('plan.docx', package({'word/document.xml': doc}), query='marker_93', limit=1)['text']
        self.assertIn('Rollback', text)
        self.assertIn('paragraph 2', text)
        self.assertNotIn('LATER_UNRELATED_SECTION', text)

    def test_reject_unsafe(self):
        good = {'word/document.xml': word('<w:p/>')}
        for bad, msg in [(b'PKfake','damaged'), (b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1', 'encrypted'),
                         (package({**good, '../oops': 'x'}), 'path'),
                         (package({**good, 'word/vbaProject.bin': b'x'}), 'active'),
                         (package({'word/document.xml': '<!DOCTYPE x [<!ENTITY z SYSTEM "file:///not-a-file">]>' + word('&z;')}), 'DTD'),
                         (package({**good, 'word/media/big': b'0' * (17 << 20)}), 'size limit'),
                         (package({'word/document.xml': '<bad>'}), 'damaged')]:
            with self.subTest(msg=msg), self.assertRaisesRegex(ValueError, msg):
                extract('x.docx', bad)
