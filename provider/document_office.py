"""Read OOXML parts in memory. Never open external targets, execute fields or unpack paths."""
import io
import json
import posixpath
import re
import stat
import xml.etree.ElementTree as ET
import zipfile

from document_worker import Invalid


class _Tree(ET.TreeBuilder):
    def doctype(self, *args):
        raise Invalid('DTD not allowed in Office XML')


def _local(name):
    return name.rsplit('}', 1)[-1]


def attr(node, key, default=''):
    return next((v for k, v in node.attrib.items() if _local(k) == key and
                 (key != 'id' or '}' in k)), default)


class Package:
    def __init__(self, archive, result):
        self.zip = archive
        self.result = result
        files = archive.infolist()
        if len(files) > 1600:
            raise Invalid('Office part count limit exceeded')
        seen = set()
        total = 0
        for f in files:
            name = f.filename.casefold()
            if (name in seen or f.orig_filename != f.filename or '\\' in name or ':' in name or
                    stat.S_ISLNK(f.external_attr >> 16) or any(p in ('', '.', '..') for p in name.rstrip('/').split('/'))):
                raise Invalid('invalid or duplicate Office part path')
            seen.add(name)
            if f.flag_bits & 1:
                raise Invalid('encrypted Office package')
            if f.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise Invalid('unsupported Office compression')
            if 'vbaproject' in name or '/activex/' in name or '/macrosheets/' in name:
                raise Invalid('active content not allowed')
            total += f.file_size
            if f.file_size > 16 << 20 or total > 48 << 20:
                raise Invalid('Office unpacked size limit exceeded')
            if '/embeddings/' in name:
                result.warn('embedded objects omitted')
        if archive.testzip():
            raise Invalid('damaged Office package')
        types = self.xml('[Content_Types].xml', 'Types')
        if any('macroenabled' in n.get('ContentType', '').lower() for n in types):
            raise Invalid('active content not allowed')

    def xml(self, name, expected):
        root = ET.fromstring(self.zip.read(name), parser=ET.XMLParser(target=_Tree()))
        for node in root.iter():
            node.tag = _local(node.tag)
        if root.tag != expected:
            raise Invalid('damaged Office structure')
        return root

    def links(self, part):
        folder, base = posixpath.split(part)
        path = f'{folder}/_rels/{base}.rels'
        links = {}
        if path not in self.zip.namelist():
            return links
        for node in self.xml(path, 'Relationships'):
            key = node.attrib['Id']
            target = node.attrib['Target']
            if key in links:
                raise Invalid('duplicate Office relationship')
            if node.get('TargetMode') == 'External' or ':' in target or target.startswith('//'):
                self.result.warn('external links not followed')
                links[key] = None
                continue
            resolved = posixpath.normpath(posixpath.join(folder, target)).lstrip('/')
            if resolved.startswith('../') or '\\' in target:
                raise Invalid('invalid Office relationship path')
            links[key] = resolved
        return links


def _text(node):
    return ''.join((n.text or '') if n.tag == 't' else '\t' if n.tag == 'tab' else '\n'
                   for n in node.iter() if n.tag in ('t', 'tab', 'br', 'cr'))


def _table(result, node, loc):
    for i, row in enumerate(node.findall('tr'), 1):
        values = ['\n'.join(_text(p) for p in cell.iter('p')) for cell in row.findall('tc')]
        result.add(f'{loc} row {i}', json.dumps(values, ensure_ascii=False))


def _blocks(node, tags):
    for child in node:
        if child.tag in tags:
            yield child
        elif child.tag not in ('del', 'fallback', 'Fallback'):
            yield from _blocks(child, tags)


def _word(pkg):
    part = 'word/document.xml'
    body = pkg.xml(part, 'document').find('body')
    pkg.links(part)
    styles = {}
    if 'word/styles.xml' in pkg.zip.namelist():
        for style in pkg.xml('word/styles.xml', 'styles').findall('style'):
            name = style.find('name')
            if name is not None:
                styles[attr(style, 'styleId')] = attr(name, 'val')
    para = table = 0
    for node in _blocks(body, {'p', 'tbl', 'altChunk'}):
        if node.tag == 'p':
            para += 1
            style = node.find('pPr/pStyle')
            key = attr(style, 'val') if style is not None else ''
            suffix = ' ' + styles.get(key, key) if key else ''
            pkg.result.add(f'paragraph {para}{suffix}', _text(node))
        elif node.tag == 'tbl':
            table += 1
            _table(pkg.result, node, f'table {table}')
        else:
            pkg.result.warn('linked content omitted')
    if body.find('.//drawing') is not None:
        pkg.result.warn('DOCX drawings not rendered')


def _image(pkg, part):
    from PIL import Image
    with Image.open(io.BytesIO(pkg.zip.read(part)), formats=['JPEG', 'PNG', 'WEBP']) as image:
        if image.width * image.height > 12000000 or getattr(image, 'n_frames', 1) != 1:
            raise Invalid('slide image size or frame limit exceeded')
        image.thumbnail((2200, 2200))
        if image.mode in ('RGBA', 'LA', 'P'):
            rgba = image.convert('RGBA')
            image = Image.new('RGB', rgba.size, 'white')
            image.paste(rgba, mask=rgba.getchannel('A'))
        return pkg.result.png(image)


def _shapes(result, loc, root, size):
    # Render only explicit DrawingML geometry and opaque direct RGB fills, never
    # guess the theme, execute an object or present the layer as a full slide.
    canvas = None
    unsupported = f'{loc}: complex or themed graphics not rendered'
    if any(n.tag in ('grpSp', 'cxnSp', 'relIds', 'oleObj', 'custGeom') for n in root.iter()):
        result.warn(unsupported)
    for props in root.findall('.//spTree/sp/spPr'):
        shape = props.find('prstGeom')
        if shape is None:
            continue
        kind = shape.get('prst')
        color = props.find('solidFill/srgbClr')
        transform = props.find('xfrm')
        if (kind not in ('rect', 'ellipse') or color is None or len(color) or
                not re.fullmatch('[0-9A-Fa-f]{6}', color.get('val', '')) or
                transform is None or transform.get('rot', '0') != '0' or size is None or
                transform.find('off') is None or transform.find('ext') is None):
            result.warn(unsupported)
            continue
        width, height = int(size.attrib['cx']), int(size.attrib['cy'])
        off, ext = transform.find('off'), transform.find('ext')
        x, y = int(off.attrib['x']), int(off.attrib['y'])
        w, h = int(ext.attrib['cx']), int(ext.attrib['cy'])
        if not (0 <= x < x + w <= width and 0 <= y < y + h <= height):
            result.warn(unsupported)
            continue
        scale = 1600 / max(width, height)
        from PIL import Image, ImageDraw
        if canvas is None:
            canvas = Image.new('RGB', (max(1, round(width * scale)), max(1, round(height * scale))), 'white')
        draw = ImageDraw.Draw(canvas)
        paint = draw.rectangle if kind == 'rect' else draw.ellipse
        paint(tuple(round(i * scale) for i in (x, y, x + w, y + h)), fill='#' + color.attrib['val'])
    if canvas is not None:
        result.add(loc, 'shape layer only: solid fills on white, no effects or text', result.png(canvas))


def _slides(pkg):
    part = 'ppt/presentation.xml'
    presentation = pkg.xml(part, 'presentation')
    slides = presentation.findall('sldIdLst/sldId')
    if len(slides) > 300:
        raise Invalid('slide count limit exceeded')
    refs = pkg.links(part)
    for i, ref in enumerate(slides, 1):
        slide = refs[attr(ref, 'id')]
        root = pkg.xml(slide, 'sld')
        links = pkg.links(slide)
        loc = f'slide {i}'
        start = len(pkg.result.parts)
        table = 0
        for node in _blocks(root, {'p', 'tbl', 'blip', 'chart', 'graphicFrameData'}):
            if node.tag == 'p':
                pkg.result.add(loc, _text(node))
            elif node.tag == 'tbl':
                table += 1
                _table(pkg.result, node, f'{loc} table {table}')
            elif node.tag == 'blip' and attr(node, 'embed'):
                image = links[attr(node, 'embed')]
                if image and image.lower().endswith(('.png', '.jpeg', '.jpg', '.webp')):
                    pkg.result.add(loc, 'embedded picture', _image(pkg, image))
                else:
                    pkg.result.warn(f'{loc}: unsupported image omitted')
            else:
                pkg.result.warn(f'{loc}: linked or vector graphic not rendered')
        _shapes(pkg.result, loc, root, presentation.find('sldSz'))
        if start == len(pkg.result.parts):
            pkg.result.add(loc, '[no extractable text or image]')
            pkg.result.warn(f'{loc}: no extractable text or image')


def read_office(result, data, ext):
    if data.startswith(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'):
        raise Invalid('encrypted or legacy Office document')
    if not data.startswith(b'PK\x03\x04'):
        raise Invalid('damaged Office package')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        pkg = Package(archive, result)
        if ext == 'docx':
            _word(pkg)
        elif ext == 'pptx':
            _slides(pkg)
        elif ext == 'xlsx':
            from document_tables import workbook
            workbook(pkg)
