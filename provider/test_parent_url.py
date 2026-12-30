import unittest, binding
class Route(unittest.TestCase):
 def test_parent(self):
  base='https://chatgpt.com/dots/'
  path='a'*64+'~'+'b'*32
  self.assertTrue(binding.DOT.fullmatch(base+path))
  for v in (path+'#x',path+'?a',path+'~',path[:-1],path+'/other','~',path+'%20'):
   self.assertFalse(binding.DOT.fullmatch(base+v))
  self.assertFalse(binding.DOT.fullmatch('https://chatgpt.com.evil/dots/'+path))
