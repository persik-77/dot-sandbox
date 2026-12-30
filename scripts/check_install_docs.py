"""Check installation docs offline. Never execute commands extracted from prose."""
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
GUIDES = ('README.md', 'AGENTS.md', 'CLAUDE.md', 'llms.txt', 'docs/agent-install.md',
          'docs/start.md', 'docs/provider.md', 'docs/compatibility.md',
          'windows/README.md', 'docs/macos.md')
REPO = 'persik-77/dot-sandbox/'


def require(value, message):
    if not value:
        raise ValueError(message)


def headings(text):
    ids = set(re.findall(r'<a (?:name|id)="([^"]+)"', text))
    for title in re.findall(r'^#{1,6} (.+)$', text, re.M):
        ids.add(re.sub(r'[^\w -]', '', title.lower()).replace(' ', '-'))
    return ids


def links(root, name, text):
    for url in re.findall(r'\]\(([^)]+)\)', text):
        base = (root / name).parent
        for prefix in ('https://github.com/' + REPO + 'blob/main/',
                       'https://raw.githubusercontent.com/' + REPO + 'main/'):
            if url.startswith(prefix):
                url = url[len(prefix):]
                base = root
        if url.startswith(('https://', 'http://', 'mailto:')):
            continue
        rel, _, anchor = unquote(url).partition('#')
        target = (base / rel if rel else root / name).resolve()
        require(target.is_relative_to(root) and target.exists(), f'{name}: missing {url}')
        if anchor:
            require(anchor in headings(target.read_text(encoding='utf8')), f'{name}: unknown #{anchor} in {rel}')


def tracked_docs(root):
    return subprocess.check_output(['git', 'ls-files', '-z', '*.md'], cwd=root, timeout=20,
                                   text=True).rstrip('\0').split('\0')


def help_text(*args):
    return subprocess.check_output([str(ROOT/'dot-sandbox'), *args, '--help'], cwd=ROOT,
                                   timeout=20, text=True, stderr=subprocess.STDOUT)


# Old bookmarks and historical records are allowed, not new numbered guides.
MOVED = {'docs/macos-notes.md': 'docs/macos.md', 'docs/clients.md': 'docs/supported-apps.md', 'docs/security-notes.md': 'docs/security.md', 'docs/walkthroughs.md': 'docs/tutorials.md', 'docs/provider-clients.md': 'docs/provider-compatibility.md', 'docs/autopilot/project.md': 'docs/autopilot/projects.md', 'docs/scaling-notes.md': 'docs/scaling-and-context.md'}
ARCHIVE = {'docs/sandbox-overview.md', 'docs/install-notes.md', 'docs/latency.md',
           'docs/native-mcp.md', 'docs/provider-agents.md', 'docs/provider-policy.md',
           'docs/provider-acceptance.md', 'docs/compatibility.md', 'docs/dot-mcp-usage.md'}


def current_guide(name, text, version):
    if name in ARCHIVE or name == 'CHANGELOG.md':
        return
    if name in MOVED:
        require(']('+Path(MOVED[name]).name+')' in text, name+': missing move link')
        return
    if name.startswith('docs/'):
        require(not re.search(r'\d{3,}\.md$', name), name+': numbered guide')
    if name in ('AGENTS.md', 'CLAUDE.md', 'llms.txt'):
        for path in ('README.md', 'docs/agent-install.md'):
            require(re.search(r'\]\((?:https://github.com/persik-77/dot-sandbox/blob/main/)?'+re.escape(path)+r'(?:#[^)]*)?\)', text), name+': missing shared setup '+path)
    for line in text.splitlines():
        if line.startswith('#') and re.search(r'\b(?:candidate|pre-release)\b', line, re.I):
            require(not re.search(r'Dot (?:Sandbox|Provider)|'+re.escape(version), line), name+': stale release status')
        for pin in re.findall(r'(?:dot-sandbox-v|--branch[= ]+v?|/dot-sandbox/releases/(?:tag|download)/v)(\d+\.\d+\.\d+)', line):
            require(pin == version, name+': stale release command')
        for old in MOVED:
            require(']('+Path(old).name not in line and '/'+Path(old).name not in line, name+': use current guide')


def check(root=ROOT, overrides=None):
    version = (root/'VERSION').read_text().strip()
    require(re.fullmatch(r'\d+\.\d+\.\d+', version), 'Invalid VERSION')
    docs = {n: (root/n).read_text(encoding='utf8') for n in GUIDES}
    docs.update(overrides or {})
    matrix = json.loads((root/'docs/platforms.json').read_text())['platforms']
    readme = docs['README.md']
    for marker in ('--branch v'+version+' ', 'Dot Sandbox '+version+'`', 'CHANGELOG.md'):
        require(marker in readme, 'README: expected '+marker)
    for name, text in docs.items():
        links(root, name, text)
        current_guide(name, text, version)
        require(text.count('<details>') == text.count('</details>') and not text.count('```')%2, name+': markup')
        pins = re.findall(r'(?:--branch[= ]+|/releases/tag/|dot-sandbox-v|Dot Sandbox )v?(\d+\.\d+\.\d+)', text)
        if name in ('AGENTS.md','CLAUDE.md'):
            require(not re.search(r'\b[vV]?\d+\.\d+\.\d+\b', text), name+': use latest stable, not a version pin')
        if name != 'docs/compatibility.md':
            require(all(x == version for x in pins), name+': stale release reference')
    for path in tracked_docs(root):
        if path not in docs:
            text = (root/path).read_text(encoding='utf8')
            links(root, path, text)
            if path.startswith('docs/') or path in ('GUIDE.md','provider/README.md'):
                current_guide(path, text, version)
    require(set(matrix)=={'linux','windows','macos'}, 'Unexpected platform set')
    for key, label in [('linux','Linux'),('windows','Windows'),('macos','macOS')]:
        entry = matrix[key]
        links(root,'README.md','[guide]('+entry['guide']+')')
        flags = [entry[k] for k in ('native_worker','mp4')]
        require(all(type(v) is bool for v in flags), key+': expected boolean capabilities')
        row = '| '+' | '.join([label,entry['provider'].title(),*('Yes' if v else 'No' for v in flags)])+' |'
        for name in ('docs/agent-install.md','docs/compatibility.md'):
            require(row in docs[name].splitlines(), name+': expected '+row)
        line = next(s for s in readme.splitlines() if s.startswith('| **'+label+'** |'))
        require(entry['provider'] in line.lower(), label+': README platform mismatch')
        if key == 'macos':
            require(docs[entry['guide']].startswith('# Install Dot Sandbox on macOS\n') and
                    '/releases/tag/v'+version in docs[entry['guide']], 'macos: stale platform guide')
        elif key!='linux':
            require(version in docs[entry['guide']].splitlines()[0], key+': stale platform guide')
    require(subprocess.check_output([str(root/'dot-sandbox'),'--version'],cwd=root,text=True,timeout=20).strip()
            == 'Dot Sandbox '+version, 'Launcher version mismatch')
    catalogs = {key: help_text(*key.split()) for key in ('','provider','autopilot')}
    for key in ('', 'autopilot'):
        catalogs[key] = re.search(r'\{([a-z,-]+)\}', catalogs[key]).group(1)
    catalogs['provider'] = '\n'.join(line for line in catalogs['provider'].splitlines()
                                    if line.startswith(('provider ', 'Legacy:')))
    for name, text in docs.items():
        for first, second in re.findall(r'\./dot-sandbox[ \t]+([a-z][\w-]*)(?:[ \t]+([a-z][\w-]*))?',text):
            for group, word in [('',first), (first,second)]:
                if group in catalogs and word:
                    require(re.search(r'(?<![\w-])'+re.escape(word)+r'(?![\w-])',catalogs[group]),
                            f'{name}: unknown CLI command {group} {word}')
    if '--attach-existing' in docs['docs/agent-install.md']:
        require('--attach-existing' in (root/'provider/manage.py').read_text(), 'Missing attach flag')
    print(f'Checked {len(docs)} installation guides, all Markdown links, platform matrix and CLI for {version}')


if __name__ == '__main__':
    check()
