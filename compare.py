"""Parse observable test events without echoing arbitrary test output."""
import hashlib
import re
import shlex
import policy


def identifier(value):
    value = value.strip()
    try:
        policy.scan(value)
        # Free-form parameters may contain personal data or terminal escapes.
        if re.fullmatch(rb"[\w./:-]{1,200}(?:\[[\w.,:+/-]{1,48}\])?",value):
            return value.decode("ascii")
    except ValueError:
        pass
    return "id-" + hashlib.sha256(value).hexdigest()


def summary(log):
    return _parse(log)[0]


def _parse(log):
    events = {}
    collection = False
    for line in log.splitlines():
        line = line.strip()
        if line.startswith((b"ERROR collecting ",b"ERROR at ",b"ImportError while importing")):
            collection = True
            continue
        m = re.match(rb"(FAIL|ERROR): (\S+) \(([^)]+)\)",line)
        if m:
            events[identifier(m[3])] = "failed"
            continue
        m = re.match(rb"(\S+) \(([^)]+)\) \.\.\. (ok|FAIL|ERROR|skipped)",line)
        if m:
            events[identifier(m[2])] = {"ok":"passed","skipped":"skipped"}.get(m[3].decode(),"failed")
            continue
        m = re.match(rb"(FAILED|ERROR|SKIPPED) (.+?)(?: - |$)",line)
        if m:
            events[identifier(m[2])] = "skipped" if m[1]==b"SKIPPED" else "failed"
            continue
        m = re.match(rb"(.+?::.+?) (PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b",line)
        if m:
            events[identifier(m[1])] = {b"PASSED":"passed",b"ERROR":"failed",b"FAILED":"failed"}.get(m[2],"skipped")
            continue
        m = re.match(rb"--- (PASS|FAIL|SKIP): (\S+)", line)
        if m:
            events[identifier(m[2])] = {b"PASS":"passed",b"FAIL":"failed",b"SKIP":"skipped"}[m[1]]
        m = re.match(rb"test (\S+) \.\.\. (ok|FAILED|ignored)",line)
        if m:
            events[identifier(m[1])] = {b"ok":"passed",b"FAILED":"failed",b"ignored":"skipped"}[m[2]]
    def selected(status):
        return sorted(k for k,v in events.items() if v==status)
    passes, failures, skipped = map(selected,("passed","failed","skipped"))
    counts = re.findall(rb"\b(\d{1,8}) passed\b|^# pass (\d{1,8})\b",log,re.M)
    number = sum(int(a or b) for a,b in counts) if counts else len(passes) or None
    ran = re.search(rb"^Ran (\d{1,8}) tests?\b",log,re.M)
    if ran and re.search(rb"^OK(?: \(|$)",log,re.M):
        skips = re.search(rb"skipped=(\d{1,8})",log)
        number = int(ran[1]) - (int(skips[1]) if skips else 0)
    collection |= bool(re.search(rb"(?im)errors? during collection|collection failed|no tests (?:were )?(ran|run|collected|found|discovered)"
                                 rb"|\b0 (?:tests?|passed|items? collected)\b|^# (?:tests|pass) 0\b|\bcollected 0 items?\b",log))
    incomplete = bool(re.search(rb"\b[1-9]\d* (?:failed|errors?|skipped|xfailed|xpassed|ignored|filtered out)\b"
                                rb"|(?:skipped|expected failures|unexpected successes)=[1-9]"
                                rb"|^# (?:skipped|fail|cancelled|todo) [1-9]|^skipped\b|\binconclusive\b",log,re.M|re.I))
    conclusive = bool(not collection and not incomplete and not failures and not skipped and number and number>0)
    reported = bool(collection or incomplete or events or counts or ran)
    return dict(failures=failures,passed=number,passed_ids=passes,skipped=skipped,
                collection_error=collection,conclusive=conclusive), reported


def suite_command(command):
    # Inspect command positions only; an echo or a comment is not a runner.
    lexer=shlex.shlex(command,posix=True,punctuation_chars=True)
    lexer.whitespace_split=True
    part=[]
    for token in [*lexer,';']:
        if token not in (';','&&','||','|','(',')'):
            if part or not re.match(r'^[A-Za-z_]\w*=',token):
                part.append(token)
            continue
        if not part:
            continue
        exe=part[0].rsplit('/',1)[-1]
        args=part[1:]
        part=[]
        if exe in ('pytest','py.test','vitest','jest') or (exe=='node' and '--test' in args):
            return True
        if exe in ('go','cargo','npm','pnpm') and args[:1]==['test']:
            return True
        if re.fullmatch(r'python(?:3(?:\.\d+)?)?',exe):
            while args and re.fullmatch(r'-[IBEsSu]+',args[0]):
                args.pop(0)
            if args[:2] in (['-m','pytest'],['-m','unittest']):
                return True
            if args and re.search(r'(?:^|/)test_[\w.-]+\.py$|_test\.py$',args[0]):
                return True
    return False


def evidence_kind(command,log,code):
    if type(code) is not int or code!=0:
        return 'failed'
    # Keep explicit standalone protected scripts separate from test discovery.
    script=re.fullmatch(r'(?:test ! -w /checks/[\w./-]+ && )?python3?(?: -[IB]+)* /checks/([\w./-]+\.py)',command.strip())
    if script and not re.search(r'(^|/)test_|_test\.py$',script[1]):
        stats,reported=_parse(log)
        if not stats['conclusive'] and (reported or re.search(
                rb'(?im)^# tests\b|^FAILED\b|\bcollected \d+ items?\b|\ball tests skipped\b',log)):
            return 'inconclusive'
        return 'exit-only'
    return 'suite' if suite_command(command) and summary(log)['conclusive'] else 'inconclusive'


def transitions(before,after):
    old,new = set(before["failures"]),set(after["failures"])
    ok = set(after.get("passed_ids",[]))
    skipped = set(after.get("skipped",[]))
    seen = old | set(before.get("passed_ids",[])) | set(before.get("skipped",[]))
    count_loss = (before.get('passed') or 0)+len(old) > (after.get('passed') or 0)+len(new)+len(skipped)
    return dict(new=sorted(new-old),fixed=sorted(old & ok),missing=sorted(seen-new-ok-skipped),count_loss=count_loss,
                skipped=sorted(skipped),collection_error=after.get("collection_error",False))
