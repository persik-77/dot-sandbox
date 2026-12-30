// Minimal synthetic DOM for the synchronous guard, not a Playwright substitute.
const assert = require('node:assert/strict');
const [source, args, preflight] = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const click = require('node:vm').runInThisContext('(' + source + ')');
const scroll = require('node:vm').runInThisContext('(' + preflight + ')');
global.innerWidth=1600; global.innerHeight=1000;
global.location = {href: args[1]};
global.getComputedStyle = e => ({visibility:'visible', opacity:e.opacity ?? '1'});
class Element {
    constructor(tag, parent, attrs={}) {
        this.tagName = tag.toUpperCase(); this.parentElement = parent;
        this.attrs = attrs; this.isConnected = true; this.children = [];
        if (parent) parent.children.push(this);
    }
    getAttribute(key) { return this.attrs[key] ?? null; }
    hasAttribute(key) { return key in this.attrs; }
    matches(selectors) {
        return selectors.split(',').some(q => {
            if(q.endsWith(':not([data-composer-body] *)')) {
                if(this.parentElement?.closest('[data-composer-body]')) return false;
                q=q.slice(0,q.indexOf(':not('));
            }
            const tag = q.match(/^\w+/)?.[0];
            if (tag && this.tagName !== tag.toUpperCase() || q.startsWith(':')) return false;
            const attrs = [...q.matchAll(/\[([\w-]+)(?:="?([^"\]]+)"?)?\]/g)];
            return !!(tag || attrs.length) && attrs.every(([,k,v]) => this.hasAttribute(k) && (!v || this.attrs[k] === v));
        });
    }
    closest(q) { return this.matches(q) ? this : this.parentElement?.closest(q) ?? null; }
    contains(e) { return e === this || !!e?.parentElement && this.contains(e.parentElement); }
    querySelectorAll(q) { return this.children.flatMap(e => [...(e.matches(q) ? [e] : []), ...e.querySelectorAll(q)]); }
    querySelector(q) { return this.querySelectorAll(q)[0] ?? null; }
    getClientRects() { return [{}]; }
    getBoundingClientRect() { return {x:0, y:0, width:12, height:12, top:0, left:0, right:12, bottom:12}; }
}
function run(kind, expected) {
    const body = new Element('body'); body.textContent = '';
    const host = new Element('main', body);
    const root = kind==='page' ? host : new Element(kind==='form' || kind==='foreign' ? 'form' : 'div', host);
    const marked = !['direct','page','form','composer','foreign','separate','outside'].includes(kind);
    const footer = {'data-composer-footer-responsive':'','data-composer-rows':''};
    let editorParent = root, parent = ['foreign','separate','outside'].includes(kind) ? new Element('div',host) : root;
    if (marked) {
        // The two controls have separate branches, five levels below the footer.
        Object.assign(root.attrs,footer);
        const input = new Element('div',new Element('div',new Element('div',root)),{'data-composer-input':''});
        editorParent = new Element('div',input,{'data-composer-input-layout':'',role:'presentation'});
        new Element(kind==='history' ? 'article' : 'div',root);
        let owner = root;
        if (kind==='moved') owner = body;
        if (kind==='otherFooter') owner = new Element('div',host,footer);
        if (kind==='nested') owner = new Element('div',root,footer);
        const controls = new Element('div',owner,{'data-composer-trailing-controls':''});
        parent = new Element('div',new Element('div',new Element('div',controls)));
        if (kind==='noInput') delete input.attrs['data-composer-input'];
        if (kind==='noControls') delete controls.attrs['data-composer-trailing-controls'];
        if (kind==='noRows') delete root.attrs['data-composer-rows'];
        if (kind==='noFooter') delete root.attrs['data-composer-footer-responsive'];
        if (kind==='duplicateControls') new Element('div',root,{'data-composer-trailing-controls':''});
        if (kind==='dialog') host.attrs.role='dialog';
    }
    const edit = new Element('div',editorParent,{contenteditable:'true',role:'textbox'});
    edit.innerText = 'payload'; edit.isContentEditable = true;
    const button = new Element('button',parent,{'aria-label':'Send',type:'button'});
    if (marked && kind!=='noMarkdown') edit.attrs['data-composer-markdown']='';
    if (marked && kind!=='noAction') button.attrs['data-composer-primary-action']='';
    if (kind==='composer') root.attrs['data-testid']='composer';
    button.form = button.closest('form');
    let sent = 0, armed = 0;
    assert.equal(args.at(-1),null); // optional attach-existing boundary follows reader
    args[args.length-2] = {arm() { assert.equal(sent,0); ++armed; }};
    button.click = () => { assert.equal(armed,1); ++sent; };
    if (kind==='wrongType') button.attrs.type='submit';
    if (kind==='transparent') root.opacity='0';
    if (kind==='inert') edit.attrs.inert='';
    if (kind==='otherOwner') edit.attrs.form='external';
    if (kind==='outside') root.attrs['data-testid']='composer';
    if (kind==='wrongRole') delete edit.attrs.role;
    if (kind==='otherForm') button.form = new Element('form',body);
    if (kind==='duplicate') new Element('button',host,{'aria-label':'Send'});
    if (kind==='secondEdit') new Element('textarea',host);
    if (kind==='draft') edit.innerText='changed';
    if (kind==='disabled') button.disabled=true;
    global.document = {body, hasFocus:()=>kind!=='blurred', querySelectorAll:q=>body.querySelectorAll(q),
        querySelector:q=>body.querySelector(q), elementFromPoint:()=>kind==='overlay'?host:button};
    const owned = scroll(button,[edit,args[2],args[0],args[1],args[5]]);
    if (expected || kind==='lateMove') assert.equal(owned,true,kind);
    if (['moved','direct','otherFooter','noAction','nested'].includes(kind)) assert.equal(owned,false,kind);
    assert.equal(sent,0,kind);
    if (kind==='lateMove') {
        const controls = button.closest('[data-composer-trailing-controls]');
        root.children.splice(root.children.indexOf(controls),1);
        controls.parentElement = body;
        body.children.push(controls);
    }
    assert.equal(click([button,edit,...args]),expected,kind);
    assert.equal(sent,Number(expected),kind);
    assert.equal(armed,Number(expected),kind);
}
for (const kind of ['form','composer','marked']) run(kind,true);
for (const kind of ['direct','separate','foreign','page','wrongRole','wrongType','otherForm','history','duplicate','secondEdit','draft','disabled','overlay','blurred','transparent','inert','otherOwner','outside',
                    'moved','lateMove','otherFooter','nested','noInput','noControls','noRows','noFooter','noMarkdown','noAction','duplicateControls','dialog']) run(kind,false);
