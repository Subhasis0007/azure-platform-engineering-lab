# TITAN | Azure Platform Engineering Lab

A release engineering and SRE portfolio project built to **demonstrate behavior, not just deploy tools**. Everything in milestone 1 works without Azure, AWS, Docker, paid services, or credentials.

> This is a new GitHub implementation. Older TITAN lab benchmarks are not claimed as results of this repository.

## Start here

Requires Python 3.10+; no third-party Python packages. Works on macOS/Linux (including Apple Silicon).

```sh
make all
# Or without make:
python3 -m unittest discover -s tests -v
python3 -m titan.demo
```

The demo launches four real HTTP workload instances on ephemeral localhost ports and a stable traffic gateway, then runs two separate failure drills:

1. Blue serves traffic. An unready red candidate is rejected by the preview gate; stable traffic remains on blue.
2. A green candidate passes readiness and liveness but returns a synthetic 503 at the product endpoint. Traffic shifts to green. Three consecutive real HTTP probe failures fire a local release alert and trigger exactly one automatic rollback to blue.
3. A successful probe confirms recovery and resolves the alert. A healthy gold candidate passes the same control loop and is finalized.

A failure in any acceptance condition exits nonzero. Evidence is written to `artifacts/release-evidence.json` with ordered events, measured elapsed milliseconds, counters, and Prometheus-format metrics. Results depend on your run.

```mermaid
flowchart LR
    Probe["Synthetic product probe"] --> Stable["Stable HTTP gateway"]
    Stable -->|Active revision| Blue["Blue: healthy"]
    Stable -. promotion .-> Green["Green: latent fault"]
    Gate["Preview readiness and health"] --> Controller["Release controller"]
    Controller -->|Guarded atomic route switch| Stable
    Probe -->|Consecutive failure threshold| Controller
    Controller -->|Rollback and recovery validation| Blue
    Controller --> Metrics["Metrics and evidence journal"]
```

## Why this is not a hello-world deployment

- Distinct preview rejection and alert-triggered rollback acceptance tests.
- Thread-safe route updates and generation guards against stale samples.
- Bounded HTTP probes with explicit failure handling.
- The previous revision remains available until three consecutive healthy probes permit finalization.
- Test metrics include preview rejection, promotion, probe failures, alerts, rollback, active revision and HTTP status counters.
- The workload includes `/healthz`, `/readyz`, and a synthetic business endpoint. Fault modes are deterministic and never call an external dependency.

## Container (optional)

```sh
docker build -t titan-workload:local .
docker run --rm -p 127.0.0.1:8080:8080 titan-workload:local --revision blue
curl http://127.0.0.1:8080/api/v1/products/42
```

The image runs the workload as a non-root user. The release drill above runs in Python with actual HTTP, and **is not a Kubernetes, Azure, Jenkins, Prometheus-server, or production-scale validation**. The local controller's alert is a synthetic threshold, not an Alertmanager notification.

## Roadmap and exit criteria

| Milestone | Deliverable | Exit criterion |
|---|---|---|
| 1 | Local release and failure loop | Bad preview rejected, late fault triggers one rollback, successful recovery verified |
| 2 | kind + container workload | Deployment/Service switching, RBAC, health and recovery tests under real Kubernetes |
| 3 | CI/CD and GitOps | Reproducible build, image scanning, deployment promotion, rollback and evidence artifacts |
| 4 | Observability | Prometheus alert rules, Alertmanager routing, traces, logs, SLO/error budget |
| 5 | Stateful workloads | PostgreSQL/Redis resilience, queued events, backup and recovery evidence |
| 6 | Infrastructure | Terraform and Ansible local emulator, optional Azure architecture (no automatic cloud provisioning) |
| 7 | Capacity engineering | Real load test, bottleneck diagnosis, autoscaling tests and 10M-user design assumptions |

See [architecture decisions](docs/architecture.md) for scope and trade-offs. These are targets, not completed features. Never claim a 10M-user benchmark without a corresponding measured workload.
