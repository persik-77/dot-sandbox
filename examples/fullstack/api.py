from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from urllib.parse import parse_qs, urlsplit


def double(query):
    n = parse_qs(query).get("n",[""])[0]
    if not n.isdecimal() or len(n)>6:
        raise ValueError("Invalid input")
    return {"answer":int(n)*2}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self,*args):
        super().__init__(*args,directory="dist")

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path != "/double":
            return super().do_GET()
        try:
            body = json.dumps(double(url.query)).encode()
        except ValueError:
            return self.send_error(400)
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__=="__main__":
    ThreadingHTTPServer(("127.0.0.1",8080),Handler).serve_forever()
