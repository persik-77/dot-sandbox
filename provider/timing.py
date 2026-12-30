"""Per-turn rendered response observer. Held by a JSHandle, never on window."""
if __package__:
    from . import binding as binding
else:
    import binding as binding


# Arm in the click task. Keep first, first content (for JSON) and latest snapshot,
# not an unbounded queue of copies if SSE backpressure stalls the Python reader.
# Timing starts at Python receipt; no attempt to backdate a buffered observation.
READER = r'''([mark,end,url,bound,recover,measure,boundary,prompt]) => {
    let observer, expiry, waiter, first, content, latest, stable='', closed=false;
    const body=/^[^|]+\|\s*\{\s*"content"\s*:\s*"[^"\\\s]/;
    let reveal, obscured=false, probes=0;
    let armed, length=0;
    const ms=measure && !recover ? {dom_first:null,dom_last:null,dom_hold:null,dom_terminal:null} : null;
    function close() {
        closed=true;
        observer?.disconnect(); clearTimeout(expiry); clearTimeout(reveal);
        for(const event of ['transitionend','animationend'])document.removeEventListener?.(event,onReveal,true);
        latest=first=content=undefined;
        if(waiter) waiter(null);
    }
    // A CSS fade may finish without another mutation. Only recheck an
    // already tagged, otherwise eligible but invisible article, never idle DOM.
    function checkReveal() {
        if(!waiter || !obscured || reveal || probes>=8) return;
        reveal=setTimeout(()=>{reveal=null; probes++; read();},40);
    }
    function read() {
        if(closed) return;
        if(!('''+binding.CHECK+r''')(url,bound,true)) return close();
        obscured=false;
        const target=boundary?boundary.reply(prompt):null;
        if(target===false)return close();
        const articles=boundary?(target?[target]:[]):document.querySelectorAll('article,[role=article],[data-message-author-role=assistant]');
        let result;
        for(let i=articles.length-1;i>=0;i--) {
            const node=articles[i];
            // Avoid layout and subtree selector work on old history.
            if(!node.isConnected || !node.textContent.includes(mark) || !node.getClientRects().length ||
               node.closest('[data-message-author-role=user],[data-dot-message=false],footer,nav,aside,[hidden],[aria-hidden=true]') ||
               node.querySelector('[data-message-author-role],article,[role=article],textarea,[contenteditable=true]')) continue;
            const role=node.closest('[data-message-author-role]');
            if(role && role.getAttribute('data-message-author-role')!=='assistant') continue;
            let visible=true;
            for(let el=node;el;el=el.parentElement) {
                const css=getComputedStyle(el);
                if(css.visibility!=='visible' || +css.opacity===0) {visible=false; break;}
            }
            if(!visible) {obscured=true; continue;}
            const rendered=node.innerText, offset=rendered.indexOf(mark);
            if(offset<0) continue;
            if(result!==undefined || rendered.indexOf(mark,offset+1)!==-1) return close();
            result=rendered.slice(offset);
        }
        if(result===undefined) {
            if(latest!==undefined) close(); // never serve a removed/hidden buffered frame
            else checkReveal();
            return;
        }
        if(result===latest) return;
        // Match frame()'s withheld delimiter suffix. A real rewrite, even
        // between pulls, must invalidate the turn, not become a fresh answer.
        if(!result.startsWith(stable)) return close();
        latest=stable=result;
        const tail=result.slice(mark.length);
        if(!tail.includes(end)) {
            const bar=tail.lastIndexOf('|');
            if(bar>=0 && end.startsWith(tail.slice(bar))) {
                const keep=bar===tail.indexOf('|') ? bar+1 : bar;
                stable=result.slice(0,mark.length+keep);
            }
            const payload=stable.slice(mark.length);
            if(!first && /^[^|]+\|\s*\S/.test(payload)) first=result;
            // A tool-capable client can still receive plain answer text. The
            // envelope itself isn't visible. Preserve a real growing snapshot
            // across a slow pull; Python still validates and decodes it.
            else if(first && !content && body.test(payload) && !body.test(first.slice(mark.length))) content=result;
        }
        if(ms) {
            const at=performance.now()-armed, stop=tail.indexOf(end);
            if(stop>=0) ms.dom_terminal??=at;
            const frame=stop<0 ? stable.slice(mark.length) : tail.slice(0,stop);
            const bar=frame.indexOf('|');
            const size=bar<0 ? 0 : frame.slice(bar+1).trimEnd().length;
            if(size>length) {length=size; ms.dom_first??=at; ms.dom_last=at;}
        }
        if(waiter) waiter(take());
    }
    function take() {
        const value=first ?? latest;
        first=content;
        content=undefined;
        if(ms) {
            if(ms.dom_first!==null) ms.dom_hold??=performance.now()-armed-ms.dom_first;
            return {value,ms:{...ms}};
        }
        return value;
    }
    // A native fade may outlast the bounded timer probes. A CSS event is
    // only a wake-up: recheck the complete boundary and visibility in read().
    function onReveal() { if(obscured && !closed) read(); }
    function arm() {
        for(const event of ['transitionend','animationend'])document.addEventListener?.(event,onReveal,true);
        if(ms) armed=performance.now();
        observer=new MutationObserver(read);
        observer.observe(document.documentElement,{childList:true,subtree:true,characterData:true,attributes:true,
            attributeFilter:['hidden','aria-hidden','class','style','role','data-message-author-role','data-dot-message','data-dot-quote-author','data-dot-selectable-message','data-message-id']});
        expiry=setTimeout(close,130000);
    }
    if(recover) arm();
    return {arm,close,next([last,ms]) {
        if(!observer || closed || waiter) return null;
        // Python owns the absolute deadline. Only expire abandoned readers.
        clearTimeout(expiry);
        expiry=setTimeout(close,130000);
        read();
        if(closed) return null;
        if(latest!==undefined && latest!==last) return take();
        return new Promise(resolve=>{
            const timer=setTimeout(()=>waiter(false),ms);
            waiter=value=>{clearTimeout(timer);clearTimeout(reveal);reveal=waiter=null;resolve(value);};
            probes=0; checkReveal();
        });
    }};
}'''