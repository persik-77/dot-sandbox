"""Bounded local MP4 preparation. No paths, subprocess diagnostics or URLs from callers."""
import base64
import json
import math
import os
import subprocess
import sys
import tempfile
from fractions import Fraction

from vision_https import VisionError

MAX_BYTES = 12 * 1024**2
MAX_SECONDS = 12
MAX_FRAMES = 360
MAX_PIXELS = 1280 * 720
_PREFIX = 'data:video/mp4;base64,'
_BAD = 'invalid or unsupported MP4 or media limit exceeded'


def _require(ok):
    if not ok:
        raise VisionError(_BAD)


def decode(uri):
    _require(type(uri) is str and uri.startswith(_PREFIX) and
             len(uri) <= len(_PREFIX) + 4 * ((MAX_BYTES + 2) // 3))
    try:
        raw = base64.b64decode(uri[len(_PREFIX):], validate=True)
    except ValueError:
        raise VisionError(_BAD) from None
    _container(raw)
    return raw


def _container(raw):
    # Deliberately narrow: a single, complete, non-fragmented MP4. Reject
    # concatenations, zero-sized boxes, truncation and arbitrary trailers.
    _require(20 <= len(raw) <= MAX_BYTES and raw[4:8] == b'ftyp' and
             raw[8:12] in (b'isom', b'iso2', b'mp41', b'mp42', b'avc1'))
    pos = 0
    boxes = []
    while pos < len(raw):
        n = int.from_bytes(raw[pos:pos + 4], 'big')
        kind = raw[pos + 4:pos + 8]
        _require(8 <= n <= len(raw) - pos and len(boxes) < 32 and
                 kind in (b'ftyp', b'free', b'moov', b'mdat', b'skip', b'wide'))
        boxes.append(kind)
        pos += n
    _require(all(boxes.count(k) == 1 for k in (b'ftyp', b'moov', b'mdat')))


def _ramfile():
    if sys.platform == 'darwin':
        return tempfile.TemporaryFile(mode='w+b')
    # Some portable CPython builds omit os.memfd_create even on Linux.
    if hasattr(os, 'memfd_create'):
        fd = os.memfd_create('media_input')
    else:
        import ctypes
        create = ctypes.CDLL(None).memfd_create
        create.argtypes = (ctypes.c_char_p, ctypes.c_uint)
        create.restype = ctypes.c_int
        fd = create(b'media_input', 1)  # MFD_CLOEXEC
        _require(fd >= 0)
    return os.fdopen(fd, 'w+b')


def _run(raw, tool, args, limit):
    # Seekable RAM descriptors also support ordinary phone clips with moov
    # after mdat. No network protocols, aliases, playlists or external tracks.
    try:
        with _ramfile() as source, _ramfile() as output, _ramfile() as errors:
            source.write(raw)
            source.seek(0)
            # Bound FFmpeg worker stacks and allocator arenas within the existing AS limit.
            command = ['/usr/bin/prlimit', '--cpu=8', '--as=536870912', '--core=0', '--stack=8388608',
                       '--fsize=' + str(limit), '--', '/usr/bin/' + tool, '-v', 'error',
                       '-max_alloc', '33554432', '-threads', '1', '-max_pixels', str(MAX_PIXELS),
                       '-protocol_whitelist', 'file', '-enable_drefs', '0', '-use_absolute_path', '0',
                       '-max_streams', '2', '-codec_whitelist', 'h264,aac', '-f', 'mov',
                       '-i', '/proc/self/fd/0', *args]
            if sys.platform == 'darwin':
                # Avoid preexec_fn in the threaded Provider. Apply limits before
                # exec and refuse decoding if the OS cannot enforce them.
                executable = next((p + tool for p in ('/opt/homebrew/bin/', '/usr/local/bin/')
                                   if os.path.isfile(p + tool) and os.access(p + tool, os.X_OK)), None)
                _require(executable is not None)
                worker = ("import os,resource as r,sys\n"
                          "for key,n in [(r.RLIMIT_CPU,8),(r.RLIMIT_CORE,0),(r.RLIMIT_FSIZE,int(sys.argv[1])),"
                          "(r.RLIMIT_STACK,8388608)]:\n"
                          "    cap=r.getrlimit(key)[1]\n"
                          "    lim=n if cap==r.RLIM_INFINITY else min(cap,n)\n"
                          "    try: r.setrlimit(key,(lim,lim))\n"
                          "    except (ValueError, OSError): raise SystemExit(78)\n"
                          "cap=r.getrlimit(r.RLIMIT_AS)[1]\n"
                          "lim=536870912 if cap==r.RLIM_INFINITY else min(cap,536870912)\n"
                          "try:\n"
                          "    r.setrlimit(r.RLIMIT_AS,(lim,lim))\n"
                          "except (ValueError, OSError):\n"
                          "    raise SystemExit(78)\n"
                          "import mmap,errno\n"
                          "try: mapping=mmap.mmap(-1,536870912+4096,access=mmap.ACCESS_WRITE)\n"
                          "except OSError as exc:\n"
                          "    if exc.errno!=errno.ENOMEM: raise\n"
                          "else:\n"
                          "    mapping.close()\n"
                          "    raise SystemExit(78)\n"
                          "os.execv(sys.argv[2],sys.argv[2:])")
                flags = [x.replace('/proc/self/fd/', '/dev/fd/') for x in command[command.index('--')+2:]]
                command = [sys.executable, '-ISB', '-c', worker, str(limit), executable, *flags]
            try:
                subprocess.run(command, stdin=source, stdout=output, stderr=errors, timeout=10,
                               check=True, env={'LC_ALL': 'C', 'MALLOC_ARENA_MAX': '1', 'OMP_NUM_THREADS': '1', 'OPENBLAS_NUM_THREADS': '1'})
            except subprocess.CalledProcessError as ex:
                if sys.platform == 'darwin' and ex.returncode == 78:
                    raise VisionError('Darwin 512 MiB memory ceiling unavailable') from None
                raise
            _require(os.fstat(errors.fileno()).st_size == 0)
            _require(0 < os.fstat(output.fileno()).st_size <= limit)
            output.seek(0)
            return output.read(limit)
    except VisionError:
        raise
    except (AttributeError, ImportError, OSError, subprocess.SubprocessError):
        raise VisionError('MP4 processing unavailable or rejected') from None


def _probe(raw, sound):
    # Decode, not just container headers: require real frames of every claimed
    # type, bounded presentation times and invariant dimensions/sample layout.
    fields = ('format=duration:stream=codec_name,codec_type,width,height,avg_frame_rate,'
              'duration,channels,sample_rate,nb_frames:stream_disposition=attached_pic:stream_side_data_list:'
              'frame=media_type,width,height,best_effort_timestamp_time,channels,nb_samples')
    info = json.loads(_run(raw, 'ffprobe', ['-show_entries', fields, '-of', 'json'], 512 * 1024))
    streams = info['streams']
    _require(len(streams) == 1 + sound and 0 < float(info['format']['duration']) <= MAX_SECONDS)
    video, = [s for s in streams if s['codec_type'] == 'video']
    w, h = video['width'], video['height']
    _require(video['codec_name'] == 'h264' and not video['disposition']['attached_pic'] and
             0 < min(w, h) <= 720 and max(w, h) <= 1280 and w * h <= MAX_PIXELS and
             0 < Fraction(video['avg_frame_rate']) <= 30 and
             0 < float(video['duration']) <= MAX_SECONDS and 2 <= int(video['nb_frames']) <= MAX_FRAMES)
    rate = channels = 0
    if sound:
        audio, = [s for s in streams if s['codec_type'] == 'audio']
        rate, channels = int(audio['sample_rate']), audio['channels']
        _require(audio['codec_name'] == 'aac' and 8000 <= rate <= 48000 and
                 channels in (1, 2) and 0 < float(audio['duration']) <= MAX_SECONDS)
    times = []
    samples = 0
    for frame in info['frames']:
        pts = float(frame['best_effort_timestamp_time'])
        _require(0 <= pts < MAX_SECONDS)
        if frame['media_type'] == 'video':
            _require((frame['width'], frame['height']) == (w, h) and (not times or pts > times[-1]))
            times.append(pts)
        else:
            _require(sound and frame['media_type'] == 'audio' and frame['channels'] == channels
                     and 0 < frame['nb_samples'] <= 2048)
            samples += frame['nb_samples']
    _require(len(times) == int(video['nb_frames']))
    if sound:
        _require(0 < samples <= MAX_SECONDS * rate + 2048)
    # ffmpeg autorotates on decode, whereas ffprobe reports coded dimensions.
    # A quarter turn preserves byte count but changes raw RGB row boundaries.
    for side in video.get('side_data_list', []):
        angle = side.get('rotation', 0)
        _require(angle in (0, 90, -90, 180, -180))
        if abs(angle) == 90:
            w, h = h, w
    return w, h, times


def _guest(raw, sound, extract):
    """Decode in the owner's Linux VM, under the same limits, if one is set up."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.append(root)
    try:
        from vmhost import VMError, cli, guest, workers
    except ImportError:
        return None
    try:
        vm = guest.Guest(cli.backend(cli.host()))
        vm.backend.check()
    except VMError:
        return None
    try:
        return workers.mp4(vm, raw, sound, extract)
    except (VMError, ValueError, KeyError, TypeError) as exc:
        raise VisionError(str(exc) if getattr(exc, 'code', '') == 'media'
                          else 'MP4 processing unavailable or rejected') from None


def prepare(raw, sound, *, extract=False):
    """Return (MP4 bytes, ()) or (ordered PNG data URIs, source presentation ms)."""
    _container(raw)
    _require(type(sound) is bool)
    if sys.platform in ('darwin', 'win32') and (decoded := _guest(raw, sound, extract)) is not None:
        return decoded
    if sys.platform == 'darwin':
        raise VisionError('Darwin 512 MiB memory ceiling unavailable')
    if sys.platform != 'linux':
        raise VisionError('MP4 requires a bounded Linux decoder')
    try:
        w, h, times = _probe(raw, sound)
        if not extract:
            # Drop container/stream tags and chapters, not codec-level side data.
            args = ['-map', '0:v:0'] + (['-map', '0:a:0'] if sound else [])
            data = _run(raw, 'ffmpeg', [*args, '-map_metadata', '-1', '-map_metadata:s', '-1', '-map_chapters', '-1',
                        '-c', 'copy', '-movflags', '+faststart', '-y', '-f', 'mp4', '/proc/self/fd/1'], MAX_BYTES)
            _container(data)
            _require(_probe(data, sound) == (w, h, times))
            return data, ()
        from PIL import Image
        import io
        count = min(6, len(times))
        indices = [i * (len(times) - 1) // (count - 1) for i in range(count)]
        select = 'select=' + '+'.join(f'eq(n\\,{n})' for n in indices)
        size = w * h * 3
        pixels = _run(raw, 'ffmpeg', ['-filter_threads', '1', '-map', '0:v:0', '-an',
                      '-vf', select, '-vsync', '0', '-pix_fmt', 'rgb24', '-threads', '1',
                      '-f', 'rawvideo', 'pipe:1'], size * count + 1)
        _require(len(pixels) == size * count)
        urls = []
        for start in range(0, len(pixels), size):
            image = Image.frombytes('RGB', (w, h), pixels[start:start + size])
            image.thumbnail((768, 768))
            out = io.BytesIO()
            image.save(out, 'PNG')
            urls.append('data:image/png;base64,' + base64.b64encode(out.getvalue()).decode('ascii'))
        return urls, tuple(math.floor(times[n] * 1000) for n in indices)
    except VisionError:
        raise
    except (ValueError, KeyError, TypeError, ArithmeticError, ImportError, OSError):
        raise VisionError(_BAD) from None
