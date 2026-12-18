import hashlib, unittest
from unittest.mock import patch
from transport import Desktop, TransportError

class TransportTests(unittest.TestCase):
    @patch('transport.sleep', lambda _: None)
    def test_delayed_address(self):
        url='https://chatgpt.com/dots/test'
        d=Desktop(hashlib.sha256(url.encode()).hexdigest())
        events=[]
        def x(*a):
            events.append(a)
            if 'getwindowgeometry' in a:return '1600x1000'
            if 'getwindowname' in a:return 'Dot - Google Chrome'
            return '20'
        d.x=x
        d.put=lambda v:None
        d.get=iter(['old text',url]).__next__
        self.assertEqual(d.locate(),d.url_hash)
        self.assertNotIn(('key','Return'),events)
        d.get=lambda:'https://chatgpt.com/dots/other'
        with self.assertRaises(TransportError):d.send('never send')
        self.assertNotIn(('key','Return'),events)
