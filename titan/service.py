"""Small HTTP workload and safe, bounded probe client (standard library only)."""
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import argparse
from collections import Counter
import json
import threading
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, ProxyHandler

MAX_BODY = 16384
PATHS = ("/healthz", "/readyz", "/api/v1/products/42")
OPENER = build_opener(ProxyHandler({}))


@dataclass(frozen=True)
class Response:
    code: int
    body: bytes

    def data(self):
        try:
            return json.loads(self.body)
        except (ValueError, UnicodeError):
            return {}


def get(url, timeout=1.0):
    """Probe HTTP endpoints without ambient proxies or unbounded reads."""
    try:
        with OPENER.open(Request(url, method="GET"), timeout=timeout) as response:
            body = response.read(MAX_BODY + 1)
            return Response(response.status, body) if len(body) <= MAX_BODY else Response(502, b"{}")
    except HTTPError as error:
        with error:
            return Response(error.code, error.read(MAX_BODY))
    except (URLError, TimeoutError, OSError):
        return Response(503, b'{"error":"upstream unavailable"}')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def respond(self, code, body, content_type="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def json(self, code, body):
        self.respond(code, json.dumps(body).encode())


def workload(revision, mode="healthy"):
    """Return a handler class for a revision; faults are explicit lab modes."""
    if mode not in ("healthy", "unready", "latent-fault"):
        raise ValueError("unknown mode")

    counts, lock = Counter(), threading.Lock()

    class Workload(Handler):
        def respond(self, code, body, content_type="application/json"):
            if self.path != "/metrics":
                route = self.path if self.path in PATHS else "/other"
                with lock:
                    counts[(route, code)] += 1
            super().respond(code, body, content_type)

        def do_GET(self):
            if self.path == "/metrics":
                with lock:
                    lines = ["# TYPE titan_workload_http_requests_total counter"]
                    for (route, code), count in sorted(counts.items()):
                        lines.append(f'titan_workload_http_requests_total{{route="{route}",code="{code}"}} {count}')
                self.respond(200, ("\n".join(lines) + "\n").encode(), "text/plain; version=0.0.4")
                return
            payload = {"revision": revision}
            if self.path == "/healthz":
                self.json(200, {**payload, "status": "alive"})
            elif self.path == "/readyz":
                self.json(503 if mode == "unready" else 200, payload)
            elif self.path == "/api/v1/products/42":
                if mode == "latent-fault":
                    self.json(503, {**payload, "error": "injected dependency outage"})
                else:
                    self.json(200, {**payload, "id": 42, "name": "TITAN product"})
            else:
                self.json(404, {"error": "not found"})

    return Workload


@contextmanager
def serve(handler, host="127.0.0.1", port=0):
    """Start a real HTTP endpoint and guarantee its shutdown."""
    server = ThreadingHTTPServer((host, port), handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--revision", default="blue")
    parser.add_argument("--mode", choices=("healthy", "unready", "latent-fault"), default="healthy")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    with serve(workload(args.revision, args.mode), host="0.0.0.0", port=args.port):
        threading.Event().wait()


if __name__ == "__main__":
    main()
