"""Exercise access.py itself on a synthetic accessibility tree, no desktop."""
import asyncio
import hashlib
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

if __name__ == '__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parent))
from transport import Accessible, TransportError
import performance070 as perf


URL = 'https://chatgpt.com/dots/offline'
TARGET = hashlib.sha256(URL.encode()).hexdigest()


def run_worker():
    # This fixture is launched with -IB. Never import real GI or invoke xclip.
    fake = ModuleType('gi.repository')
    setattr(fake,'Atspi',Mock())
    setattr(fake,'GLib',Mock())
    sys.modules['gi'] = Mock()
    sys.modules['gi.repository'] = fake
    import access
    access.pump = lambda: None
    nodes = {key:Mock(name=key) for key in ('desktop','chrome','win','page','main','edit','send','feed','reply','text','empty')}
    desktop,chrome,win,page,main,edit,send,feed,reply,text,empty = nodes.values()
    fake.Atspi.get_desktop.return_value = desktop
    for node,children in [(desktop,[chrome]),(chrome,[win]),(feed,[reply,empty]),(reply,[text])]:
        node.get_child_count.return_value = len(children)
        node.get_child_at_index.side_effect = children.__getitem__
    chrome.get_name.return_value = 'Google Chrome'
    win.get_name.return_value = 'Dot - Google Chrome'
    page.get_role_name.return_value = 'document web'
    page.get_document_attributes.return_value = {'URI':URL}
    edit.get_role_name.return_value = 'entry'
    edit.get_name.return_value = 'Message'
    edit.get_child_count.return_value = 1
    send.get_name.return_value = 'Send'
    send.get_action_name.return_value = 'click'
    reply.get_name.return_value = 'dot'
    reply.get_role_name.return_value = 'article'
    text.get_role_name.return_value = 'static'
    access.down = lambda node,path: {(win,'005213'):page, (page,'00021'):main,
        (main,'1000000100000000'):feed,(main,'1000000100011000111'):edit,
        (main,'1000000100011000113'):send}[node,path]
    draft = ''
    clipboard = b''
    edit.get_child_at_index.return_value.get_text.side_effect = lambda *_: draft or '\ufffc\n'
    send.get_state_set.return_value.contains.side_effect = lambda _: bool(draft)
    def run(argv,**kwargs):
        nonlocal draft,clipboard
        if argv[0]=='xclip':clipboard = kwargs['input']
        else:
            assert argv == ['xdotool','key','ctrl+v']
            draft += clipboard.decode()
    def submit(_):
        nonlocal draft
        if draft == 'lost':raise AssertionError('must not click after losing focus')
        text.get_name.return_value = 'B'+draft+'|helper|'+draft+'|E'+draft
        draft = ''
        return True
    send.do_action.side_effect = submit
    emit = access.emit
    def lose_focus(kind,**kwargs):
        if kind=='prepared' and draft=='lost':win.get_state_set.return_value.contains.return_value=False
        emit(kind,**kwargs)
    access.emit = lose_focus
    with patch.object(access.subprocess,'run',run), patch.object(access.subprocess,'check_output',lambda *_a,**_k:clipboard):
        access.main(sys.argv[1:])


class WorkerProtocol(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        d = self.driver = Accessible(TARGET)
        d.command = [sys.executable,'-IB',str(Path(__file__).resolve())]
        self.addAsyncCleanup(d.close)
        await d.warm()

    async def test_real_worker_loop_and_readonly_probe(self):
        d = self.driver
        assert d.proc
        pid = d.proc.pid
        await d.probe()
        self.assertTrue(perf.health(d)['ready'])
        for nonce in ('first','second'):
            values = [s async for s in d.turn(nonce,nonce,asyncio.Event())]
            self.assertEqual(values,['helper|'+nonce])
            assert d.proc
            self.assertEqual(pid,d.proc.pid)
            self.assertFalse(perf.stats(d).pending)
        self.assertEqual(perf.health(d)['samples'],2)

    async def test_focus_lost_between_prepare_and_commit(self):
        d = self.driver
        with self.assertRaises(TransportError):
            await anext(d.turn('lost','lost',asyncio.Event()))
        self.assertIsNone(d.submitted_at)
        self.assertIsNone(d.proc)
        self.assertTrue(perf.health(d)['pending_verification'])

    async def test_rebound_address_not_sent(self):
        d = self.driver
        d.url_hash='different'
        with self.assertRaises(TransportError):
            await anext(d.turn('other','other',asyncio.Event()))
        self.assertFalse(perf.health(d)['pending_verification'])
        self.assertIsNone(d.submitted_at)


if __name__ == '__main__':
    run_worker()
