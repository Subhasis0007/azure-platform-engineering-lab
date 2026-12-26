#!/usr/bin/env bash
set -euo pipefail
# Dedicated disposable local cluster. Never uses the current kubectl context.
cluster=titan-release
context=kind-titan-release
for command in docker kind kubectl; do
  command -v "$command" >/dev/null || { echo "Missing dependency: $command" >&2; exit 1; }
done
docker info >/dev/null
if ! kind get clusters | grep -qx "$cluster"; then
  kind create cluster --name "$cluster" --wait 120s
fi
docker build -t titan-workload:local .
kind load docker-image titan-workload:local --name "$cluster"
kubectl --context "$context" apply -f deploy/kind/workloads.yaml
for release in blue green probe; do
  kubectl --context "$context" -n titan-release rollout status "deployment/titan-$release" --timeout=120s
done
# Red is deliberately unready; wait only for Running, not Ready.
kubectl --context "$context" -n titan-release wait --for=jsonpath='{.status.phase}'=Running pod -l app=titan-workload,track=red --timeout=120s
echo "Dedicated kind cluster ready. Run make kind-demo."
