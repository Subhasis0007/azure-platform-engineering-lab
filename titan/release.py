"""Blue-green release control loop, real HTTP proxy, and Prometheus metrics."""
from dataclasses import dataclass
from threading import RLock
from time import monotonic
from collections import Counter
from .service import Handler, PATHS, get
import re


@dataclass(frozen=True)
class Revision:
    name: str
    url: str

    def __post_init__(self):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", self.name):
            raise ValueError("invalid revision identifier")


class ReleaseController:
    """Single-process lab controller. Promotion and rollback are serialized.

    Generation checks ensure a probe issued for an old revision cannot change
    the route after a concurrent promotion. A previous revision is retained for
    the rollback window. No automatic rollback is claimed without recovery.
    """
    def __init__(self, stable, threshold=3):
        if threshold < 1:
            raise ValueError("threshold must be positive")
        self.lock = RLock()
        self.active = stable
        self.previous = None
        self.generation = 0
        self.threshold = threshold
        self.consecutive_failures = 0
        self.healthy_streak = 0
        self.alert_active = False
        self.first_failure_at = None
        self.started = monotonic()
        self.events = []
        self.counters = Counter()
        self.http_codes = Counter()
        self.record("baseline", revision=stable.name)

    def record(self, event, **details):
        self.events.append({"ms": round((monotonic() - self.started) * 1000, 2),
                            "event": event, **details})

    def snapshot(self):
        with self.lock:
            return self.active, self.generation

    def promote(self, candidate):
        """Check preview readiness + process health, then atomically move traffic."""
        active, generation = self.snapshot()
        if candidate.name == active.name:
            raise ValueError("candidate must have a new revision identifier")
        for path in ("/readyz", "/healthz"):
            response = get(candidate.url + path)
            data = response.data()
            if response.code != 200 or not isinstance(data, dict) or data.get("revision") != candidate.name:
                with self.lock:
                    self.counters["preview_rejections"] += 1
                    self.record("preview_rejected", revision=candidate.name, path=path, code=response.code)
                return False
        with self.lock:
            if generation != self.generation or self.alert_active or self.previous is not None:
                raise RuntimeError("release changed or prior release awaiting resolution")
            self.previous, self.active = self.active, candidate
            self.generation += 1
            self.consecutive_failures = 0
            self.healthy_streak = 0
            self.first_failure_at = None
            self.counters["promotions"] += 1
            self.record("promoted", revision=candidate.name, previous=active.name)
            return True

    def observe(self, stable_url):
        """Inspect real stable traffic. After N consecutive failures, restore exactly once."""
        active, generation = self.snapshot()
        response = get(stable_url + "/api/v1/products/42")
        data = response.data()
        good = (response.code == 200 and isinstance(data, dict)
                and data.get("revision") == active.name and data.get("id") == 42)
        with self.lock:
            if generation != self.generation:
                return "stale"
            self.counters["probes"] += 1
            if good:
                self.consecutive_failures = 0
                self.healthy_streak += 1
                if self.alert_active:
                    recovery_ms = round((monotonic() - self.first_failure_at) * 1000, 2)
                    self.alert_active = False
                    self.record("alert_resolved", revision=active.name, recovery_ms=recovery_ms)
                self.first_failure_at = None
                return "healthy"
            self.counters["probe_failures"] += 1
            self.healthy_streak = 0
            self.consecutive_failures += 1
            if self.first_failure_at is None:
                self.first_failure_at = monotonic()
            self.record("probe_failed", revision=active.name, code=response.code,
                        consecutive=self.consecutive_failures)
            if self.consecutive_failures >= self.threshold and not self.alert_active:
                self.alert_active = True
                self.counters["alerts"] += 1
                self.record("alert_firing", revision=active.name)
                if self.previous is not None:
                    self.active, self.previous = self.previous, None
                    self.generation += 1
                    self.consecutive_failures = 0
                    self.counters["rollbacks"] += 1
                    self.record("rollback", rejected=active.name, restored=self.active.name)
                    return "rolled_back"
            return "unhealthy"

    def finalize(self):
        """End a successfully monitored rollback window; retain no stale candidate."""
        with self.lock:
            if self.alert_active or self.consecutive_failures:
                raise RuntimeError("cannot finalize an unhealthy release")
            if self.previous is not None:
                if self.healthy_streak < 3:
                    raise RuntimeError("release requires three consecutive healthy probes")
                self.previous = None
                self.record("finalized", revision=self.active.name)

    def metrics(self):
        with self.lock:
            names = ["preview_rejections", "promotions", "probes", "probe_failures", "alerts", "rollbacks"]
            lines = []
            for name in names:
                key = "titan_release_" + name + "_total"
                lines.extend([f"# TYPE {key} counter", f"{key} {self.counters[name]}"])
            lines += ["# TYPE titan_release_alert_active gauge",
                      f"titan_release_alert_active {int(self.alert_active)}",
                      "# TYPE titan_active_revision_info gauge",
                      f'titan_active_revision_info{{revision="{self.active.name}"}} 1',
                      "# TYPE titan_gateway_requests_total counter"]
            for code, count in sorted(self.http_codes.items()):
                lines.append(f'titan_gateway_requests_total{{code="{code}"}} {count}')
            return "\n".join(lines) + "\n"


def gateway(controller):
    """Only lab paths are proxied. No arbitrary destination or caller-selected upstream."""
    class Gateway(Handler):
        def do_GET(self):
            if self.path == "/metrics":
                self.respond(200, controller.metrics().encode(), "text/plain; version=0.0.4")
            elif self.path in PATHS:
                active, _generation = controller.snapshot()
                response = get(active.url + self.path)
                with controller.lock:
                    controller.http_codes[response.code] += 1
                self.respond(response.code, response.body)
            else:
                self.json(404, {"error": "not found"})

    return Gateway
