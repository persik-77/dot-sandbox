// Exercise the exact observer source without Playwright or a browser.
'use strict';
const assert = require('node:assert/strict');
const make = require('node:vm').runInThisContext('('+require('node:fs').readFileSync(0,'utf8')+')');
const url='https://chatgpt.com/dots/fixture';
let articles=[], notify=null;
global.location={href:url};
global.document={documentElement:{},hasFocus:()=>true,
    querySelectorAll:q=>q.startsWith('article,') ? articles : []};
global.getComputedStyle=e=>({visibility:'visible',opacity:e.opacity ?? '1'});
global.MutationObserver=class {
    constructor(fn){this.fn=fn;}
    observe(){assert.equal(notify,null);notify=this.fn;}
    disconnect(){notify=null;}
};
function node(value,role='assistant') {
    return {textContent:value,innerText:value,isConnected:true,
        getAttribute:()=>role, getClientRects:()=>[{}], querySelector:()=>null,
        closest(q){return q==='[data-message-author-role]' ? this : null;}};
}
function show(...nodes) { articles=nodes;notify(); }
function reader() {
    articles=[];
    const r=make(['Bt|','|Et',url,false,false]);
    assert.equal(notify,null);r.arm();return r;
}
(async()=>{
    // Active reads must renew the idle timer; orphaned readers must expire.
    const timers=new Map(), saveSet=global.setTimeout, saveClear=global.clearTimeout;
    try {
        global.setTimeout=(fn,delay)=>{const key={};timers.set(key,{fn,delay});return key;};
        global.clearTimeout=key=>timers.delete(key);
        const live=reader(), [old]=timers.keys();
        const pending=live.next([null,1000]);
        assert(!timers.has(old),'reader expires despite active polling');
        assert.equal(timers.size,2);
        [...timers.values()].find(x=>x.delay===130000).fn();
        assert.equal(await pending,null);
        assert.equal(notify,null);
        assert.equal(timers.size,0);
    } finally {global.setTimeout=saveSet;global.clearTimeout=saveClear;}
    // Python hasn't received the click acknowledgement yet. Both snapshots
    // really occurred; no reconstruction from the terminal string is allowed.
    let r=reader();
    show(node('Bt|h|A'));
    show(node('Bt|h|Aβ|Et'));
    assert.equal(await r.next([null,1]),'Bt|h|A');
    assert.equal(await r.next(['Bt|h|A',1]),'Bt|h|Aβ|Et');
    r.close();assert.equal(notify,null);

    // The first envelope bytes are not visible SSE content. Retain the
    // first actual answer prefix too, even during a slow click ack.
    r=reader();
    const header='Bt|h|{"content":"';
    show(node(header));show(node(header+'α'));show(node(header+'αβ"}|Et'));
    assert.equal(await r.next([null,1]),header);
    assert.equal(await r.next([header,1]),header+'α');
    assert.equal(await r.next([header+'α',1]),header+'αβ"}|Et');
    r.close();

    // Slow pull: retain the first real growth after a consumed prefix, not
    // only the terminal frame. No interpolation or splitting of final text.
    r=reader();show(node('Bt|h|A'));
    assert.equal(await r.next([null,1]),'Bt|h|A');
    show(node('Bt|h|AB'));show(node('Bt|h|ABC|Et'));
    assert.equal(await r.next(['Bt|h|A',1]),'Bt|h|AB');
    assert.equal(await r.next(['Bt|h|AB',1]),'Bt|h|ABC|Et');
    r.close();
    r=reader();show(node('Bt|h|A'));await r.next([null,1]);
    show(node('Bt|h|AB'));show(node('Bt|h|Z|Et'));
    assert.equal(await r.next(['Bt|h|A',1]),null);

    r=reader();
    const first=r.next([null,10]);
    show(node('Bt|h|ONLY|Et'));
    assert.equal(await first,'Bt|h|ONLY|Et');
    assert.equal(await r.next(['Bt|h|ONLY|Et',1]),false);
    r.close();

    r=reader();
    show(node('Bt|h|echo','user'),node('Bt|h|system','system'),
         {...node('Bt|h|hidden'),opacity:'0'},node('Bold|h|previous|Eold'));
    assert.equal(await r.next([null,1]),false);
    show(node('Bt|h|A|E'));
    assert.equal(await r.next([null,1]),'Bt|h|A|E');
    const pending=r.next(['Bt|h|A|E',10]);
    show(node('Bt|h|AB'));
    assert.equal(await pending,'Bt|h|AB');
    show(node('Bt|h|rewrite'));
    assert.equal(await r.next(['Bt|h|AB',1]),null);
    assert.equal(notify,null);

    r=reader();show(node('Bt|h|A'),node('Bt|h|A'));
    assert.equal(await r.next([null,1]),null);
    r=reader();show(node('Bt|h|A'));show();
    assert.equal(await r.next([null,1]),null);
    r=reader();show(node('Bt|h|A'));
    location.href=url+'2';
    assert.equal(await r.next([null,1]),null);
    assert.equal(notify,null);
})().catch(err=>{console.error(err);process.exit(1);});
