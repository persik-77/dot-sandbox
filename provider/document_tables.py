"""Sparse sheet coordinates, literal values/formulas, separate cached results."""
import csv
import io
import json
import re

from document_worker import Invalid


def _quote(value):
    return json.dumps(value, ensure_ascii=False)


def _column(number):
    if not 1 <= number <= 16384:
        raise Invalid('table column limit exceeded')
    result = ''
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def delimited(result, data, ext):
    from document_text import decode
    stream = io.StringIO(decode(data), newline='')
    reader = csv.reader(stream, delimiter=',' if ext == 'csv' else '\t', strict=True)
    start = count = 0
    for number, row in enumerate(reader, 1):
        count += len(row)
        if count > 150000 or len(row) > 16384:
            raise Invalid('table cell limit exceeded')
        cells = [f'{_column(index)}{number}={_quote(value)}' for index, value in enumerate(row, 1)]
        result.add(f'row {number} lines {start + 1}-{reader.line_num}', ' | '.join(cells))
        start = reader.line_num


def _string(node):
    return ''.join(t.text or '' for t in node.iter('t'))


def _cell(ref, cell, strings):
    kind = cell.get('t', 'n')
    value = cell.findtext('v')
    if kind == 's':
        pos = int(value)
        if not 0 <= pos < len(strings):
            raise Invalid('invalid XLSX shared string reference')
        value = strings[pos]
    elif kind == 'inlineStr':
        value = _string(cell)
    formula = cell.find('f')
    if formula is None:
        return f'{ref}={_quote(value or "")}'
    if formula.text:
        expression = '=' + formula.text.removeprefix('=')
    elif formula.get('t') == 'shared':
        expression = '[shared formula reference]'
    else:
        raise Invalid('invalid XLSX formula')
    body = f'{ref} formula={_quote(expression)}'
    if formula.get('t') == 'shared':
        body += ' shared=' + _quote(formula.attrib['si'])
    if value not in (None, ''):
        body += ' cached=' + _quote(value)
    return body


def _row(node, number, strings):
    index = 0
    cells = []
    for cell in node.findall('c'):
        ref = cell.get('r') or f'{_column(index + 1)}{number}'
        match = re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]{0,6})', ref)
        if not match or int(match[2]) != number:
            raise Invalid('invalid XLSX cell reference')
        column = 0
        for letter in match[1]:
            column = 26 * column + ord(letter) - 64
        if not index < column <= 16384:
            raise Invalid('invalid XLSX column order or limit')
        index = column
        cells.append(_cell(ref, cell, strings))
    return cells


def workbook(pkg):
    from document_office import attr
    book = 'xl/workbook.xml'
    sheets = pkg.xml(book, 'workbook').findall('sheets/sheet')
    if not 1 <= len(sheets) <= 128:
        raise Invalid('invalid XLSX sheet count or limit exceeded')
    links = pkg.links(book)
    strings = []
    if 'xl/sharedStrings.xml' in pkg.zip.namelist():
        strings = [_string(item) for item in pkg.xml('xl/sharedStrings.xml', 'sst').findall('si')]
    total = 0
    seen = set()
    for sheet in sheets:
        name = sheet.attrib['name']
        if not 1 <= len(name) <= 31 or name.casefold() in seen:
            raise Invalid('invalid XLSX sheet name')
        seen.add(name.casefold())
        label = 'sheet ' + _quote(name)
        target = links[attr(sheet, 'id')]
        if sheet.get('state', 'visible') != 'visible':
            pkg.result.warn('hidden sheets omitted')
            continue
        root = pkg.xml(target, 'worksheet')
        pkg.links(target)
        prev = 0
        for row in root.findall('sheetData/row'):
            number = int(row.get('r', prev + 1))
            if not prev < number <= 1048576:
                raise Invalid('invalid XLSX row order or limit')
            prev = number
            cells = _row(row, number, strings)
            total += len(cells)
            if total > 150000:
                raise Invalid('table cell limit exceeded')
            pkg.result.add(f'{label} row {number}', ' | '.join(cells))
        if not prev:
            pkg.result.add(label, '[empty sheet]')
