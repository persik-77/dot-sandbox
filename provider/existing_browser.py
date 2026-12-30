"""Explicit, exclusive use of a previously populated Dot thread. No transcript export."""
import os
import tempfile

# Never transfer old message bodies to Python. Keep the comparison in this renderer.
CAPTURE = r"""(fresh=false) => {
 const nativeLayout=()=>!!document.querySelector('article[data-dot-quote-author]');
 let native=nativeLayout();
 const all=()=>[...document.querySelectorAll(native?'article,[data-message-author-role]':'[data-message-author-role],article[data-dot-quote-author]')];
 const body=n=>{
   if(!native)return n;
   const content=n.querySelectorAll('[data-dot-selectable-message]');
   return content.length===1 && content[0].closest('article')===n?content[0]:null;
 };
 const id=n=>n.closest('[data-message-id]')?.dataset.messageId;
 const role=n=>{
   if(!native)return n.dataset.messageAuthorRole;
   if(n.tagName!=='ARTICLE'||n.hasAttribute('data-message-author-role')||!n.dataset.messageId||!body(n))return null;
   const who=n.dataset.dotQuoteAuthor;
   if(who==='You'&&!n.hasAttribute('data-dot-message'))return 'user';
   if(who==='dot'&&n.dataset.dotMessage==='true')return 'assistant';
   return null;
 };
 const key=n=>[id(n),role(n),body(n)?.textContent];
 const shown=n=>n.getClientRects().length && !n.closest('[hidden],[aria-hidden=true],aside,nav,footer') && getComputedStyle(n).visibility==='visible';
 const nodes=all(), saved=nodes.map(key), ids=new Set(saved.map(a=>a[0]));
 if(!(fresh && !nodes.length) && (!nodes.length || !shown(nodes.at(-1)) || role(nodes.at(-1))!=='assistant' || !body(nodes.at(-1))?.textContent.trim() || (native && nodes.at(-1).hasAttribute('data-message-render-skipped')) ||
    ids.size!==nodes.length || saved.some(([i,r])=>!i || !['user','assistant','system','tool'].includes(r))))return null;
 const prefix=a=>a.length>=nodes.length && nodes.every((n,i)=>n===a[i] && id(n)===saved[i][0] && role(n)===saved[i][1] && body(n)?.textContent===saved[i][2]);
 let answer=null, user=null, uid=null, aid=null, failure=0;
 const fail=code=>{failure=code;return false;};
 return {
  hash:async()=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(JSON.stringify([location.href,saved])))),x=>x.toString(16).padStart(2,'0')).join(''),
  base:()=>{const a=all();return prefix(a)&&a.length===nodes.length&&(!nodes.length||shown(nodes.at(-1)));},
  error:()=>failure,
  reply(prompt){
   if(failure)return false;
   // A new conversation has no author metadata until the first pair mounts.
   if(!nodes.length && !user)native=nativeLayout();
   if(native!==nativeLayout())return fail(14);
   const a=all(); if(!prefix(a))return fail(1);
   if(a.length>nodes.length+2)return fail(2);
   const [u,v]=a.slice(nodes.length);
   if(!u)return user?fail(3):null;
   if(user&&(uid!==id(u)||(!native&&user!==u)))return fail(4);
   // Native React may insert a partially mounted pair in a single mutation.
   // Wait without reading until the sender can be verified; reject explicit
   // contradictory evidence and expire incomplete turns via the reader.
   if(native&&!user){
    const who=u.dataset.dotQuoteAuthor;
    if(ids.has(id(u))||u.hasAttribute('data-message-author-role')||
       u.hasAttribute('data-dot-message')||u.querySelectorAll('[data-dot-selectable-message]').length>1||
       (who&&who!=='You'))return fail(10);
    if(v&&(v.dataset.dotQuoteAuthor==='You'||ids.has(id(v))||v.hasAttribute('data-message-author-role')))return fail(11);
    if(!shown(u)||!body(u)||!id(u)||!who||!body(u).innerText.trim())return null;
   }
   if(!shown(u))return fail(5);
   if(!id(u)||ids.has(id(u)))return fail(12);
   if(role(u)!=='user')return fail(13);
   if(body(u).innerText.trim()!==prompt.trim())return fail(6);
   user=u;uid=id(u);
   if(!v)return answer?fail(7):null;
   // A native Dot answer may mount before its text container. No read or
   // submission is allowed until every role, ID and echo check succeeds.
   if(native&&!answer&&v.tagName==='ARTICLE'&&v.dataset.dotMessage==='true'&&
      v.dataset.dotQuoteAuthor==='dot'&&!v.hasAttribute('data-message-author-role')&&
      id(v)&&!ids.has(id(v))&&id(v)!==id(u)&&!v.querySelector('[data-dot-selectable-message]')&&
      [...v.childNodes].every(c=>c.nodeName==='TIME'||!c.textContent.trim()))return null;
   if(answer&&(aid!==id(v)||(!native&&answer!==v)))return fail(8);
   if(role(v)!=='assistant'||!id(v)||ids.has(id(v))||id(v)===id(u))return fail(9);
   answer=v;aid=id(v);return body(v);
  }
 };
}"""


async def capture(page, *, fresh=False):
    handle=await page.evaluate_handle(CAPTURE, fresh)
    try:
        stamp=await handle.evaluate('x=>x && x.hash()')
        if not stamp or not await handle.evaluate('x=>x.base()'):
            raise ValueError('Unstable or unsupported conversation boundary')
        return handle,stamp
    except BaseException:
        await handle.dispose()
        raise


async def advance(page, previous, prompt, last):
    # Keep both handles in the page. Hash, recheck after the asynchronous
    # digest and bind the actual final answer in one renderer round trip.
    handle=await page.evaluate_handle(CAPTURE)
    try:
        stamp=await handle.evaluate("""async (next,[old,prompt,last])=>{
            if(!next)return null;
            const stamp=await next.hash();
            const v=old.reply(prompt);
            return v && next.base() && v.innerText.includes(last) ? stamp : null;
        }""",[previous,prompt,last])
        if not stamp:raise ValueError('Unconfirmed reply')
        return handle,stamp
    except BaseException:
        await handle.dispose()
        raise


def persist(root, stamp):
    f = tempfile.NamedTemporaryFile(dir=root, delete=False)
    name = f.name
    try:
        f.write(stamp.encode('ascii'))
        f.flush()
        os.fsync(f.fileno())
        # Windows cannot replace a file that this process still has open.
        if os.name == 'nt':
            f.close()
        os.replace(name, root / 'existing-boundary')
        if os.name == 'nt':
            # The file is already fsynced. Directory handles on Windows often
            # reject FlushFileBuffers; the replace itself is the durable step.
            from windows.win_os import flush_directory
            flush_directory(root)
        else:
            fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        if not f.closed:
            f.close()
        if os.path.exists(name):
            os.unlink(name)