"""A successful tunnel health probe does not establish client access."""
import json
import secrets
from core import atomic_json


class ReadProof:
    def __init__(self,path,answer):
        self.path, self.answer = path, answer
        self.pending = set()

    def ask(self,request):
        params = request.get("params",{})
        if (request.get("method")=="tools/call" and params.get("name")=="read_file"
                and params.get("arguments",{}).get("path")==self.path and request.get("id") is not None):
            self.pending.add(request["id"])

    def accept(self,response):
        key = response.get("id")
        if key not in self.pending:
            return False
        self.pending.remove(key)
        result = response.get("result",{})
        return not result.get("isError") and self.answer in json.dumps(result)


def create(work,image,state):
    import dot
    path = "output/access-"+secrets.token_hex(10)+".txt"
    answer = secrets.token_hex(24)
    result = dot.docker(work,"set -C; test ! -L output && cat > "+path,
                        writable=True,image=image,input_bytes=(answer+"\n").encode())
    if result.returncode:
        raise ValueError("Cannot create the access challenge in disposable output/")
    atomic_json(state/"probe.json",dict(path=path,answer=answer))
    return path
