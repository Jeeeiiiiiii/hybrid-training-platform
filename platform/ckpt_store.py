"""A minimal object store for checkpoints: PUT a key, GET it back. Standard library only.

It stands in for the shared or object storage (S3, GCS, NFS) that production training
jobs checkpoint to. What matters for the platform is the property, not the product:
a checkpoint written from one node can be read from any other node, so a job that
loses its node can resume elsewhere.

Not for real use: no auth, no replication, data lives in the pod's volume.

  PUT /<key>   store the body (written to a temp file, then renamed: never half-written)
  GET /<key>   200 with the body, or 404
  GET /healthz 200
"""
import os
import pathlib
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DATA = pathlib.Path(os.environ.get("DATA_DIR", "/data")).resolve()
MAX_BODY = 16 * 1024 * 1024


def key_path(raw):
    """Map a URL path to a file under DATA, refusing anything that escapes it."""
    key = raw.split("?", 1)[0].lstrip("/")
    if not key or key.endswith("/"):
        return None
    path = (DATA / key).resolve()
    return path if DATA in path.parents else None


class Handler(BaseHTTPRequestHandler):
    def _reply(self, code, body=b"", content_type="application/octet-stream"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path == "/healthz":
            return self._reply(200, b"ok", "text/plain")
        path = key_path(self.path)
        if path is None:
            return self._reply(400)
        if not path.is_file():
            return self._reply(404)
        return self._reply(200, path.read_bytes())

    def do_PUT(self):  # noqa: N802
        path = key_path(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        if path is None or length > MAX_BODY:
            return self._reply(400)
        body = self.rfile.read(length)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".tmp-{os.getpid()}-{id(self)}")
        tmp.write_bytes(body)
        os.replace(tmp, path)
        return self._reply(204)

    def log_message(self, *_):  # keep the pod log quiet: jobs write a heartbeat every step
        pass


def serve(port=8080):
    DATA.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"checkpoint store on :{port}, data in {DATA}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    serve(int(sys.argv[1]) if len(sys.argv) > 1 else 8080)
