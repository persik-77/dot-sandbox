"""Optional caller-owned memory store; never share a default anonymous scope.

allowed(owner, dialog, relative_name, sha256_hex) must check *current* access
including the current revision. Do not derive owner/dialog from document content.
On restart or miss the caller must resupply authorized bytes. No files are kept.
"""
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import sys
import threading
from time import monotonic as _now

if __package__:
    from . import documents070 as docs
else:
    import documents070 as docs

VERSION = 'documents070-1'


@dataclass(frozen=True, repr=False)
class _Record:
    digest: str
    options: tuple
    expires: float
    weight: int
    result: dict


def _size(result):
    # Account for the Python strings and list overhead, not just UTF-8 bytes.
    return (4096 + sum(sys.getsizeof(values) for values in result.values()) +
            sum(sys.getsizeof(row) + sum(map(sys.getsizeof, row)) for row in result['parts']) +
            sum(map(sys.getsizeof, result['images'])) + sum(map(sys.getsizeof, result['warnings'])))


class DocumentStore:
    def __init__(self, allowed, *, entries=32, capacity=48 << 20, ttl=900):
        if not callable(allowed) or not (0 < entries <= 256 and 0 < capacity <= 128 << 20 and 0 < ttl <= 86400):
            raise ValueError('access checker and bounded document cache required')
        self._allowed = allowed
        self._entries, self._capacity, self._ttl = entries, capacity, ttl
        self._items = OrderedDict()
        self._lock = threading.RLock()
        self._pending = {}

    def _expire(self):
        now = _now()
        for key in [k for k, item in self._items.items() if item.expires <= now]:
            self._items.pop(key)

    def __len__(self):
        with self._lock:
            self._expire()
            return len(self._items)

    def revoke(self, owner, dialog, filename):
        """Invalidate a single binding, including any extraction in flight."""
        key = owner, dialog, filename
        with self._lock:
            self._items.pop(key, None)
            self._pending.pop(key, None)

    def clear(self):
        with self._lock:
            self._items.clear()
            self._pending.clear()

    def _authorize(self, key, digest):
        try:
            granted = self._allowed(*key, digest) is True
        except Exception:
            granted = False
        if not granted:
            self.revoke(*key)
            raise PermissionError('document access denied')

    def read(self, owner, dialog, filename, data=None, *, language='auto', query='', limit=4,
             max_bytes=24 << 20, cancel=None):
        """Use bytes for initial/changed attachments, omit for an authorized reread."""
        key = owner, dialog, filename
        if any(not isinstance(v, str) or not v.strip() or len(v) > 256 for v in key):
            raise ValueError('document scope required')
        if language not in ('auto', 'eng', 'rus', 'eng+rus'):
            raise ValueError('invalid OCR language')
        options = VERSION, language
        docs._cancelled(cancel)
        token = object()
        ext = None
        with self._lock:
            self._expire()
            if key in self._pending:
                raise ValueError('document binding busy')
            record = self._items.get(key)
            if data is None:
                if not record or record.options != options:
                    raise LookupError('resupply authorized document')
                digest = record.digest
            else:
                try:
                    ext = docs._check(filename, data)
                except ValueError:
                    self._items.pop(key, None)
                    raise
                digest = hashlib.sha256(data).hexdigest()
                if record and (digest != record.digest or record.options != options):
                    self._items.pop(key)
                    record = None
            self._pending[key] = token
        try:
            self._authorize(key, digest)
            if record is None:
                result = docs._run(ext, data, cancel, language)
                record = _Record(digest, options, _now() + self._ttl, _size(result), result)
            answer = docs._render(filename, record.result, query, limit, max_bytes)
            docs._cancelled(cancel)
            self._authorize(key, digest)
            with self._lock:
                if self._pending.get(key) is not token or record.expires <= _now():
                    raise PermissionError('document revoked or expired')
                if record.weight <= self._capacity:
                    self._items[key] = record
                    self._items.move_to_end(key)
                    while (len(self._items) > self._entries or
                           sum(r.weight for r in self._items.values()) > self._capacity):
                        self._items.popitem(last=False)
                else:
                    answer['warnings'].append('document exceeds cache capacity; resupply to reread')
                return answer
        finally:
            with self._lock:
                if self._pending.get(key) is token:
                    self._pending.pop(key)
