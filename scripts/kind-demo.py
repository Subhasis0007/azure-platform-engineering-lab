"""Actual Kubernetes Service selector release drill on the named lab cluster."""
import json
from pathlib import Path
import subprocess
import time

CONTEXT = "kind-titan-release"
NAMESPACE = "titan-release"
URL = "http://titan-stable:8080/api/v1/products/42"
START = time.monotonic()
EVENTS = []


def k(*args):
    return subprocess.run(["kubectl", "--context", CONTEXT, "-n", NAMESPACE, *args],
                          capture_output=True, check=True, text=True, timeout=35).stdout


def require(condition, details):
    if not condition:
        raise RuntimeError(details)


def record(event, **details):
    entry = {"event": event, "ms": round((time.monotonic() - START) * 1000, 2), **details}
    EVENTS.append(entry)
    print(json.dumps(entry), flush=True)


def service():
    return json.loads(k("get", "service/titan-stable", "-o", "json"))


def active():
    return service()["spec"]["selector"]["track"]


def switch(expected, target):
    svc = service()
    require(svc["spec"]["selector"]["track"] == expected, "stable route changed unexpectedly")
    patch = [
        {"op": "test", "path": "/metadata/resourceVersion", "value": svc["metadata"]["resourceVersion"]},
        {"op": "test", "path": "/spec/selector/track", "value": expected},
        {"op": "replace", "path": "/spec/selector/track", "value": target},
    ]
    k("patch", "service/titan-stable", "--type=json", "-p", json.dumps(patch))


def sample(url=URL):
    code = ("from titan.service import get; import json, sys;"
            "r=get(sys.argv[1]);print(json.dumps({'code':r.code,'data':r.data()}))")
    return json.loads(k("exec", "deployment/titan-probe", "--", "python", "-c", code, url))


def match(response, revision, code):
    return response["code"] == code and response["data"].get("revision") == revision


def settle(revision, code, timeout=30):
    deadline = time.monotonic() + timeout
    consecutive = 0
    while time.monotonic() < deadline:
        result = sample()
        consecutive = consecutive + 1 if match(result, revision, code) else 0
        if consecutive >= 2:
            return result
        time.sleep(0.5)
    raise RuntimeError(f"stable route never converged to {revision}/{code}")


def deployment_ready(track):
    status = json.loads(k("get", f"deployment/titan-{track}", "-o", "json"))
    return (status["status"].get("observedGeneration") == status["metadata"]["generation"]
            and status["status"].get("availableReplicas", 0) == status["spec"]["replicas"])


def main():
    require(active() == "blue", "expected initial stable blue; do not overwrite a foreign release")
    settle("blue", 200)
    record("baseline", revision="blue")
    # Verify the red workload itself returns 503, not just that a pod failed to start.
    code = ("from titan.service import get; import json;"
            "r=get('http://127.0.0.1:8080/readyz');print(json.dumps({'code':r.code,'data':r.data()}))")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        red = json.loads(k("exec", "deployment/titan-red", "--", "python", "-c", code))
        if match(red, "red", 503):
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("red never returned the expected readiness failure")
    require(not deployment_ready("red"), "red should fail preview gate")
    require(active() == "blue", "unready preview altered stable selector")
    settle("blue", 200)
    record("preview_rejected", revision="red", code=503)
    require(deployment_ready("green"), "green failed Kubernetes readiness gate")
    preview = sample("http://titan-green-preview:8080/healthz")
    require(match(preview, "green", 200), "green liveness gate failed")

    switched = False
    rolled_back = False
    first_failure = None
    try:
        switch("blue", "green")
        switched = True
        record("promoted", revision="green")
        # EndpointSlice changes are asynchronous; wait for green to receive real traffic.
        settle("green", 503)
        for count in range(1, 4):
            result = sample()
            require(match(result, "green", 503), "expected sustained green business fault")
            first_failure = first_failure or time.monotonic()
            record("probe_failed", revision="green", count=count, code=503)
            if count < 3:
                time.sleep(0.5)
        record("alert_firing", revision="green", source="local synthetic controller")
        switch("green", "blue")
        rolled_back = True
        record("rollback", restored="blue")
        settle("blue", 200)
        record("alert_resolved", revision="blue",
               recovery_ms=round((time.monotonic()-first_failure)*1000, 2))
        require(active() == "blue", "final route not blue")
        require(sum(e["event"] == "rollback" for e in EVENTS) == 1, "expected exactly one rollback")
    finally:
        # Best-effort safety restoration; this does not count as a successful rollback.
        if switched and not rolled_back and active() == "green":
            switch("green", "blue")
            record("cleanup_restored", restored="blue")
    evidence = Path("artifacts/kind-release-evidence.json")
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps({"scope":"actual local kind cluster", "result":"PASS",
                                    "events":EVENTS}, indent=2)+"\n")
    print(f"PASS: real Kubernetes Service rollback; evidence: {evidence}")


if __name__ == "__main__":
    main()
