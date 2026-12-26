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

## Dedicated kind Kubernetes deployment

Optional second layer; requires Docker, kind, kubectl and an internet connection for initial image pulls. It operates only on the explicitly named `kind-titan-release` context and never changes a remote cloud cluster.

```sh
make kind-up
make kind-demo
make kind-status
```

The cluster manifest runs blue and green with two replicas, unready red with one replica, and an HTTP probe workload. It sets non-root containers, resource boundaries, readiness/liveness checks, and a stable ClusterIP Service. The drill verifies bad red readiness and then uses a resource-version guarded Service selector patch to promote green. A real in-cluster product probe detects three sustained 503s and restores blue with a guarded patch. The resulting `artifacts/kind-release-evidence.json` is separate from the local drill results.

Run `make kind-monitoring` to provision an optional Prometheus instance and scrape the HTTP workload metrics, then:

```sh
kubectl --context kind-titan-release -n titan-release port-forward svc/titan-prometheus 9090:9090
# http://localhost:9090 ; try titan_workload_http_requests_total
```

This starter scrape uses service-level targets (not per-pod Kubernetes discovery). It makes no Alertmanager delivery claim. To access the stable API interactively, use the probe workload or port-forward; a port-forward session remains pinned to a single pod, so do not use it to verify a selector switch. The in-cluster probe verifies real Service routing.

Only remove the lab when you are done, with `kind delete cluster --name titan-release`. There is no automatic deletion.

**Verification status:** the Python drill and tests are verified locally. Kubernetes, Docker and Prometheus execution require their tools; do not label this cluster path as tested until its own drill passes.

## Real Prometheus → Alertmanager → guarded rollback

```sh
make alert-up
make alert-demo
```

This optional layer runs actual Prometheus and Alertmanager in the dedicated kind cluster. The exporter probes the stable business endpoint at scrape time and labels the current release generation. Prometheus evaluates a sustained-failure rule; Alertmanager sends an authenticated webhook. The receiver atomically restores the previous selector and records the rollback generation in a Service annotation. A delayed alert from an earlier generation or a duplicate notification cannot change the route.

The drill checks service-scoped RBAC, successful Prometheus scrapes, unauthorized request rejection, an actual firing Prometheus alert, Alertmanager delivery, one rollback, business recovery, resolved notification, and authenticated duplicate/stale rejection. Evidence: `artifacts/alertmanager-release-evidence.json`.

The webhook Secret is randomly generated in-cluster at setup and is never committed or written to output. Only Alertmanager and the receiver mount it. This lab uses internal ClusterIP HTTP with a bearer token; production must use TLS/mTLS and stronger network isolation. The receiver may patch only `service/titan-stable`; the exporter may only read it. Alert thresholds are intentionally short for a deterministic drill, not production SLOs.

```mermaid
flowchart LR
    P["Prometheus"] -->|scrape| E["Business probe exporter"]
    E -->|HTTP product probe| S["Stable Service"]
    E -->|read generation| K["Kubernetes API"]
    P -->|firing/resolved alert| A["Alertmanager"]
    A -->|Bearer-authenticated webhook| R["Rollback receiver"]
    R -->|CAS patch active selector + rollback ID| K
    K --> S
```

## Continuous verification

The GitHub Actions workflow runs local unit/integration checks, a separate kind cluster release drill, and the real Prometheus/Alertmanager webhook drill on pull requests and main pushes. It uses read-only repository permissions, a pinned checkout action, a pinned kind build and a checksum-verified kubectl binary. Both jobs write evidence to their run summaries; a green local job does not imply a green cluster job.

## Roadmap and exit criteria

| Milestone | Deliverable | Exit criterion |
|---|---|---|
| 1 | Local release and failure loop | Bad preview rejected, late fault triggers one rollback, successful recovery verified |
| 2 | kind + container workloads | Deployment/Service switching and real cluster probe/rollback evidence; controller RBAC remains a target |
| 3 | CI/CD and GitOps | Reproducible build, image scanning, deployment promotion, rollback and evidence artifacts |
| 4 | Observability | Prometheus alert rules, Alertmanager routing, traces, logs, SLO/error budget |
| 5 | Stateful workloads | PostgreSQL/Redis resilience, queued events, backup and recovery evidence |
| 6 | Infrastructure | Terraform and Ansible local emulator, optional Azure architecture (no automatic cloud provisioning) |
| 7 | Capacity engineering | Real load test, bottleneck diagnosis, autoscaling tests and 10M-user design assumptions |

See [architecture decisions](docs/architecture.md) for scope and trade-offs. These are targets, not completed features. Never claim a 10M-user benchmark without a corresponding measured workload.
