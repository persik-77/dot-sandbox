"""Inline the shared fixture, script and style into the two self-contained prototype files."""
import json
from pathlib import Path

HERE = Path(__file__).parent


def build():
    fixture = json.dumps(json.loads((HERE / 'fixture.json').read_text()), separators=(',', ':')).replace('</', '<\\/')
    common, style = (HERE / 'common.js').read_text(), (HERE / 'style.css').read_text()
    for name in ('a', 'b'):
        html = (HERE / f'{name}.tmpl.html').read_text()
        html = html.replace('/*STYLE*/', style).replace('/*COMMON*/', common).replace('/*FIXTURE*/', fixture)
        (HERE / f'prototype-{name}.html').write_text(html)


if __name__ == '__main__':
    build()
