"""Opt-in Linux Chrome accessibility driver. Run as the desktop owner."""
import hashlib,json,os,subprocess,sys,time,warnings
import gi
gi.require_version('Atspi','2.0')
from gi.repository import Atspi as A, GLib
warnings.filterwarnings('ignore',category=DeprecationWarning)

def check(ok):
    if not ok:raise RuntimeError('unexpected Dot window, draft or layout')

def children(x):
    return [x.get_child_at_index(i) for i in range(x.get_child_count())]

def down(x,indices):
    for i in indices:x=x.get_child_at_index(int(i))
    return x

def pump():
    context=GLib.MainContext.default()
    for _ in range(64):
        if not context.iteration(False):break

def emit(kind,**data):print(json.dumps(dict(kind=kind,at=time.monotonic(),**data)),flush=True)

def visible_text(node):
    role=node.get_role_name()
    if role in ('heading','push button','image','toggle button'):return ''
    if role=='static':return node.get_name() or ''
    return ''.join(visible_text(c) for c in children(node))

def run(request,worker=False,probe=False):
    # Never carry window, document, composer, feed or response state across turns.
    start=time.monotonic();tag=request.get('tag')
    pump();desktop=A.get_desktop(0);desktop.clear_cache()
    wins=[w for app in children(desktop) if app.get_name()=='Google Chrome' for w in children(app) if w.get_name()=='Dot - Google Chrome' and w.get_state_set().contains(A.StateType.ACTIVE)]
    check(len(wins)==1);win=wins[0];page=down(win,'005213')
    def guard():
        pump();win.clear_cache();page.clear_cache()
        check(win.get_state_set().contains(A.StateType.ACTIVE) and win.get_name()=='Dot - Google Chrome')
        check(page.get_role_name()=='document web' and down(win,'005213')==page)
        url=page.get_document_attributes()['URI'];check(url.startswith('https://chatgpt.com/dots/') and hashlib.sha256(url.encode()).hexdigest()==request['hash'])
    guard();main=down(page,'00021');feed=down(main,'1000000100000000');edit=down(main,'1000000100011000111');send=down(main,'1000000100011000113')
    check(edit.get_role_name()=='entry' and edit.get_name()=='Message' and edit.get_state_set().contains(A.StateType.EDITABLE))
    check(send.get_name()=='Send' and send.get_action_name(0)=='click' and not send.get_state_set().contains(A.StateType.ENABLED))
    check(edit.get_child_count()==1 and edit.get_child_at_index(0).get_text(0,-1)=='\ufffc\n')
    check(feed.get_child_count()>=2 and feed.get_child_at_index(feed.get_child_count()-2).get_role_name()=='article')
    if probe:
        guard();emit('available');return
    prompt=request['prompt'];check(prompt and tag)
    check(edit.grab_focus());until=time.monotonic()+3
    while time.monotonic()<until:
        guard();edit.clear_cache()
        if edit.get_state_set().contains(A.StateType.FOCUSED):break
        time.sleep(.04)
    else:raise RuntimeError('composer not focused')
    for i in range(0,len(prompt),2400):
        chunk=prompt[i:i+2400]
        subprocess.run(['xclip','-selection','clipboard'],input=chunk.encode(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=3,check=True)
        check(subprocess.check_output(['xclip','-selection','clipboard','-o'],timeout=3)==chunk.encode())
        guard();check(edit.get_state_set().contains(A.StateType.FOCUSED))
        subprocess.run(['xdotool','key','ctrl+v'],timeout=3,check=True)
        until=time.monotonic()+5
        while time.monotonic()<until:
            guard();check(edit.get_state_set().contains(A.StateType.FOCUSED))
            s=edit.get_child_at_index(0).get_text(0,-1).rstrip('\n')
            if s==prompt[:i+len(chunk)] and send.get_state_set().contains(A.StateType.ENABLED):break
            time.sleep(.035)
        else:raise RuntimeError('draft mismatch; inspect before retry')
    subprocess.run(['xclip','-selection','clipboard'],input=b' ',stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=3,check=True)
    def ready():
        guard();edit.clear_cache();send.clear_cache()
        check(down(page,'00021')==main and down(main,'1000000100011000111')==edit and down(main,'1000000100011000113')==send)
        check(edit.get_state_set().contains(A.StateType.FOCUSED) and edit.get_state_set().contains(A.StateType.EDITABLE))
        check(edit.get_child_count()==1 and edit.get_child_at_index(0).get_text(0,-1).rstrip('\n')==prompt)
        check(send.get_name()=='Send' and send.get_action_name(0)=='click' and send.get_state_set().contains(A.StateType.ENABLED))
        guard()
    ready()
    if worker:
        emit('prepared',tag=tag)
        check(json.loads(sys.stdin.readline())=={'submit':tag})
        ready()
    check(send.do_action(0));emit('submitted',tag=tag,seconds=round(time.monotonic()-start,3))
    last=None;seen=False;until=time.monotonic()+125
    while time.monotonic()<until:
        guard();check(down(main,'1000000100000000')==feed);count=feed.get_child_count()
        for i in range(count-1,max(-1,count-5),-1):
            article=feed.get_child_at_index(i)
            if not article or article.get_role_name()!='article':continue
            if article.get_name()=='You':
                if not seen and tag in visible_text(article):
                    seen=True;emit('echo',tag=tag,seconds=round(time.monotonic()-start,3))
                break
            if article.get_name()!='dot':continue
            s=visible_text(article)
            if 'B'+tag+'|' not in s:continue
            if s!=last:
                guard();emit('text',tag=tag,value=s,seconds=round(time.monotonic()-start,3));last=s
            if '|E'+tag in s:return
            break
        time.sleep(.075)
    raise RuntimeError('timeout')

def main(args):
    A.init()
    if args==['--worker']:
        emit('ready')
        while True:
            line=sys.stdin.readline()
            if not line:return
            request=json.loads(line);del line
            run(request,worker=True)
            emit('done',tag=request['tag']);del request
    else:
        check(args in ([],['--probe']))
        run(json.loads(sys.stdin.readline()),probe=bool(args))

if __name__=='__main__':
    try:main(sys.argv[1:])
    except Exception:raise SystemExit(1) from None
