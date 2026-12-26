"""Reproducible release drill: real concurrent HTTP servers, no cloud account."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
from time import sleep
from .service import get, serve, workload
from .release import Revision, ReleaseController, gateway


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def product(stable_url, revision, code=200):
    response = get(stable_url + "/api/v1/products/42")
    require(response.code == code and response.data().get("revision") == revision,
            f"unexpected stable response: {response.code}, {response.body!r}")
    return response


def drill(interval=0.1):
    """Two distinct failure experiments plus a healthy promotion. Fail closed."""
    if not 0 <= interval <= 10:
        raise ValueError("probe interval must be between 0 and 10 seconds")
    with ExitStack() as stack:
        def revision(name, mode="healthy"):
            return Revision(name, stack.enter_context(serve(workload(name, mode))))
        blue = revision("blue")
        bad_preview = revision("red", "unready")
        bad_live = revision("green", "latent-fault")
        healthy = revision("gold")
        controller = ReleaseController(blue, threshold=3)
        stable = stack.enter_context(serve(gateway(controller)))

        product(stable, "blue")
        require(controller.observe(stable) == "healthy", "baseline unhealthy")
        require(not controller.promote(bad_preview), "unready preview was promoted")
        product(stable, "blue")
        require(controller.snapshot() == (blue, 0), "preview changed stable route")

        # Readiness and process liveness pass; business endpoint fails after promotion.
        require(controller.promote(bad_live), "latent candidate should pass preview checks")
        product(stable, "green", code=503)
        outcomes = []
        for _ in range(controller.threshold):
            outcomes.append(controller.observe(stable))
            sleep(interval)
        require(outcomes == ["unhealthy", "unhealthy", "rolled_back"],
                f"rollback threshold violated: {outcomes}")
        require(controller.observe(stable) == "healthy", "service did not recover")
        product(stable, "blue")
        require(controller.counters["rollbacks"] == 1, "expected exactly one rollback")
        require(not controller.alert_active, "alert did not resolve")

        require(controller.promote(healthy), "healthy release rejected")
        product(stable, "gold")
        for _ in range(3):
            require(controller.observe(stable) == "healthy", "healthy promotion failed")
        controller.finalize()
        require(controller.counters["rollbacks"] == 1, "unexpected extra rollback")
        metrics = get(stable + "/metrics")
        require(metrics.code == 200 and b"titan_release_rollbacks_total 1" in metrics.body,
                "metrics unavailable")
        return {"scope": "local real HTTP drill (not Kubernetes or cloud)",
                "result": "PASS",
                "preview_rejection": True,
                "alert_rollback": True,
                "healthy_promotion": True,
                "final_revision": controller.snapshot()[0].name,
                "counters": dict(controller.counters),
                "events": controller.events,
                "metrics": metrics.body.decode()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, default=Path("artifacts/release-evidence.json"))
    parser.add_argument("--interval", type=float, default=0.1)
    args = parser.parse_args()
    evidence = drill(args.interval)
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps(evidence, indent=2) + "\n")
    for event in evidence["events"]:
        print(json.dumps(event))
    print("PASS: rejected bad preview, one automatic rollback, recovered, and promoted healthy revision")
    print(f"Evidence: {args.evidence}")


if __name__ == "__main__":
    main()
