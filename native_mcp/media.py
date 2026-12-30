"""Opaque, bounded, inline transfers. Format checks are not a viewer or sanitizer."""
import base64
import hashlib
import re
import zlib

import policy

MAX_MEDIA = 128 * 1024
TYPES = {'.png': 'image/png', '.pdf': 'application/pdf', '.mp4': 'video/mp4', '.txt': 'text/plain'}


def mime(path):
    return TYPES[path[path.rindex('.'):].lower()]


def uint(data):
    return int.from_bytes(data, 'big')


def png(data):
    if not data.startswith(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'):
        return False
    if not all(0 < uint(data[i:i+4]) <= 4096 for i in (16, 20)):
        return False
    pos, pixels = 8, False
    while pos + 12 <= len(data):
        end = pos + 8 + uint(data[pos:pos+4])
        tag = data[pos+4:pos+8]
        if end + 4 > len(data) or zlib.crc32(data[pos+4:end]) != uint(data[end:end+4]):
            return False
        pixels |= tag == b'IDAT' and end > pos + 8
        if tag == b'IEND':
            return pixels and end == pos + 8 and end + 4 == len(data)
        pos = end + 4
    return False


def mp4(data):
    if data[4:8] != b'ftyp' or data[8:12] not in (b'isom', b'iso5', b'mp41', b'mp42', b'avc1'):
        return False
    pos, video, payload = 0, False, False
    while pos + 8 <= len(data):
        end = pos + uint(data[pos:pos+4])
        if not pos + 8 <= end <= len(data):
            return False
        tag = data[pos+4:pos+8]
        if tag == b'moov':
            video |= b'trak' in data[pos:end] and b'vide' in data[pos:end]
        payload |= tag == b'mdat' and end > pos + 8
        pos = end
    return pos == len(data) and video and payload


def transfer(path, data, expected):
    if not 0 < len(data) <= MAX_MEDIA or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('Integrity')
    kind = mime(path)
    if kind == 'text/plain':
        policy.scan_file(path, data)
    elif kind == 'image/png' and not png(data):
        raise ValueError('PNG')
    elif kind == 'application/pdf' and not (re.match(rb'%PDF-[12]\.\d[\r\n]', data)
                                             and b'startxref' in data and data.rstrip().endswith(b'%%EOF')):
        raise ValueError('PDF')
    elif kind == 'video/mp4' and not mp4(data):
        raise ValueError('MP4')
    return dict(path=path, mimeType=kind, size=len(data), sha256=expected,
                data=base64.b64encode(data).decode('ascii'))


def upload(path, args):
    if args['mimeType'] != mime(path) or len(args['data']) > (MAX_MEDIA + 2) // 3 * 4:
        raise ValueError('Type or size')
    blob = transfer(path, base64.b64decode(args['data'], validate=True), args['sha256'])
    if blob['data'] != args['data']:
        raise ValueError('Noncanonical base64')
    return blob
