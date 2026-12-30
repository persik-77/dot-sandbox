// Deterministic rendered-node fixture. Reads the production READER from Python.
'use strict';
const lines = require('node:readline').createInterface({input:process.stdin});
let notify, reader, nodes=[];
const visible = {getClientRects:()=>[{}]};
global.document={documentElement:{},querySelectorAll:q=>q.startsWith('article,') ? nodes :
    q.startsWith('[data-testid=profile-button]') ? [visible] : []};
global.getComputedStyle=()=>({visibility:'visible',opacity:'1'});
global.MutationObserver=class {
    constructor(fn){this.fn=fn;}
    observe(){notify=this.fn;}
    disconnect(){notify=null;}
};
lines.on('line',async line=>{
    const request=JSON.parse(line);
    if(request.script){
        global.location={href:request.args[2]};
        reader=require('node:vm').runInThisContext('('+request.script+')')(request.args);
        reader.arm();
    } else if(request.next){
        console.log(JSON.stringify(await reader.next(request.next)));
    } else if(request.close){
        reader.close();lines.close();
    } else {
        const value=request.snapshot;
        nodes=[{...visible,textContent:value,innerText:value,isConnected:true,
            getAttribute:()=> 'assistant',querySelector:()=>null,
            closest(q){return q==='[data-message-author-role]' ? this : null;}}];
        notify();
    }
});
