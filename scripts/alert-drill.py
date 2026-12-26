"""Evidence of real Prometheus -> Alertmanager -> authenticated Kubernetes rollback."""
import base64
import json
from pathlib import Path
import subprocess
import time
from urllib.parse import quote
import uuid

CONTEXT = "kind-titan-release"
NS = "titan-release"
ALERT = "TitanReleaseBusinessFailure"
GEN = "titan.release/generation"
PREV = "titan.release/previous"
ROLLED = "titan.release/rollback-generation"
STABLE = "http://titan-stable:8080/api/v1/products/42"
PROM = "http://titan-release-prometheus:9090"
AM = "http://titan-alertmanager:9093"
RECEIVER = "http://titan-rollback-receiver:9091"
START = time.monotonic()
EVENTS = []


def k(*args, stdin=None, check=True):
    result = subprocess.run(["kubectl", "--context", CONTEXT, "-n", NS, *args],
                            input=stdin, capture_output=True, text=True, timeout=35)
    if check and result.returncode:
        raise RuntimeError(f"kubectl {args[0]} exited {result.returncode}")
    return result.stdout


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def record(event, **details):
    entry = {"event": event, "ms": round((time.monotonic() - START) * 1000, 2), **details}
    EVENTS.append(entry)
    print(json.dumps(entry), flush=True)


def wait_for(message, predicate, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.5)
    raise RuntimeError("timeout: " + message)


def service():
    return json.loads(k("get", "service/titan-stable", "-o", "json"))


def state():
    current = service()
    return current["spec"]["selector"]["track"], current["metadata"].get("annotations", {})


def switch(expected, target, generation=None, cleanup=False):
    current = service()
    require(current["spec"]["selector"]["track"] == expected, "unexpected stable selector")
    ann = current["metadata"].get("annotations", {}).copy()
    if generation is not None:
        if cleanup:
            require(ann.get(GEN) == generation, "foreign release: no cleanup")
        else:
            ann.update({GEN: generation, PREV: expected})
    patch = [
        {"op": "test", "path": "/metadata/resourceVersion",
         "value": current["metadata"]["resourceVersion"]},
        {"op": "test", "path": "/spec/selector/track", "value": expected},
        {"op": "add", "path": "/metadata/annotations", "value": ann},
        {"op": "replace", "path": "/spec/selector/track", "value": target},
    ]
    k("patch", "service/titan-stable", "--type=json", "-p", json.dumps(patch))


def fetch(url):
    command = ("from titan.service import get; import json,sys;"
               "r=get(sys.argv[1],timeout=3);print(json.dumps({'code':r.code,'text':r.body.decode(errors='replace')}))")
    return json.loads(k("exec", "deployment/titan-probe", "--", "python", "-c", command, url))


def response_json(url):
    result = fetch(url)
    if result["code"] != 200:
        return None
    return json.loads(result["text"])


def stable_is(revision):
    r = response_json(STABLE)
    return isinstance(r, dict) and r.get("revision") == revision and r.get("id") == 42


def prometheus_firing(generation):
    result = response_json(PROM + "/api/v1/alerts")
    if result is None:
        return None
    return any(a.get("state") == "firing"
        and a.get("labels", {}).get("alertname") == ALERT
        and a.get("labels", {}).get("generation") == generation
        for a in result["data"]["alerts"])


def alertmanager_present(generation):
    result = response_json(AM + "/api/v2/alerts")
    return isinstance(result, list) and any(a.get("labels", {}).get("generation") == generation
        and a.get("labels", {}).get("alertname") == ALERT for a in result)


def counters():
    r = fetch(RECEIVER + "/metrics")
    require(r["code"] == 200, "receiver metrics unavailable")
    values = {}
    for line in r["text"].splitlines():
        prefix = 'titan_rollback_webhook_events_total{outcome="'
        if line.startswith(prefix):
            label, value = line[len(prefix):].split('"} ')
            values[label] = int(float(value))
    return values


def webhook(generation, token, expected_status, expected_outcome=None):
    # Pass secret via stdin, never in arguments or logs. The lab runner can read
    # this one Secret; receiver and Alertmanager mount it and no other pod does.
    command = """import json,sys
from urllib.request import Request, urlopen
from urllib.error import HTTPError
data=json.load(sys.stdin)
req=Request(data['url'],data=json.dumps(data['payload']).encode(),
    headers={'Authorization':'Bearer '+data['token']}, method='POST')
try:
    with urlopen(req, timeout=5) as r:
        print(json.dumps({'code':r.status, 'body':json.load(r)}))
except HTTPError as e:
    with e:
        print(json.dumps({'code':e.code,'body':json.load(e)}))
"""
    alert = {"status": "firing", "labels": {"alertname": ALERT, "namespace": NS,
                                           "generation": generation, "revision": "green"}}
    request = {"url": RECEIVER + "/alerts", "payload": {"alerts": [alert]}, "token": token}
    result = json.loads(k("exec", "-i", "deployment/titan-probe", "--", "python", "-c", command,
                          stdin=json.dumps(request)))
    require(result["code"] == expected_status, "unexpected webhook status")
    if expected_outcome is not None:
        require(result["body"].get("outcomes") == [expected_outcome], "unexpected webhook outcome")


def check_rbac():
    def can(role, verb, resource):
        subject = f"system:serviceaccount:{NS}:{role}"
        return k("auth", "can-i", verb, resource, "--as=" + subject, check=False).strip()
    require(can("titan-rollback-receiver", "patch", "service/titan-stable") == "yes", "receiver cannot patch stable")
    require(can("titan-rollback-receiver", "patch", "service/titan-green-preview") == "no", "receiver has excess permissions")
    require(can("titan-release-exporter", "patch", "service/titan-stable") == "no", "exporter has write access")
    require(can("titan-rollback-receiver", "get", "secret/titan-alert-auth") == "no", "receiver can read API secrets")
    record("least_privilege_verified")


def main():
    check_rbac()
    require(state()[0] == "blue", "expected initial stable blue")
    wait_for("healthy blue", lambda: stable_is("blue"), 45)
    record("baseline", revision="blue")
    query = quote('up{job="titan-release-exporter"}', safe="")
    def exporter_ready():
        result = response_json(PROM + "/api/v1/query?query=" + query)
        return result and any(v["value"][1] == "1" for v in result["data"]["result"])
    wait_for("Prometheus successful exporter scrape", exporter_ready)
    record("prometheus_scrape_verified")
    baseline = counters()
    token = base64.b64decode(k("get", "secret/titan-alert-auth", "-o", "jsonpath={.data.token}")).decode()
    generation = uuid.uuid4().hex
    webhook(generation, "wrong-auth-token", 401)
    record("unauthenticated_webhook_rejected")
    switched = False
    recovered = False
    try:
        switch("blue", "green", generation)
        switched = True
        record("promoted", revision="green", generation=generation)
        wait_for("Prometheus firing alert", lambda: prometheus_firing(generation))
        fired = time.monotonic()
        record("prometheus_alert_firing", generation=generation)
        wait_for("Alertmanager active alert", lambda: alertmanager_present(generation), 30)
        record("alertmanager_received", generation=generation)
        wait_for("authenticated rollback", lambda: state()[0] == "blue" and state()[1].get(ROLLED) == generation)
        wait_for("stable blue product recovery", lambda: stable_is("blue"))
        restored_ms = round((time.monotonic() - fired) * 1000, 2)
        record("rollback_and_business_recovery", generation=generation,
               observed_after_firing_ms=restored_ms)
        wait_for("Prometheus alert resolution", lambda: prometheus_firing(generation) is False)
        wait_for("Alertmanager resolved delivery", lambda: counters()["resolved"] > baseline["resolved"])
        recovered = True
        record("alertmanager_resolved_delivery", generation=generation)

        # Deliberately authenticate these requests with the lab token; neither
        # is permitted to change the stable selector.
        webhook(generation, token, 200, "duplicate")
        webhook(uuid.uuid4().hex, token, 200, "stale")
        final = counters()
        require(final["rolled_back"] - baseline["rolled_back"] == 1, "not exactly one rollback")
        require(final["duplicate"] > baseline["duplicate"] and final["stale"] > baseline["stale"],
                "duplicate/stale rejection not recorded")
        require(final["unauthorized"] > baseline["unauthorized"], "unauthorized request not recorded")
        require(state()[0] == "blue" and state()[1].get(ROLLED) == generation, "stable state changed")
        require(stable_is("blue"), "stable endpoint did not recover")
        record("duplicate_and_stale_rejected", rollback_count=1)
        evidence = Path("artifacts/alertmanager-release-evidence.json")
        evidence.parent.mkdir(parents=True, exist_ok=True)
        evidence.write_text(json.dumps({"scope":"actual local kind with Prometheus and Alertmanager",
                                        "result":"PASS", "events": EVENTS,
                                        "counter_deltas": {key: final[key]-baseline.get(key,0) for key in final}},
                                       indent=2)+"\n")
        print(f"PASS: real authenticated alert-driven rollback, resolved notification, and idempotency; {evidence}")
    finally:
        if switched and not recovered:
            try:
                active, ann = state()
                if active == "green" and ann.get(GEN) == generation:
                    switch("green", "blue", generation, cleanup=True)
                    record("cleanup_restored", revision="blue")
            except Exception:
                print("Cleanup could not safely restore the candidate; inspect the dedicated kind lab.", flush=True)


if __name__ == "__main__":
    main()
