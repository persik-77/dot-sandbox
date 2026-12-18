import threading
import unittest
from unittest.mock import patch

from test_docs070_pdf import pdf
import documents070 as docs


class Cache(unittest.TestCase):
    def setUp(self):
        from doc070_cache import DocumentStore
        self.access = True
        self.calls = []

        def allowed(*info):
            self.calls.append(info)
            return self.access

        self.store = DocumentStore(allowed)
        self.key = ('tenant-a', 'room-a', 'data.txt')

    def test_scope_and_revocation(self):
        import hashlib
        data = b'first'
        self.store.read(*self.key, data)
        self.assertEqual(self.calls[-1], (*self.key, hashlib.sha256(data).hexdigest()))
        for key in [('tenant-b', 'room-a', 'data.txt'), ('tenant-a', 'room-b', 'data.txt'),
                    ('tenant-a', 'room-a', 'other.txt')]:
            with self.assertRaises(LookupError):
                self.store.read(*key)
        self.access = False
        with self.assertRaises(PermissionError):
            self.store.read(*self.key)
        self.access = True
        with self.assertRaises(LookupError):
            self.store.read(*self.key)
        self.assertEqual(len(self.store), 0)

    def test_replace(self):
        peer = ('tenant-a', 'room-a', 'other.txt')
        with patch.object(docs, '_run', wraps=docs._run) as parse:
            self.store.read(*self.key, b'first')
            self.store.read(*peer, b'stable')
            self.store.read(*self.key, b'first')
            self.store.read(*self.key, b'second')
            result = self.store.read(*self.key)
            self.assertNotIn('first', result['text'])
            self.assertIn('second', result['text'])
            self.assertIn('stable', self.store.read(*peer)['text'])
            self.assertEqual(parse.call_count, 3)
        with self.assertRaises(ValueError):
            self.store.read(*self.key, b'bad\x00')
        with self.assertRaises(LookupError):
            self.store.read(*self.key)

    def test_language_version_expiry_and_eviction(self):
        import doc070_cache as cache
        store = cache.DocumentStore(lambda *key: True, entries=1, ttl=20)
        store.read(*self.key, b'first')
        with self.assertRaises(LookupError):
            store.read(*self.key, language='rus')
        with patch.object(cache, 'VERSION', 'changed'), self.assertRaises(LookupError):
            store.read(*self.key)
        store.read('other', 'room-b', 'x.txt', b'other')
        with self.assertRaises(LookupError):
            store.read(*self.key)
        self.assertEqual(len(store), 1)
        with patch.object(cache, '_now', return_value=1e20):
            self.assertEqual(len(store), 0)

    def test_cancel_cleanup(self):
        event = threading.Event()
        event.set()
        with self.assertRaises(InterruptedError):
            self.store.read(*self.key, b'data', cancel=event)
        self.assertEqual(len(self.store), 0)
        event.clear()
        with patch.object(docs, 'TIMEOUT', 0), self.assertRaisesRegex(ValueError, 'time limit'):
            self.store.read(*self.key, b'data', cancel=event)
        self.assertEqual(len(self.store), 0)
        self.store.read(*self.key, b'data', cancel=event)
        self.store.clear()
        self.assertEqual(len(self.store), 0)

    def test_inflight_revocation(self):
        real = docs._run

        def change(*args, **kwargs):
            result = real(*args, **kwargs)
            self.store.revoke(*self.key)
            return result

        with patch.object(docs, '_run', side_effect=change), self.assertRaises(PermissionError):
            self.store.read(*self.key, b'data')
        self.assertEqual(len(self.store), 0)

    def test_changed_access_during_parse(self):
        real = docs._run

        def change(*args, **kwargs):
            self.access = False
            return real(*args, **kwargs)

        with patch.object(docs, '_run', side_effect=change), self.assertRaises(PermissionError):
            self.store.read(*self.key, b'data')
        self.assertEqual(len(self.store), 0)

    def test_fragment_window(self):
        data = ('Q ' * 5000 + 'janitor_837 ' + 'Q ' * 7000).encode()
        result = self.store.read(*self.key, data, query='janitor_837', limit=1, max_bytes=3000)
        self.assertIn('janitor_837', result['text'])
        self.assertIn('lines 1-1', result['text'])
        self.assertIn('selection', result['text'])
        self.assertLessEqual(len(result['text'].encode()), 3000)
        with self.assertRaisesRegex(LookupError, 'matching'):
            self.store.read(*self.key, query='not_present')
        with self.assertRaisesRegex(ValueError, 'budget'):
            self.store.read(*self.key, max_bytes=100)

    def test_vision_remap_and_independent_copy(self):
        key = ('tenant-a', 'room-a', 'multi.pdf')
        full = self.store.read(*key, pdf(['ALPHA', 'OMEGA'], 'ZONE 412'))
        self.assertEqual(len(full['images']), 2)
        last = full['images'][1]
        full['images'].clear()
        selected = self.store.read(*key, query='OMEGA', limit=1)
        self.assertEqual(selected['images'], [last])
        self.assertIn('Vision #1', selected['text'])
        self.assertNotIn('page 1', selected['text'])
        self.assertEqual(len(self.store.read(*key)['images']), 2)

    def test_real_cache_guard(self):
        from doc070_cache import DocumentStore
        for invalid in [lambda *args: 'yes', lambda *args: 1 / 0]:
            store = DocumentStore(invalid)
            with self.assertRaises(PermissionError):
                store.read(*self.key, b'data')
            self.assertEqual(len(store), 0)
        store = DocumentStore(lambda *args: True, capacity=8)
        answer = store.read(*self.key, b'data')
        self.assertIn('capacity', str(answer['warnings']))
        with self.assertRaises(LookupError):
            store.read(*self.key)

    def test_table_context(self):
        key = ('tenant-a', 'room-a', 'data.csv')
        result = self.store.read(*key, b'item,cost\na,30\nb,41', query='41', limit=1)
        self.assertIn('B1="cost"', result['text'])
        self.assertIn('B3="41"', result['text'])
        self.assertNotIn('B2=', result['text'])
