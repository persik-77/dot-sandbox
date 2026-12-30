"""Bounded one-document worker. Private protocol: bytes in, JSON + base64 PNGs out."""
import base64
import io
import json
import os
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
        from document_pdf import read_pdf
        read_pdf(result, data, language)
    elif ext in ('csv', 'tsv'):
        from document_tables import delimited
        delimited(result, data, ext)
    elif ext in ('docx', 'pptx', 'xlsx'):
        from document_office import read_office
        read_office(result, data, ext)
    else:
        from document_text import read_text
        read_text(result, data, ext)
    return {'parts': result.parts, 'warnings': result.warnings, 'images': result.images}


def _input(stream, cap):
    if cap is None:
        return stream.read()
    data = stream.read(cap + 1)
    if len(data) > cap:
        raise Invalid('small text input limit exceeded')
    return data


def _limits(ext):
    if sys.platform != 'win32':
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        # Darwin refuses RLIMIT_AS. Only non-expanding plain text formats
        # have a separate, bounded path. No archives, images or PDF here.
        small = False
        try:
            resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
        except ValueError:
            if sys.platform != 'darwin' or ext not in ('csv', 'tsv', 'txt', 'md'):
                raise
            small = True
        resource.setrlimit(resource.RLIMIT_CPU, (32, 34))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
        return 65536 if small else None
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise OSError('job object unavailable')

    class Basic(ctypes.Structure):
        _fields_ = [
            ('PerProcessUserTimeLimit', wintypes.LARGE_INTEGER),
            ('PerJobUserTimeLimit', wintypes.LARGE_INTEGER),
            ('LimitFlags', wintypes.DWORD),
            ('MinimumWorkingSetSize', ctypes.c_size_t),
            ('MaximumWorkingSetSize', ctypes.c_size_t),
            ('ActiveProcessLimit', wintypes.DWORD),
            ('Affinity', ctypes.c_size_t),
            ('PriorityClass', wintypes.DWORD),
            ('SchedulingClass', wintypes.DWORD),
        ]

    class Io(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            'ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
            'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]

    class Extended(ctypes.Structure):
        _fields_ = [
            ('BasicLimitInformation', Basic),
            ('IoInfo', Io),
            ('ProcessMemoryLimit', ctypes.c_size_t),
            ('JobMemoryLimit', ctypes.c_size_t),
            ('PeakProcessMemoryUsed', ctypes.c_size_t),
            ('PeakJobMemoryUsed', ctypes.c_size_t),
        ]

    info = Extended()
    info.BasicLimitInformation.LimitFlags = 0x00000100 | 0x00000002  # process memory and CPU time
    info.BasicLimitInformation.PerProcessUserTimeLimit = 32 * 10_000_000
    info.ProcessMemoryLimit = 512 << 20
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        raise OSError('job limits refused')
    if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
        raise OSError('job assignment refused')


if __name__ == '__main__':
    cap = _limits(sys.argv[1])
    sys.path.insert(0, os.path.dirname(__file__))
    sys.modules['document_worker'] = sys.modules[__name__]
    if len(sys.argv) > 3:
        sys.path.append(sys.argv[3])
    try:
        response = parse(sys.argv[1], _input(sys.stdin.buffer, cap), sys.argv[2])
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