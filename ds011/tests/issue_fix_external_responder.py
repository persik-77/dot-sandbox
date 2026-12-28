"""Small command-contract responder for the issue_fix external recipe run."""
import json
import sys


def main():
    request = json.load(sys.stdin)
    mode = sys.argv[1] if len(sys.argv) > 1 else 'fix'
    if mode == 'noop':
        print(json.dumps(dict(edits=[])))
        return 0
    if mode == 'protected':
        path = 'tests/test_ops.py'
        content = request.get('files', {}).get(path, '') + '\n# protected-file control\n'
        print(json.dumps(dict(edits=[dict(path=path, content=content)])))
        return 0
    if mode in ('paired','scope'):
        edits = [dict(path='calc/__init__.py',content='# not editable')]
        if mode == 'paired':
            edits = [dict(path='calc/ops.py',content='def total(values): return 42'),
                     dict(path='tests/test_ops.py',content='')]
        print(json.dumps(dict(edits=edits)))
        return 0
    if mode == 'outside':
        print(json.dumps(dict(edits=[dict(path='../outside.py', content='not allowed\n')])))
        return 0
    for path, content in request.get('files', {}).items():
        if 'def total(values):' in content and 'return len(values)' in content:
            print(json.dumps(dict(edits=[dict(path=path, content=content.replace(
                'return len(values)', 'return sum(values)', 1))])))
            return 0
    print(json.dumps(dict(edits=[])))
    return 0


if __name__ == '__main__':
    sys.exit(main())
