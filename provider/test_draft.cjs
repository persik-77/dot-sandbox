// Exercise the exact fill and scoped withdrawal scripts; no browser or network.
'use strict';
const assert = require('node:assert/strict');
const [create, fill] = JSON.parse(require('node:fs').readFileSync(0,'utf8'))
    .map(source => require('node:vm').runInThisContext('('+source+')'));
global.HTMLTextAreaElement = class {
    get value(){return this.text;}
    set value(value){this.text=value;}
};
global.InputEvent = class {constructor(type){this.type=type;}};
global.MutationObserver = class {
    observe(edit){this.edit=edit;}
    takeRecords(){return this.edit.mutations;}
    disconnect(){}
};
for(const kind of ['own','existing','changed','edited-back','mutation','moved','detached','foreign-card',
                   'foreign-file','busy','wrong-page','two-editors','rich','plain-editable']) {
    let root={querySelector:q=>q==='cards'?card:busy}, card=false, busy=false, file=false, count=1;
    const listeners = new Map(), area=!['rich','plain-editable'].includes(kind);
    const edit = Object.assign(area?new HTMLTextAreaElement():{}, {
        isConnected:true,isContentEditable:!area,matches:()=>false,closest:()=>root,
        children:[],querySelector:()=>null,querySelectorAll:()=>[],getClientRects:()=>[{}], mutations:[],
        addEventListener:(k,fn)=>listeners.set(k,fn), removeEventListener:k=>listeners.delete(k),
        dispatchEvent:event=>listeners.get(event.type)?.(), focus:()=>{document.activeElement=edit;},
        replaceChildren:()=>{edit.innerText=edit.textContent='';}
    });
    edit.value=area?(kind==='existing'?'foreign':''):undefined;
    const value=()=>edit.value ?? edit.innerText;
    global.location={href:'fixture'};
    global.document={body:{textContent:''},hasFocus:()=>true,
        querySelectorAll:q=>q.startsWith('textarea')?Array(count).fill(edit):
                            q==='input[type=file]'?[{files:file?[{}]:[]}]:[],
        createRange:()=>({selectNodeContents(){}}),
        execCommand:(_cmd,_ui,text)=>{edit.textContent=edit.innerText=text;}};
    global.getSelection=()=>({removeAllRanges(){},addRange(){}});
    const lease=create(edit);
    const result=fill([edit,'own prompt','fixture',false,'composer','cards','remove','Btag|',null,lease]);
    if(kind==='existing'){
        assert.equal(result,'refused');assert.equal(value(),'foreign');assert.equal(lease.withdraw,undefined);continue;
    }
    assert.equal(result,true);assert.equal(value(),'own prompt');
    if(kind==='changed')edit.value='foreign';
    if(kind==='edited-back')edit.dispatchEvent(new InputEvent('input'));
    if(kind==='mutation')edit.mutations.push({});
    if(kind==='moved')root={querySelector:()=>false};
    if(kind==='detached')edit.isConnected=false;
    if(kind==='foreign-card')card=true;
    if(kind==='foreign-file')file=true;
    if(kind==='busy')busy=true;
    if(kind==='wrong-page')location.href='other';
    if(kind==='two-editors')count=2;
    if(kind==='rich')edit.querySelectorAll=()=>[{matches:()=>false}];
    const before=value(), eligible=['own','plain-editable'].includes(kind);
    if(kind==='mutation'){
        assert.equal(lease.owns(edit),false);edit.mutations=[];
    }
    assert.equal(lease.withdraw(),eligible,kind);
    assert.equal(value(),eligible?'':before,kind);
    lease.close();assert.equal(lease.withdraw(),false);assert.equal(listeners.size,0);
}
