import pytest
from return_channel import snapshot,check,unwrap

def test_scope():
    files={'safe.txt':'abc'};run=snapshot(files);files.clear()
    assert run('dot_list',{})==['safe.txt']
    assert run('dot_read',dict(file='safe.txt'))=='abc'
    assert run('dot_sha256',dict(file='safe.txt')).startswith('ba7816bf')
    with pytest.raises(ValueError):run('dot_read',dict(file='other.txt'))

@pytest.mark.parametrize('name,args',[('terminal',{}),('dot_list',{'path':'/'}),('dot_read',{'file':'../a.txt'}),('dot_sha256',{'file':'/etc/passwd'}),('dot_read',{'file':'a.txt','extra':0})])
def test_reject(name,args):
    with pytest.raises(ValueError):check(name,args)

def test_wrapper():
    with pytest.raises(ValueError):unwrap(dict(name='tool_call',arguments='{"calls":[{"name":"terminal","arguments":{}}]}'))
def test_inspect():
    r=snapshot({'doc.txt':'one\ntwo','obj.json':'{"b":1,"a":2}'})
    assert r('dot_json_keys',{'file':'obj.json'})==['a','b']
    assert r('dot_stats',{'file':'doc.txt'})=={'lines':2,'bytes':7}
    assert r('dot_find',{'text':'two'})==[['doc.txt',2]]
    assert not r('dot_find',{'text':'.*'})
    with pytest.raises(ValueError):r('dot_find',{'text':''})
    with pytest.raises(ValueError):r('dot_stats',{'file':'private.txt'})
