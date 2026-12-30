import hashlib, unittest, os
from unittest.mock import patch
from transport import Desktop, TransportError

class LayoutTests(unittest.TestCase):
    def mock_window(self,geo):
        url='https://chatgpt.com/dots/test'
        d=Desktop(hashlib.sha256(url.encode()).hexdigest())
        self.calls=[]
        def x(*a):
            self.calls.append(a)
            if 'getwindowgeometry' in a:return geo
            if 'getwindowname' in a:return 'Dot - Google Chrome'
            return '20'
        d.x=x;d.put=lambda v:None;d.get=lambda:url
        return d

    @patch('transport.sleep',lambda _:None)
    def test_sizes_and_clicks(self):
        for size,xy,body in [('1100x850',('510','810'),('415','611')),('1600x1000',('715','963'),('475','820'))]:
            d=self.mock_window('Window 20\n Position: 0,0 (screen: 0)\n Geometry: '+size)
            with patch.dict(os.environ,DOT_SMALL_POINTS='510,810,415,611'):
                self.assertEqual(d.locate(),d.url_hash)
                d.click_area(0);d.click_area(1)
            for point in (xy,body):self.assertIn(('mousemove','--window','20',*point,'click','1'),self.calls)

    def test_fail_closed(self):
        for geo,points in [('1100x850',''),('1100x850','510,810,9999,123'),('11100x850','510,810,415,611'),('1600x10001','')]:
            d=self.mock_window(geo)
            with patch.dict(os.environ,DOT_SMALL_POINTS=points),self.assertRaises(TransportError):d.locate()
            self.assertFalse(any('click' in a or 'key' in a for a in self.calls))
