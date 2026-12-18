import unittest
import documents070 as docs


SOURCES = '''py js ts go rs java cpp html css jsx tsx vue c h cc cxx hpp cs rb php swift kt kts scala
             sql sh bash zsh ps1 lua r pl mjs cjs mts cts dart ex exs svelte scss less graphql proto'''.split()
STRUCTURE = {
    'txt': 'first\n  \u0434\u0430\u043d\u043d\u044b\u0435', 'md': '# Title\n  - item', 'json': '{\n  "id": 441\n}',
    'jsonl': '{"id": 1}\n{"id": 42}', 'yaml': '---\n  id: 17\n---\n  id: 18',
    'yml': 'rows:\n  - 18', 'xml': '<root>\n  <id>66</id>\n</root>',
    'toml': '[build]\nworkers = 14', 'ini': '[settings]\nport = 3024',
    'log': 'begin\n  status=418',
}


class Text(unittest.TestCase):
    def test_inventory(self):
        self.assertEqual(docs.FORMATS - {'pdf', 'docx', 'pptx', 'csv', 'tsv', 'xlsx'},
                         set(SOURCES) | set(STRUCTURE))

    def test_names(self):
        for path, number in [('lib/common.ts', '377'), ('spec/common.ts', '415')]:
            result = docs.extract(path, f'// note\r\n\tvalue = {number}'.encode('utf-16'))
            self.assertIn(f'[{path} | lines 1-2]', result['text'])
            self.assertIn(f'L2: \tvalue = {number}', result['text'])

    def test_jsonl_records(self):
        result = docs.extract('items.jsonl', STRUCTURE['jsonl'].encode())
        self.assertIn('record 2 lines 2-2', result['text'])

    def test_private(self):
        cases = ['api_key = "fake-sample"', 'Authorization: Bearer fake-sample',
                 'user:fake-sample@example.invalid', 'PASSWORD="fake-sample"',
                 '-----BEGIN OPENSSH PRIVATE KEY-----', 'session_token: fake-sample',
                 '{"access_token":"fake-sample"}', 'Cookie: x=fake-sample']
        for i, body in enumerate(cases):
            ext = ('toml', 'ini', 'log')[i % 3]
            with self.subTest(i=i), self.assertRaisesRegex(ValueError, 'sensitive') as error:
                docs.extract('test.' + ext, body.encode())
            self.assertNotIn('fake-sample', str(error.exception))

    def test_invalid(self):
        for name, data in [('/tmp/a.py', b'x'), ('../x.py', b'x'), ('host\\x.py', b'x'),
                           ('a/./x.py', b'x'), ('x\n.py', b'x'), ('a.zip', b'x'), ('x.xlsm', b'PK'),
                           ('x.txt', b'\x00x'), ('x.txt', b'\xff'), ('x.json', b'{bad'),
                           ('x.jsonl', b'{}\nbad'), ('x.yaml', b'')]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                docs.extract(name, data)


def _case(ext, data):
    def test(self):
        name = f'src/component.{ext}'
        result = docs.extract(name, data.encode())
        self.assertIn(f'[{name} | ', result['text'])
        cursor = 0
        for number, line in enumerate(data.splitlines(), 1):
            cursor = result['text'].index(f'L{number}: {line}', cursor) + 1
        self.assertEqual(result['images'], [])
        self.assertEqual(result['warnings'], [])
    return test


for extension in SOURCES:
    setattr(Text, 'test_source_' + extension, _case(extension, 'first\n\t  literal_672\n\n  last'))
for extension, sample in STRUCTURE.items():
    setattr(Text, 'test_structure_' + extension, _case(extension, sample))
