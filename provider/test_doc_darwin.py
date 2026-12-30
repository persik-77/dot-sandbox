import io
import sys
import unittest
from unittest.mock import patch

import document_worker as worker


@unittest.skipIf(sys.platform=='win32','POSIX worker')
class SmallDarwin(unittest.TestCase):
    def test_bounded_text_only(self):
        import resource
        def limits(k, v):
            if k==resource.RLIMIT_AS:raise ValueError('current limit exceeds maximum limit')
        with patch.object(sys,'platform','darwin'),patch.object(resource,'setrlimit',side_effect=limits):
            for ext in ('csv','tsv','txt','md'):
                self.assertEqual(worker._limits(ext),65536)
                self.assertTrue(worker.parse(ext,b'a,b\n1,2\n','auto')['parts'])
            for ext in ('pdf','xlsx','docx','pptx','json','mp4'):
                with self.assertRaises(ValueError):worker._limits(ext)
            with patch.object(sys,'platform','linux'):
                with self.assertRaises(ValueError):worker._limits('csv')
        with self.assertRaises(worker.Invalid):worker._input(io.BytesIO(b'a'*65537),65536)
        self.assertEqual(worker._input(io.BytesIO(b'a'*65536),65536),b'a'*65536)
