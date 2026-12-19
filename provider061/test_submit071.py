"""Run the pinned scroll and final Browser._submit guards in Node, without a browser."""
import asyncio
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import AsyncMock, Mock

from transport import Browser, TransportError


class Submit(unittest.IsolatedAsyncioTestCase):
    async def test_click_boundary(self):
        driver = Browser()
        driver.url = 'https://chatgpt.com/dots/fixture'
        driver.page = page = Mock()
        driver.guard = AsyncMock()
        driver.has_attachments = AsyncMock(return_value=False)
        editor, send = AsyncMock(), AsyncMock()
        page.locator.side_effect = [editor, send]
        editor.count.return_value = send.count.return_value = 1
        editor.evaluate.return_value = 'payload'
        editor.element_handle.return_value.evaluate.side_effect = [True, 'payload']
        send.is_enabled.return_value = True
        scroll = send.element_handle.return_value.evaluate
        scroll.return_value = True
        page.evaluate = AsyncMock(side_effect=[False, True, False])
        with self.assertRaisesRegex(TransportError, 'submit guard failed'):
            await driver._submit('payload', None, asyncio.Event(), 'hello')
        script, args = page.evaluate.call_args.args
        self.assertIn('button.click()', script)
        preflight, pinned = scroll.call_args.args
        self.assertIs(pinned[0], args[1])
        self.assertEqual(pinned[1], args[4])
        subprocess.run(['node', str(Path(__file__).with_name('submit071.cjs'))],
                       input=json.dumps([script, args[2:], preflight]), text=True, check=True, timeout=5)
