"""Exercise the shared upload / atomic click predicate without a browser."""
import json
import subprocess
import unittest

from vision070_ui import _STATE


# A successful FileList can disappear after upload. Each card must independently
# identify exactly one member of the sequence, even with multiple visible labels.
_DOM = '''
const check = eval('(' + JSON.parse(require('fs').readFileSync(0,'utf8')) + ')');
const node = fields => ({getClientRects:()=>[{}], offsetWidth:1, offsetHeight:1,
    getAttribute:()=>null, matches:()=>false, querySelectorAll:()=>[], ...fields});
const names = ['vision-a.png','vision-b.png'];
const edit = node({isConnected:true, closest:()=>root});
global.document = {querySelectorAll:()=>[edit]};
global.location = {href:'fixture'};
global.getComputedStyle = ()=>({visibility:'visible',opacity:1});
const picker = node({files:[], accept:''});
let cards = [];
const root = node({querySelectorAll:q=>q==='cards'?cards:q==='input[type=file]'?[picker]:[]});
const state = {edit,root,card:'cards',url:location.href,names};
const ready = (innerText,title)=>node({dataset:{status:'ready'}, innerText,title});
const results = {};
for(const [kind,labels] of Object.entries({ordered:names,reverse:[...names].reverse(),
    duplicate:[names[0],names[0]], partial:[names[0]], ambiguous:[...names].reverse()})) {
    cards = labels.map((n,i)=>ready(n,kind==='ambiguous'?names[i]:n));
    results[kind] = check(state);
}
cards = names.map(n=>ready(n,n));
picker.files = [...names].reverse().map(name=>({name}));
results.reversedFiles = check(state);
cards = []; picker.files = [];
for (const accept of ['image/*','video/*','.mp4','video/mp4']) {
    picker.accept = accept;
    results[accept] = check({...state,names:null,picker,types:[['video/mp4','.mp4']]});
}
console.log(JSON.stringify(results));
'''


class ComposerOrder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run = subprocess.run(['node', '--single-threaded', '-e', _DOM], text=True,
                             input=json.dumps(_STATE), capture_output=True, check=True, timeout=5)
        cls.results = json.loads(run.stdout)

    def test_exact_card_identity(self):
        self.assertEqual(self.results['ordered'], 'confirmed')
        for case in ('reverse', 'duplicate', 'partial', 'reversedFiles', 'ambiguous'):
            with self.subTest(case=case):
                self.assertNotEqual(self.results[case], 'confirmed')

    def test_image_picker_is_not_a_video_picker(self):
        self.assertEqual(self.results['image/*'], 'wrong')
        for case in ('video/*', '.mp4', 'video/mp4'):
            self.assertEqual(self.results[case], 'clean')
