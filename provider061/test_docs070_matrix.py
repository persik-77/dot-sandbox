"""Local v7 measurements, not live model or original-file transfer tests."""
import hashlib
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

import documents070 as docs
from doc070_cache import DocumentStore
from test_docs070_pdf import pdf
from test_docs070_office import package, word, rels


def measure():
    pages = [f'Unit SENSOR{i:03d} reading {2901 + i * 19}' for i in range(1, 201)]
    data = pdf(pages)
    store = DocumentStore(lambda *key: True)
    key = ('owner', 'dialog', 'lab/observations.pdf')
    selected = []
    with patch.object(docs, '_run', wraps=docs._run) as parse:
        full = store.read(*key, data)
        for number, line in enumerate(pages, 1):
            if f'[lab/observations.pdf | page {number}]\n{line}\n' not in full['text'] + '\n':
                raise AssertionError(f'full extraction wrong: page {number}')
        for i in (1, 7, 19, 34, 65, 81, 103, 120, 144, 159, 196, 200):
            question = f'\u041a\u0430\u043a\u043e\u0435 \u0437\u043d\u0430\u0447\u0435\u043d\u0438\u0435 \u0443 SENSOR{i:03d}?' if i % 2 else f'Find reading on page {i}'
            answer = store.read(*key, query=question, limit=1, max_bytes=500)
            text = answer['text']
            if (f'[lab/observations.pdf | page {i}]\n{pages[i-1]}' not in text or
                    text.count(' | page ') != 1 or 'selection' not in text or
                    answer['images'] or answer['warnings']):
                raise AssertionError(f'wrong selection for page {i}')
            selected.append(len(text.encode()))
        return {'sha256': hashlib.sha256(data).hexdigest(), 'pdf_bytes': len(data),
                'pages': len(pages), 'full_text_bytes': len(full['text'].encode()),
                'queries': len(selected), 'selection_bytes': selected,
                'total_selection_bytes': sum(selected), 'parser_calls': parse.call_count}


class Matrix(unittest.TestCase):
    def test_pdf_200(self):
        metrics = measure()
        self.assertEqual(metrics['pages'], 200)
        self.assertEqual(metrics['queries'], 12)
        self.assertEqual(metrics['parser_calls'], 1)
        self.assertLess(metrics['total_selection_bytes'], metrics['full_text_bytes'])

    def test_explicit_locator_beats_incidental_number(self):
        data = pdf(['number 3', 'second', 'real target', 'page 3'])
        result = docs.extract('chapter.pdf', data, query='\u0427\u0442\u043e \u043d\u0430 \u0441\u0442\u0440\u0430\u043d\u0438\u0446\u0435 3?', limit=1)
        self.assertIn('[chapter.pdf | page 3]\nreal target', result['text'])

    def test_pdf_200_replacement_and_acl(self):
        key = ('tenant', 'discussion', 'versioned.pdf')
        peer = ('tenant', 'discussion', 'notes.md')
        allowed = {key, peer}
        store = DocumentStore(lambda *args: args[:3] in allowed)
        pages = [f'chapter {i}' for i in range(1, 201)]
        with patch.object(docs, '_run', wraps=docs._run) as parse:
            store.read(*key, pdf(pages))
            store.read(*peer, b'unchanged')
            pages[199] = 'updated value'
            changed = pdf(pages)
            result = store.read(*key, changed, query='updated', limit=1)
            self.assertIn('page 200]\nupdated value', result['text'])
            store.read(*key, changed, query='updated')
            with self.assertRaises(LookupError):
                store.read('tenant', 'another', key[-1])
            allowed.remove(key)
            with self.assertRaises(PermissionError):
                store.read(*key)
            allowed.add(key)
            with self.assertRaises(LookupError):
                store.read(*key)
            self.assertIn('unchanged', store.read(*peer)['text'])
            self.assertEqual(parse.call_count, 3)
            store.clear()
            self.assertEqual(len(store), 0)

    def test_pdf_encrypted(self):
        # AES-128 trailer of an empty synthetic PDF made with MuPDF. No content or credentials.
        encrypted = (b'/ID[<EC66B8A72EF8F724F81AB6112922389C><81A7F6AB303F3773F863482A016F59D4>]'
                     b'/Encrypt<</Filter/Standard/R 4/V 4/Length 128/P -4/EncryptMetadata true'
                     b'/StmF/StdCF/StrF/StdCF/CF<</StdCF<</AuthEvent/DocOpen/CFM/AESV2/Length 16>>>>'
                     b'/O<79C51524874F8A30758C0C1FAF5B0060D7C6E193C2B4896D98F519A2F0912BB6>'
                     b'/U<FA681198DBCC9145BBE5A5207E97C74028BF4E5E4E758A4164004E56FFFA0108>>>')
        with self.assertRaisesRegex(ValueError, 'encrypted PDF'):
            docs.extract('protected.pdf', pdf(['']).replace(b'/Root 1 0 R', b'/Root 1 0 R ' + encrypted))

    def test_reap_after_cancel(self):
        original = docs.subprocess.Popen
        started = []
        event = threading.Event()
        before = set(Path.cwd().iterdir())

        def start(*args, **kwargs):
            child = original(*args, **kwargs)
            started.append(child)
            event.set()
            return child

        store = DocumentStore(lambda *key: True)
        with patch.object(docs.subprocess, 'Popen', side_effect=start), self.assertRaises(InterruptedError):
            store.read('a', 'b', 'cancel.pdf', pdf([''] * 10), cancel=event)
        self.assertEqual(len(started), 1)
        self.assertIsNotNone(started[0].poll())
        with self.assertRaises(ChildProcessError):
            os.waitpid(started[0].pid, os.WNOHANG)
        self.assertEqual(len(store), 0)
        self.assertEqual(set(Path.cwd().iterdir()), before)

    def test_external_relationship(self):
        data = package({'word/document.xml': word('<w:p><w:r><w:t>visible</w:t></w:r></w:p>'),
                        'word/_rels/document.xml.rels': rels('https://example.invalid/untrusted')})
        result = docs.extract('doc.docx', data)
        self.assertIn('visible', result['text'])
        self.assertNotIn('example.invalid', str(result))
        self.assertIn('external', str(result['warnings']))

    def test_contract_bundle(self):
        files = [('src/a.py', b'value = 19'), ('doc.pdf', pdf(['LIMIT 81'])),
                 ('cost.csv', b'item,cost\na,42')]
        results = docs.extract_many(files)
        self.assertIn('src/a.py | lines 1-1', results[0]['text'])
        self.assertIn('doc.pdf | page 1', results[1]['text'])
        self.assertIn('B2="42"', results[2]['text'])
        with self.assertRaisesRegex(ValueError, 'count'):
            docs.extract_many([(f'{i}.txt', b'x') for i in range(9)])
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            docs.extract_many(files + files)
        with self.assertRaisesRegex(ValueError, 'size limit'):
            docs.extract_many([(f'{i}.txt', b'x' * (9 << 20)) for i in range(3)])

    def test_no_exec(self):
        # Literal expressions/markup are returned as data, never evaluated or resolved.
        for filename, body in [('bad.py', 'raise SystemExit(57)'), ('bad.html', '<script>throw 55</script>'),
                               ('bad.sh', 'exit 79'), ('x.xml', '<doc href="file:///not-a-file"/>')]:
            with self.subTest(name=filename):
                self.assertIn(body, docs.extract(filename, body.encode())['text'])

    def test_combined_ocr_line(self):
        result = docs.extract('x.pdf', pdf(['ALPHA'], 'ALPHA BETA'))
        self.assertEqual(result['text'].count('ALPHA'), 1)
        self.assertIn('BETA', result['text'])

    def test_raw_image_limit(self):
        with self.assertRaisesRegex(ValueError, 'image limit'):
            docs.extract('many.pdf', pdf([''] * 13, 'DATA'))


if __name__ == '__main__':
    print(measure())
