"""A deterministic pipeline control, not a language model."""

LABEL = 'fixture responder (not a model)'


def respond(request):
    files = request.get('files')
    if type(files) is not dict:
        return dict(edits=[])
    for path, content in files.items():
        if type(content) is str and 'def total(values):' in content and 'return len(values)' in content:
            return dict(edits=[dict(path=path, content=content.replace(
                'return len(values)', 'return sum(values)', 1))])
    return dict(edits=[])
