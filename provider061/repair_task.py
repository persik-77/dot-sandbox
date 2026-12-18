"""Explicit, single-file Docker repair for prepared tasks. Never apply on host."""
import ast, argparse, difflib, hashlib, http.client, json, os, re, secrets, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dot, policy
from compare import evidence_kind


def require(value):
    if not value:
        raise ValueError('Unverified task, scope or test evidence; stopped')


def verdict(command,result):
    log=result.stdout+result.stderr
    policy.scan(log)
    counts=re.findall(rb'(?m)^Ran ([1-9][0-9]*) tests? in [0-9.]+s$',log)
    require(len(counts)==1)
    if result.returncode==1:
        failure=re.search(rb'FAILED \(failures=([1-9][0-9]*)\)\s*\Z',log)
        require(failure and int(failure[1])==len(re.findall(rb'(?m)^FAIL: ',log))<=int(counts[0]))
    else:
        require(evidence_kind(command,log,result.returncode)=='suite' and log.rstrip().endswith(b'\nOK'))
    return int(counts[0]),log


def pure_change(original,fresh):
    # No model-controlled statements, imports, decorators, calls or test hooks.
    for text in (original,fresh):
        require(not any(re.search(r'coding[:=]',line,re.I) for line in text.splitlines()[:2]))
    a,b=ast.parse(original.encode('utf8')),ast.parse(fresh.encode('utf8'))
    require(a.body and len(a.body)==len(b.body))
    for old,new in zip(a.body,b.body):
        for fn in (old,new):
            require(type(fn) is ast.FunctionDef and not fn.decorator_list and not fn.returns
                    and not getattr(fn,'type_params',[]) and not fn.name.startswith('_')
                    and len(fn.body)==1 and type(fn.body[0]) is ast.Return)
            args=fn.args
            require(not (args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg or args.defaults))
            names={arg.arg for arg in args.args if arg.annotation is None}
            require(len(names)==len(args.args))
            expr=getattr(fn.body[0],'value',None)
            if expr is None:raise ValueError('Missing expression')
            for node in ast.walk(expr):
                require(type(node) in (ast.Name,ast.Load,ast.BinOp,ast.Add,ast.Sub,ast.Mult,ast.Constant))
                if isinstance(node,ast.Name):require(node.id in names)
                if isinstance(node,ast.Constant):require(type(node.value) is int and abs(node.value)<=1000000)
        require(old.name==new.name and ast.dump(old.args)==ast.dump(new.args))
    require(ast.dump(a)!=ast.dump(b))


def repair(task,name,send):
    require(os.geteuid()==0 and task.absolute()==task.resolve(strict=True))
    task=task.resolve(strict=True)
    for node in (task,*task.parents):
        st=node.lstat();require(st.st_uid==0 and not st.st_mode&0o022 and not node.is_symlink())
    work,data=dot.task_data(task)
    task=work.parent
    require(data['mode']=='fix' and data['snapshot'] is True and data['binding']=='patch-snapshot')
    dot.clean_path(name)
    require(re.fullmatch(r'[A-Za-z0-9_./-]+\.py',name) and name in data['baseline_files'])
    base=task/'baseline';checks=task/'checks' if data['protected_checks'] else None
    for folder,files in ((base,'baseline_files'),(checks,'protected_checks')):
        if folder:
            st=folder.lstat();require(st.st_uid==0 and not st.st_mode&0o022)
            dot.verify_inputs(folder,data[files])
    if data['scopes'] is None:
        require(name=='sums.py' and data['source_commit'] is None and not checks and not data['image']
                and data['check']=='python -B -m unittest -q' and data['request']=='Fix the addition regression in sums.py.'
                and set(data['baseline_files'])=={'sums.py','test_sums.py','README.md'})
        for path,meta in data['baseline_files'].items():
            require(not meta['executable'] and (base/path).read_bytes()==(dot.FROM/'examples/demo'/path).read_bytes())
    else:
        require(checks and policy.allowed(name,data['scopes']['editable']))
    original=(base/name).read_bytes().decode()
    require(0<len(original)<12000 and '\r' not in original)
    require(not data['baseline_files'][name]['executable'])
    policy.scan(original.encode());policy.scan(data['request'].encode())
    image=dot.image_id(data.get('image'))
    out=task/'provider-review';out.mkdir(mode=0o700)
    def test(diff,attempt):
        result=dot.check_patch(task,work,diff,data,image,checks)
        count,log=verdict(data['check'],result)
        dot.private_write(out/f'{attempt}.log',log)
        return result.returncode,count
    code,total=test(b'',0);require(code==1)
    source=original
    for i in range(1,4):
        claim=secrets.token_hex(16)
        dot.private_write(out/f'{i}.claim',claim.encode())
        value=send(dict(request=data['request'],file=name,source=source,previous_test_exit=code),claim)
        require(type(value)==dict and set(value)=={'source'} and isinstance(value['source'],str))
        fresh=value['source'].rstrip('\n')+'\n'
        require(fresh.strip() and fresh!=original and fresh!=source and len(fresh)<=16000 and not set('\r\x00')&set(fresh))
        pure_change(original,fresh)
        policy.scan(fresh.encode())
        parts=difflib.unified_diff(original.splitlines(True),fresh.splitlines(True),'a/'+name,'b/'+name)
        diff=''.join(line if line.endswith('\n') else line+'\n\\ No newline at end of file\n' for line in parts).encode()
        require(diff);policy.patch_scan(diff);policy.scope_patch(diff,data['baseline_files'],[name],[],cwd=task)
        code,n=test(diff,i);require(n==total)
        if not code:
            receipt=dict(attempt=i,tests=n,baseline=data['baseline'],image=image,file=name,sha256=hashlib.sha256(diff).hexdigest())
            dot.private_write(out/'accepted.patch',diff)
            doc=json.dumps(receipt).encode();dot.private_write(out/'.receipt',doc)
            json.loads((out/'.receipt').read_bytes());os.replace(out/'.receipt',out/'receipt.json')
            return out
        source=fresh
    raise ValueError('Correction budget exhausted; review provider-review')


def main(root,port,args):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task',type=Path);parser.add_argument('--share-file',required=True,help='Send task and this source to Dot')
    opts=parser.parse_args(args)
    key=(root/'key').read_text().strip();binding=secrets.token_hex(16)
    def send(item,claim):
        body=dict(model='astra-6.2-ultra',response_format={'type':'json_object'},messages=[
            dict(role='system',content='Return one JSON object with source, the complete replacement file. No Markdown. No tools.'),
            dict(role='user',content=json.dumps(item,ensure_ascii=False))])
        c=http.client.HTTPConnection('127.0.0.1',port,timeout=210)
        try:
            c.request('POST','/v1/chat/completions',json.dumps(body),{'Authorization':'Bearer '+key,'Content-Type':'application/json','Idempotency-Key':claim,'X-Dot-Binding':binding,'X-Dot-Store':'none'})
            r=c.getresponse();require(r.status==200)
            return json.loads(json.loads(r.read(262144))['choices'][0]['message']['content'])
        finally:c.close()
    print(repair(opts.task,opts.share_file,send))
