// Deterministic clock. CSS animations can reveal a tagged node with NO mutation.
'use strict';
const assert = require('node:assert/strict');
const make = require('node:vm').runInThisContext('('+require('node:fs').readFileSync(0,'utf8')+')');
const url='https://chatgpt.com/dots/fixture';
let now=0, seq=0, nodes=[], notify, scans=0;
const timers=new Map();
global.setTimeout=(fn,ms)=>{timers.set(++seq,{fn,at:now+ms});return seq;};
global.clearTimeout=id=>timers.delete(id);
global.performance={now:()=>now};
global.location={href:url};
global.document={documentElement:{},hasFocus:()=>true,querySelectorAll(q){
    if(!q.startsWith('article,'))return [];
    scans++;return nodes;
}};
global.getComputedStyle=e=>({visibility:'visible',opacity:now<e.show?'0':'1'});
global.MutationObserver=class {
    constructor(fn){this.fn=fn;}
    observe(){notify=this.fn;}
    disconnect(){notify=null;}
};
function advance(t){
    while(timers.size){
        const [id,{at,fn}]=[...timers].sort((a,b)=>a[1].at-b[1].at)[0];
        if(at>t)break;
        now=at;timers.delete(id);fn();
    }
    now=t;
}
function node(show=80, text='Bt|worker|A') {
    return {textContent:text,innerText:text,isConnected:true,show,
        getAttribute:()=> 'assistant',getClientRects:()=>[{}],querySelector:()=>null,
        closest(q){return q==='[data-message-author-role]'?this:null;}};
}
function open(timed=false) {
    assert.equal(timers.size,0);
    now=scans=0;nodes=[];location.href=url;
    const r=make(['Bt|','|Et',url,false,false,timed]);
    r.arm();return r;
}
(async()=>{
    let r=open();
    const waiting=r.next([null,1000]);
    advance(10);nodes=[node()];notify();
    advance(70);assert.ok(notify);
    advance(1000);
    const value=await waiting;
    assert.equal(value,'Bt|worker|A','animation reveal missed before 1000ms heartbeat');
    r.close();

    // A long transition can end between the bounded probes and the next pull.
    const listeners=new Map();
    document.addEventListener=(name,fn)=>listeners.set(name,fn);
    document.removeEventListener=(name,fn)=>{if(listeners.get(name)===fn)listeners.delete(name);};
    r=open(true);const late=r.next([null,1000]);
    advance(10);nodes=[node(510)];notify();advance(520);
    listeners.get('transitionend')?.({target:nodes[0]});
    advance(600);nodes=[node(0,'Bt|worker|ABC|Et')];notify();
    const early=await late;
    assert.equal(early.value,'Bt|worker|A');assert.equal(early.ms.dom_first,520);
    assert.equal((await r.next([early.value,10])).value,'Bt|worker|ABC|Et');
    r.close();assert.equal(listeners.size,0);
    r=open();const idle=r.next([null,1000]);advance(1000);
    assert.equal(await idle,false);assert.equal(scans,1);r.close();
    r=open();nodes=[node(2000)];const hidden=r.next([null,1000]);advance(1000);
    assert.equal(await hidden,false);assert.ok(scans<=10);r.close();
    for(const mode of ['duplicate','changed','closed']){
        r=open();nodes=[node()];const pending=r.next([null,1000]);
        if(mode==='changed')location.href=url+'2';
        if(mode==='duplicate')nodes.push(node());
        if(mode==='closed')r.close();
        advance(1000);assert.equal(await pending,null);assert.equal(notify,null);
    }
    r=open(true);advance(10);nodes=[node()];notify();
    const prefix=r.next([null,1000]);advance(200);
    const first=await prefix;
    assert.equal(first.value,'Bt|worker|A');
    assert.ok(first.ms.dom_first>=80 && first.ms.dom_first<=130);
    assert.equal(first.ms.dom_hold,0);
    nodes=[node(0,'Bt|worker|ABC')];notify();
    advance(240);nodes=[node(0,'Bt|worker|ABC|Et')];notify();
    const final=await r.next([first.value,1000]);
    assert.equal(final.ms.dom_last,200);assert.equal(final.ms.dom_terminal,240);
    r.close();
    r=open(true);advance(30);nodes=[node(0)];notify();
    advance(60);nodes=[node(0,'Bt|worker|AB|Et')];notify();advance(90);
    const buffered=await r.next([null,1000]);
    assert.equal(buffered.value,'Bt|worker|A');
    assert.deepEqual(buffered.ms,{dom_first:30,dom_hold:60,dom_last:60,dom_terminal:60});
    r.close();assert.equal(timers.size,0);
    console.log('CSS reveal at 80 ms, observed at',first.ms.dom_first,'ms; fixture only');
})().catch(err=>{console.error(err);process.exit(1);});
