"""Native Darwin process and socket identity. No /proc and no lsof."""
import ctypes
import os
import socket
import struct
from pathlib import Path

PROC_UID_ONLY = 4
PROC_PIDLISTFDS = 1
PROC_PIDTBSDINFO = 3
PROC_PIDFDVNODEPATHINFO = 2
PROC_PIDFDSOCKETINFO = 3
PROX_FDTYPE_VNODE = 1
PROX_FDTYPE_SOCKET = 2
SOCKINFO_TCP = 2
TSI_S_LISTEN = 1
INI_IPV4 = 0x1

_BSD = 136
_FDINFO = 8
_SOCK = 792
_VNODE = 1200
_PSI = 24
_KIND = 232
_PROTO = 240
_LPORT = 4
_VFLAG = 24
_LADDR = 48
_STATE = 80
_VPATH = 176
_UID = 20
_START = 120
_STARTU = 128


class _Lib:
    def __init__(self):
        self.proc = ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True)
        self.proc.proc_listpids.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
        self.proc.proc_listpids.restype = ctypes.c_int
        self.proc.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        self.proc.proc_pidinfo.restype = ctypes.c_int
        self.proc.proc_pidfdinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        self.proc.proc_pidfdinfo.restype = ctypes.c_int
        self.proc.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        self.proc.proc_pidpath.restype = ctypes.c_int
        self.libc = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
        self.libc.sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                                     ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
        self.libc.sysctl.restype = ctypes.c_int


_LIB = None


def lib():
    global _LIB
    if _LIB is None:
        _LIB = _Lib()
    return _LIB


def uid_pids():
    buf = (ctypes.c_int * 16384)()
    n = lib().proc.proc_listpids(PROC_UID_ONLY, os.getuid(), buf, ctypes.sizeof(buf))
    if n <= 0:
        return []
    return [buf[i] for i in range(n // 4) if buf[i] > 0]


def bsd(pid):
    buf = ctypes.create_string_buffer(_BSD)
    n = lib().proc.proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, buf, _BSD)
    if n != _BSD:
        return None
    raw = buf.raw
    return {
        'pid': struct.unpack_from('<I', raw, 12)[0],
        'uid': struct.unpack_from('<I', raw, _UID)[0],
        'start': '%d.%d' % (struct.unpack_from('<Q', raw, _START)[0], struct.unpack_from('<Q', raw, _STARTU)[0]),
    }


def identity(pid):
    if type(pid) is not int or pid < 2:
        return None
    info = bsd(pid)
    if info is None or info['uid'] != os.getuid() or info['pid'] != pid:
        return None
    return info['start']


def argv(pid):
    """Read argv of one already identified PID. Not a process scan."""
    mib = (ctypes.c_int * 3)(1, 49, pid)
    size = ctypes.c_size_t(0)
    if lib().libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or size.value < 4:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if lib().libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
        return None
    raw = buf.raw[:size.value]
    argc = struct.unpack_from('i', raw, 0)[0]
    if argc < 1 or argc > 4096:
        return None
    rest = raw[4:]
    end = rest.find(b'\0')
    if end < 0:
        return None
    rest = rest[end:].lstrip(b'\0')
    args = []
    for _ in range(argc):
        end = rest.find(b'\0')
        if end < 0:
            return None
        args.append(rest[:end])
        rest = rest[end + 1:]
    return args


def pid_path(pid):
    buf = ctypes.create_string_buffer(4096)
    n = lib().proc.proc_pidpath(pid, buf, 4096)
    if n <= 0:
        return None
    return Path(buf.value.decode()).resolve(strict=True)


def _fds(pid):
    nbytes = lib().proc.proc_pidinfo(pid, PROC_PIDLISTFDS, 0, None, 0)
    if nbytes <= 0:
        return b'', 0
    fdbuf = ctypes.create_string_buffer(nbytes)
    got = lib().proc.proc_pidinfo(pid, PROC_PIDLISTFDS, 0, fdbuf, nbytes)
    if got <= 0:
        return b'', 0
    return fdbuf.raw, got


def listeners(port, peer=0):
    found = []
    for pid in uid_pids():
        info = bsd(pid)
        if info is None or info['uid'] != os.getuid():
            continue
        raw, got = _fds(pid)
        for i in range(got // _FDINFO):
            fd, fdtype = struct.unpack_from('<iI', raw, i * _FDINFO)
            if fdtype != PROX_FDTYPE_SOCKET:
                continue
            sbuf = ctypes.create_string_buffer(_SOCK)
            sr = lib().proc.proc_pidfdinfo(pid, fd, PROC_PIDFDSOCKETINFO, sbuf, _SOCK)
            if sr != _SOCK:
                continue
            blob = sbuf.raw
            if struct.unpack_from('<i', blob, _PSI + _KIND)[0] != SOCKINFO_TCP:
                continue
            tcp = _PSI + _PROTO
            lport = socket.ntohs(struct.unpack_from('<i', blob, tcp + _LPORT)[0] & 0xffff)
            state = struct.unpack_from('<i', blob, tcp + _STATE)[0]
            if peer:
                # Darwin in_sockinfo stores the foreign port and address before the local ones.
                remote = socket.ntohs(struct.unpack_from('<I', blob, tcp)[0] & 0xffff)
                if remote != peer or blob[tcp + 44:tcp + 48] != socket.inet_aton('127.0.0.1'):
                    continue
            if state != (4 if peer else TSI_S_LISTEN) or lport != port:
                continue
            found.append({
                'pid': pid,
                'uid': info['uid'],
                'start': info['start'],
                'vflag': blob[tcp + _VFLAG],
                'addr': blob[tcp + _LADDR + 12: tcp + _LADDR + 16],
                'port': lport,
            })
    return found


def holds_under(pid, profile):
    prefix = str(Path(profile).resolve(strict=True))
    raw, got = _fds(pid)
    for i in range(got // _FDINFO):
        fd, fdtype = struct.unpack_from('<iI', raw, i * _FDINFO)
        if fdtype != PROX_FDTYPE_VNODE:
            continue
        buf = ctypes.create_string_buffer(_VNODE)
        n = lib().proc.proc_pidfdinfo(pid, fd, PROC_PIDFDVNODEPATHINFO, buf, _VNODE)
        if n <= 0:
            continue
        opened = buf.raw[_VPATH:_VPATH + 1024].split(b'\0', 1)[0].decode('utf-8', 'replace')
        if opened == prefix or opened.startswith(prefix + '/'):
            return True
    return False


def holds_path(pid, path):
    target = str(Path(path).resolve(strict=True))
    raw, got = _fds(pid)
    for i in range(got // _FDINFO):
        fd, fdtype = struct.unpack_from('<iI', raw, i * _FDINFO)
        if fdtype != PROX_FDTYPE_VNODE:
            continue
        buf = ctypes.create_string_buffer(_VNODE)
        n = lib().proc.proc_pidfdinfo(pid, fd, PROC_PIDFDVNODEPATHINFO, buf, _VNODE)
        if n <= 0:
            continue
        opened = buf.raw[_VPATH:_VPATH + 1024].split(b'\0', 1)[0].decode('utf-8', 'replace')
        if opened == target:
            return True
    return False


def unique_loopback(port, peer=0):
    found = listeners(port, peer)
    if len(found) != 1:
        return None
    item = found[0]
    if item['uid'] != os.getuid() or item['vflag'] != INI_IPV4 or item['addr'] != b'\x7f\x00\x00\x01':
        return None
    if identity(item['pid']) != item['start']:
        return None
    return item
