"""Owner-side consent fingerprint for ONE Auto parent description, never an upload."""
import hashlib
import json


MODE = 'dot_description'


def approval(body, binding, ident, client=None, user=None, resume=None):
    fields = ['dot-auto', MODE, binding, ident, client, user, resume]
    h = hashlib.sha256(json.dumps(fields,ensure_ascii=True).encode('ascii')+b'\n')
    h.update(body)
    return h.hexdigest()


if __name__ == '__main__':
    import argparse
    import sys
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binding',required=True)
    parser.add_argument('--request-id',required=True)
    for name in ('client','user','resume'):
        parser.add_argument('--'+name)
    args = parser.parse_args()
    payload = sys.stdin.buffer.read(32*1024**2+1)
    if not payload or len(payload)>32*1024**2:
        parser.error('expected one bounded request body on stdin')
    print(approval(payload,args.binding,args.request_id,args.client,args.user,args.resume))
