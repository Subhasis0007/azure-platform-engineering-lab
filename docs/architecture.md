# Architecture decisions

## Release safety

**Problem:** Liveness alone cannot detect business failures. Blue-green deployment makes a healthy fallback available, but an operator must distinguish an unready candidate before promotion from one that degrades after promotion.

**Decision:** Gate the candidate on health and readiness. Route stable traffic atomically by generation. Probe the business endpoint through the stable gateway. A sustained fault triggers one guarded rollback; only a successful business probe clears the alert. Retain a previous revision during the rollback window, then finalize.

**Trade-offs:** The first implementation runs in one process, so its route state and event list are not durable or highly available. It models a single release controller, rather than introducing distributed state without a testbed. The probe threshold is intentionally aggressive for a fast, deterministic drill. A production controller should use persisted release state, leader election, independent synthetic probes and longer SLO-aligned windows.

## Scope boundary

The workload and gateway exchange actual HTTP over localhost. The release controller is a local deterministic lab and does not impersonate Kubernetes, Prometheus, Azure Monitor or Alertmanager. The fault injection is explicit in the test workload; no remote service is targeted. Production topology, real cloud resilience and high-volume traffic remain separate milestones.

## Kubernetes layer and next step

The dedicated kind manifests and controller script are included for actual Service selector switching; their runtime evidence is separate from localhost HTTP evidence. In the next iteration, package the workload image in a multi-stage build with a locked digest, deploy blue and green independently, set distinct Service selectors, and protect the control path with least-privilege RBAC. Perform selector changes with compare-and-set and keep known-good replicas alive. A release-scoped Alertmanager receiver should authenticate the event, deduplicate repeated notifications and confirm the expected generation before rollback. Attach a real cluster CI run and a redacted evidence timeline before marking this step complete.

## SLO next step

Define success rate and latency objectives against the product API; exclude health checks from business traffic SLIs. Track error-budget burn using longer and shorter evaluation windows. A release-specific synthetic probe complements, rather than replaces, burn-rate paging. Instrument requests with bounded label cardinality.

## Safety

This lab uses ephemeral localhost ports by default and never provisions cloud infrastructure. Optional container runs expose only loopback. The demo exits and closes its endpoints even on failure. No secrets, tokens or real personal data are needed.

## Alert-driven rollback layer

Prometheus scrapes a release-aware business probe and evaluates a sustained-failure rule. Alertmanager delivers firing and resolved notifications to an internal receiver authenticated with an ephemeral bearer token. The receiver reads exactly one Service and atomically tests its resourceVersion, release generation, previous and active selectors before patching the route and persistent rollback-generation annotation. Duplicate events after a restart are safe because idempotency state resides on the Service. Stale events from older release generations are acknowledged without mutation. Only the named receiver ServiceAccount may patch the single stable Service; the exporter ServiceAccount may read it, but not write it.

This experiment uses fast alert intervals and a deliberately faulty candidate. It demonstrates control-loop behavior, not a production SLO or multi-tenant security boundary. Internal HTTP is acceptable only within this single-user ephemeral lab; production needs TLS/mTLS, network policies, monitoring of webhook errors, durable audit logs, and reviewed rollout ownership.
