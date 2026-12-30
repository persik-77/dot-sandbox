"""PDFium text, rasterization, local OCR. No form environment or actions."""
from functools import lru_cache
import math
import re
import subprocess

from document_worker import Invalid


def _tesseract(options, data=b''):
    try:
        return subprocess.run(['tesseract', *options], input=data, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=12, check=True).stdout.decode()
    except FileNotFoundError:
        raise Invalid('scan OCR requires tesseract') from None
    except subprocess.TimeoutExpired:
        raise Invalid('OCR time limit exceeded') from None
    except subprocess.CalledProcessError:
        raise Invalid('scan OCR failed') from None


@lru_cache(maxsize=1)
def _languages():
    return set(_tesseract(['--list-langs']).splitlines())


def _ocr(png, language):
    available = _languages()
    if language == 'auto':
        language = '+'.join(lang for lang in ('eng', 'rus') if lang in available)
    if not language or not set(language.split('+')) <= available:
        raise Invalid('OCR language data unavailable')
    rows = _tesseract(['stdin', 'stdout', '-l', language, '--psm', '6', '-c', 'tessedit_create_tsv=1'], png)
    if not rows.startswith('level\tpage_num\t'):
        raise Invalid('OCR did not produce TSV data')
    lines = {}
    uncertain = False
    for row in rows.splitlines()[1:]:
        fields = row.split('\t', 11)
        if len(fields) == 12 and fields[0] == '5' and fields[11].strip():
            lines.setdefault(tuple(fields[1:5]), []).append(fields[11])
            uncertain |= float(fields[10]) < 45
    return [' '.join(words) for words in lines.values()], uncertain, language


def _normal(text):
    return ' '.join(re.findall(r'\w+', text.casefold()))


def _new_lines(lines, text):
    # OCR sees both the native text and the underlying raster. Drop overlapping
    # complete lines, also when the OCR engine wrapped them differently.
    native = ' ' + _normal(text) + ' '
    rows = {_normal(row) for row in text.splitlines()}
    for line in lines:
        key = _normal(line)
        if not key or f' {key} ' in native:
            continue
        # A scan caption and a native heading may be returned as one OCR
        # line. Remove whole matching spans, not arbitrary substrings.
        words = list(re.finditer(r'\w+', line))
        start = pos = 0
        chunks = []
        while rows and pos < len(words):
            for end in range(min(len(words), pos + 24), pos, -1):
                span = line[words[pos].start():words[end-1].end()]
                if len(span) >= 4 and _normal(span) in rows:
                    chunks.append(line[start:words[pos].start()])
                    start = words[end-1].end()
                    pos = end
                    break
            else:
                pos += 1
        chunks.append(line[start:])
        remaining = ''.join(chunks).strip()
        if _normal(remaining):
            yield remaining


def _page(result, page, number, language, pdfium):
    loc = f'page {number}'
    textpage = page.get_textpage()
    try:
        if textpage.count_chars() > 300000:
            raise Invalid('PDF page text limit exceeded')
        text = textpage.get_text_bounded(errors='replace').replace('\r\n', '\n').strip()
    finally:
        textpage.close()
    bad = '\ufffd' in text or '\x00' in text
    raster = any(page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]))
    if text and not raster and not bad:
        result.add(loc, text)
        return
    width, height = page.get_size()
    if not all(math.isfinite(x) and 0 < x <= 14400 for x in (width, height)):
        raise Invalid('invalid PDF page dimensions')
    bitmap = page.render(scale=min(2.5, 2100 / max(width, height)), may_draw_forms=False)
    try:
        png = result.png(bitmap.to_pil())
    finally:
        bitmap.close()
    lines, uncertain, used = _ocr(png, language)
    extra = '\n'.join(_new_lines(lines, text))
    if extra:
        text += f'\nOCR ({used}):\n{extra}'
    if bad or uncertain or not lines:
        text += '\n[unreadable or uncertain region; verify visually]'
        result.warn(f'{loc}: unreadable or uncertain region')
    result.add(loc, text.strip(), png)


def read_pdf(result, data, language):
    import pypdfium2 as pdfium
    if not data.startswith(b'%PDF-') or not data.rstrip().endswith(b'%%EOF'):
        raise Invalid('damaged PDF')
    try:
        doc = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        if exc.err_code in (pdfium.raw.FPDF_ERR_PASSWORD, pdfium.raw.FPDF_ERR_SECURITY):
            raise Invalid('encrypted PDF') from None
        raise Invalid('damaged PDF') from None
    try:
        if pdfium.raw.FPDF_GetSecurityHandlerRevision(doc) >= 0:
            raise Invalid('encrypted PDF')
        if not pdfium.raw.FPDF_DocumentHasValidCrossReferenceTable(doc):
            raise Invalid('damaged PDF cross-reference table')
        if len(doc) > 300:
            raise Invalid('PDF page limit exceeded')
        for i in range(len(doc)):
            page = doc[i]
            try:
                _page(result, page, i + 1, language, pdfium)
            finally:
                page.close()
    finally:
        doc.close()
