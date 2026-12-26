"""In-cluster release state, Prometheus probe, and idempotent Alertmanager rollback."""
from collections import Counter
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import argparse
import hmac
import json
import os
import re
import ssl
import threading
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPSHandler, ProxyHandler

from .service import Handler, get, serve

NS = "titan-release"
STABLE = "titan-stable"
STABLE_URL = "http://titan-stable:8080/api/v1/products/42"
ALERT = "TitanReleaseBusinessFailure"
GEN = "titan.release/generation"
PREV = "titan.release/previous"
ROLLED = "titan.release/rollback-generation"
SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
TRACKS = {"blue", "green"}
GENERATION = re.compile(r"[a-f0-9]{32}")
OUTCOMES = ("rolled_back", "duplicate", "stale", "resolved", "ignored", "conflict",
            "unauthorized", "malformed", "error")


class KubeError(RuntimeError):
    def __init__(self, code):
        super().__init__(f"Kubernetes request failed: {code}")
        self.code = code


class Kube:
    """Only GET/PATCH of one named Service. TLS and projected token are mandatory."""
    def __init__(self):
        host = os.environ["KUBERNETES_SERVICE_HOST"]
        port = os.environ.get("KUBERNETES_SERVICE_PORT_HTTPS", "443")
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        self.url = f"https://{host}:{port}/api/v1/namespaces/{NS}/services/{STABLE}"
        context = ssl.create_default_context(cafile=str(SA / "ca.crt"))
        self.opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context))

    def call(self, method, patch=None):
        headers = {"Authorization": "Bearer " + (SA / "token").read_text().strip(),
                   "Accept": "application/json"}
        body = None
        if patch is not None:
            headers["Content-Type"] = "application/json-patch+json"
            body = json.dumps(patch).encode()
        try:
            request = Request(self.url, data=body, headers=headers, method=method)
            with self.opener.open(request, timeout=5) as response:
                raw = response.read(1_048_577)
                if len(raw) > 1_048_576:
                    raise KubeError(502)
                return json.loads(raw)
        except HTTPError as error:
            with error:
                raise KubeError(error.code) from None
        except (URLError, OSError, ValueError):
            raise KubeError(503) from None

    def read(self):
        return self.call("GET")

    def patch(self, changes):
        return self.call("PATCH", changes)


def annotations(service):
    return service.get("metadata", {}).get("annotations") or {}


def pointer(key):
    return key.replace("~", "~0").replace("/", "~1")


def release_state(service):
    current = service.get("spec", {}).get("selector", {}).get("track")
    ann = annotations(service)
    generation = ann.get(GEN, "")
    previous = ann.get(PREV)
    rolled = ann.get(ROLLED)
    return generation, current, previous, rolled


def valid_generation(value):
    return isinstance(value, str) and GENERATION.fullmatch(value) is not None


def probe_metrics(kube, probe=get):
    """Scrape-driven business probe, guarded against observing a superseded route."""
    service = kube.read()
    generation, current, previous, rolled = release_state(service)
    lines = ["# TYPE titan_release_probe_success gauge"]
    if (not valid_generation(generation) or current not in TRACKS
            or previous not in TRACKS or current == previous or rolled == generation):
        return "\n".join(lines) + "\n"
    response = probe(STABLE_URL)
    payload = response.data()
    after = release_state(kube.read())
    if after != (generation, current, previous, rolled):
        return "\n".join(lines) + "\n"
    # A response from the old revision is not evidence about the new release.
    if isinstance(payload, dict) and payload.get("revision") not in (None, current):
        return "\n".join(lines) + "\n"
    success = int(response.code == 200 and isinstance(payload, dict)
                  and payload.get("revision") == current and payload.get("id") == 42)
    lines.append(f'titan_release_probe_success{{generation="{generation}",revision="{current}",namespace="{NS}"}} {success}')
    return "\n".join(lines) + "\n"


def rollback(kube, generation, revision):
    """CAS patch; Service annotation is durable idempotency state across receiver restarts."""
    if not valid_generation(generation) or revision not in TRACKS:
        return "ignored"
    for _ in range(3):
        service = kube.read()
        current_generation, active, previous, rolled = release_state(service)
        if current_generation != generation:
            return "stale"
        if rolled == generation:
            return "duplicate"
        if active != revision or previous not in TRACKS or previous == revision:
            return "stale"
        patch = [
            {"op": "test", "path": "/metadata/resourceVersion",
             "value": service["metadata"]["resourceVersion"]},
            {"op": "test", "path": "/metadata/annotations/" + pointer(GEN), "value": generation},
            {"op": "test", "path": "/metadata/annotations/" + pointer(PREV), "value": previous},
            {"op": "test", "path": "/spec/selector/track", "value": revision},
            {"op": "replace", "path": "/spec/selector/track", "value": previous},
            {"op": "add", "path": "/metadata/annotations/" + pointer(ROLLED), "value": generation},
        ]
        try:
            kube.patch(patch)
            return "rolled_back"
        except KubeError as error:
            if error.code not in (409, 422):
                raise
            # Read current resource and reclassify before another CAS.
    return "conflict"


class Receiver:
    def __init__(self, kube, token):
        if len(token) < 32:
            raise ValueError("webhook token must have at least 32 characters")
        self.kube = kube
        self.token = token
        self.counts = Counter()
        self.lock = threading.Lock()

    def authorized(self, header):
        if not isinstance(header, str):
            return False
        return hmac.compare_digest(header.encode(), ("Bearer " + self.token).encode())

    def count(self, outcome, generation=None):
        with self.lock:
            self.counts[outcome] += 1
        entry = {"event": "webhook", "outcome": outcome}
        if valid_generation(generation):
            entry["generation"] = generation
        print(json.dumps(entry), flush=True)

    def handle(self, alert):
        if not isinstance(alert, dict):
            self.count("ignored")
            return "ignored"
        labels = alert.get("labels")
        status = alert.get("status")
        if not isinstance(labels, dict):
            self.count("ignored")
            return "ignored"
        generation, revision = labels.get("generation"), labels.get("revision")
        if (labels.get("alertname") != ALERT or labels.get("namespace") != NS
                or not valid_generation(generation) or not isinstance(revision, str)
                or revision not in TRACKS):
            self.count("ignored")
            return "ignored"
        if status == "resolved":
            outcome = "resolved"
        elif status == "firing":
            outcome = rollback(self.kube, generation, revision)
        else:
            outcome = "ignored"
        self.count(outcome, generation)
        return outcome

    def metrics(self):
        with self.lock:
            lines = ["# TYPE titan_rollback_webhook_events_total counter"]
            for outcome in OUTCOMES:
                lines.append(f'titan_rollback_webhook_events_total{{outcome="{outcome}"}} {self.counts[outcome]}')
            return "\n".join(lines) + "\n"


def receiver_handler(receiver):
    class Webhook(Handler):
        def do_GET(self):
            if self.path in ("/healthz", "/readyz"):
                self.json(200, {"status": "alive"})
            elif self.path == "/metrics":
                self.respond(200, receiver.metrics().encode(), "text/plain; version=0.0.4")
            else:
                self.json(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/alerts":
                self.json(404, {"error": "not found"})
                return
            if not receiver.authorized(self.headers.get("Authorization")):
                receiver.count("unauthorized")
                self.json(401, {"error": "unauthorized"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 65536:
                    raise ValueError("oversized or empty request")
                self.connection.settimeout(5)
                body = json.loads(self.rfile.read(size))
                alerts = body.get("alerts")
                if not isinstance(alerts, list) or not 0 < len(alerts) <= 100:
                    raise ValueError("invalid alerts")
            except (AttributeError, ValueError, OSError):
                receiver.count("malformed")
                self.json(400, {"error": "invalid payload"})
                return
            try:
                outcomes = [receiver.handle(alert) for alert in alerts]
                self.json(503 if "conflict" in outcomes else 200, {"outcomes": outcomes})
            except (KubeError, KeyError, TypeError):
                receiver.count("error")
                self.json(503, {"error": "Kubernetes operation failed"})

    return Webhook


def exporter_handler(kube):
    class Exporter(Handler):
        def do_GET(self):
            if self.path in ("/healthz", "/readyz"):
                self.json(200, {"status": "alive"})
            elif self.path == "/metrics":
                try:
                    self.respond(200, probe_metrics(kube).encode(), "text/plain; version=0.0.4")
                except (KubeError, KeyError, TypeError):
                    self.json(503, {"error": "probe state unavailable"})
            else:
                self.json(404, {"error": "not found"})

    return Exporter


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=("exporter", "receiver"))
    parser.add_argument("--token-file", type=Path, default=Path("/var/run/titan-auth/token"))
    parser.add_argument("--port", type=int, default=9091)
    args = parser.parse_args()
    kube = Kube()
    handler = (exporter_handler(kube) if args.role == "exporter"
               else receiver_handler(Receiver(kube, args.token_file.read_text().strip())))
    with serve(handler, host="0.0.0.0", port=args.port):
        threading.Event().wait()


if __name__ == "__main__":
    main()
