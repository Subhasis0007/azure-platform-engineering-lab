#!/usr/bin/env bash
set -euo pipefail
# Intended only for the isolated kind-titan-release context created by make kind-up.
context=kind-titan-release
namespace=titan-release
kubectl --context "$context" -n "$namespace" get service titan-stable >/dev/null
if ! kubectl --context "$context" -n "$namespace" get secret titan-alert-auth >/dev/null 2>&1; then
  umask 077
  tokenfile=$(mktemp)
  trap 'rm -f "$tokenfile"' EXIT
  python3 -c 'import secrets; print(secrets.token_urlsafe(48), end="")' > "$tokenfile"
  kubectl --context "$context" -n "$namespace" create secret generic titan-alert-auth --from-file=token="$tokenfile"
fi
# The image from kind-up contains the receiver and exporter.
kubectl --context "$context" apply -f deploy/alerting/stack.yaml
for name in titan-release-exporter titan-rollback-receiver titan-release-prometheus titan-alertmanager; do
  kubectl --context "$context" -n "$namespace" rollout restart "deployment/$name"
  kubectl --context "$context" -n "$namespace" rollout status "deployment/$name" --timeout=180s
done
echo "Prometheus and Alertmanager release stack ready."
