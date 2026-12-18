import unittest
from documents070 import extract
from test_docs070_office import package, rels


def workbook(sheets):
    files = {'xl/sharedStrings.xml': '<sst><si><r><t>Pro</t></r><r><t>fit</t></r></si></sst>'}
    book = '<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
    targets = []
    for i, (name, rows) in enumerate(sheets.items(), 1):
        book += f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>'
        targets.append(f'worksheets/sheet{i}.xml')
        files['xl/' + targets[-1]] = '<worksheet><sheetData>' + rows + '</sheetData></worksheet>'
    files['xl/workbook.xml'] = book + '</sheets></workbook>'
    files['xl/_rels/workbook.xml.rels'] = rels(*targets)
    return package(files)


class Tables(unittest.TestCase):
    def test_simple(self):
        data = workbook({'Daily': '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="inlineStr"><is><t>Code</t></is></c></row><row r="4"><c r="B4"><v>29</v></c></row>'})
        text = extract('costs.xlsx', data)['text']
        self.assertIn('[costs.xlsx | sheet "Daily" row 1]', text)
        self.assertIn('A1="Profit"', text)
        self.assertIn('B1="Code"', text)
        self.assertIn('row 4]', text)
        self.assertIn('B4="29"', text)

    def test_multi(self):
        data = workbook({'\u041c\u0430\u0440\u0442': '<row r="2"><c r="A2"><v>7</v></c><c r="AA2"><f>A2*2</f><v>999</v></c></row>',
                         'List': '<row r="1"><c r="A1"><f>1/0</f></c></row>'})
        text = extract('multi.xlsx', data)['text']
        self.assertIn('sheet "\u041c\u0430\u0440\u0442" row 2', text)
        self.assertIn('AA2 formula="=A2*2" cached="999"', text)
        self.assertIn('sheet "List" row 1', text)
        self.assertIn('A1 formula="=1/0"', text)
        self.assertNotIn('cached=', text.split('sheet "List"')[1])

    def test_bad_refs(self):
        for cell in ['<c r="B2"/>', '<c r="XFE1"/>', '<c r="A1" t="s"><v>-1</v></c>']:
            with self.subTest(cell=cell), self.assertRaises(ValueError):
                extract('bad.xlsx', workbook({'X': '<row r="1">' + cell + '</row>'}))

    def test_csv(self):
        text = extract('tax.csv', b'\xef\xbb\xbfKey,Amount,Note\r\nX,24,"foo,bar\nbaz"\r\nY,=1/0,')['text']
        for marker in ('row 1 lines 1-1', 'B1="Amount"', 'row 2 lines 2-3', 'B2="24"',
                       'C2="foo,bar\\nbaz"', 'B3="=1/0"', 'C3=""'):
            self.assertIn(marker, text)

    def test_tsv(self):
        text = extract('data.tsv', b'a\tb\tc\nX\t\tZ')['text']
        self.assertIn('A1="a"', text)
        self.assertIn('B2=""', text)
        self.assertIn('C2="Z"', text)

    def test_malformed(self):
        with self.assertRaises(ValueError):
            extract('bad.csv', b'"unterminated')
