"""Bounded one-document worker. Private protocol: bytes in, JSON + base64 PNGs out."""
import base64
import io
import json
import os
import resource
import sys


class Invalid(ValueError):
    """Only constant, non-content error messages may cross the worker boundary."""


class Parts:
    def __init__(self):
        self.parts = []
        self.images = []
        self.warnings = []
        self.size = self.pixels = self.image_size = 0

    def warn(self, message):
        if message not in self.warnings:
            if len(self.warnings) >= 300:
                raise Invalid('document warning limit exceeded')
            self.warnings.append(message)

    def add(self, loc, text, image=None):
        self.size += len(loc.encode()) + len(text.encode()) + 32
        if self.size > 4 << 20 or len(self.parts) >= 20000:
            raise Invalid('document extracted size limit exceeded')
        ref = None
        if image is not None:
            self.image_size += len(image)
            if len(self.images) >= 12 or self.image_size > 16 << 20:
                raise Invalid('document image limit exceeded')
            self.images.append(base64.b64encode(image).decode('ascii'))
            ref = len(self.images)
        self.parts.append((loc, text, ref))

    def png(self, im):
        self.pixels += im.width * im.height
        if self.pixels > 48000000:
            raise Invalid('document pixel limit exceeded')
        buffer = io.BytesIO()
        pixels = im.convert('RGB')
        pixels.info.clear()  # Never forward EXIF, ICC or other source metadata.
        pixels.save(buffer, format='PNG')
        return buffer.getvalue()


def parse(ext, data, language):
    result = Parts()
    if ext == 'pdf':
        from doc070_pdf import read_pdf
        read_pdf(result, data, language)
    elif ext in ('csv', 'tsv'):
        from doc070_tables import delimited
        delimited(result, data, ext)
    elif ext in ('docx', 'pptx', 'xlsx'):
        from doc070_office import read_office
        read_office(result, data, ext)
    else:
        from doc070_text import read_text
        read_text(result, data, ext)
    return {'parts': result.parts, 'warnings': result.warnings, 'images': result.images}


if __name__ == '__main__':
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (32, 34))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    sys.path.insert(0, os.path.dirname(__file__))
    sys.modules['doc070_worker'] = sys.modules[__name__]
    if len(sys.argv) > 3:
        sys.path.append(sys.argv[3])
    try:
        response = parse(sys.argv[1], sys.stdin.buffer.read(), sys.argv[2])
        output = json.dumps(response, ensure_ascii=False).encode()
    except Invalid as exc:
        output = json.dumps({'error': str(exc)}).encode()
    except ImportError:
        output = b'{"error":"missing document parser dependency"}'
    except MemoryError:
        output = b'{"error":"document memory limit exceeded"}'
    except Exception:
        output = b'{"error":"damaged or invalid document"}'
    sys.stdout.buffer.write(output)
