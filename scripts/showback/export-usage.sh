#!/usr/bin/env bash
# Export MaaS token usage for one period from the usage logs (LokiStack "usage") to CSV:
# one row per cost center, subscription, user and model, with the number of requests and the
# prompt and completion tokens. The CSV is the input of showback.py.
#
# Read-only: the script runs "oc get" and "oc whoami" only, and sends HTTP GET queries to the
# LokiStack gateway with your own token. It changes nothing on the cluster.
#
# Requirements:
# - MaaS usage logging enabled (stage 06), with the OTLP stream label service.name on the
#   LokiStack. The usage logs carry the exact token counts of every request.
# - Logged in with a token (oc whoami -t), as a user who can read application logs of the MaaS
#   monitoring namespace (for example a cluster administrator).
# - oc, curl, python3.
#
# Usage:
#   ./export-usage.sh --start 2026-11-01 --end 2026-12-01 > usage-2026-11.csv
#
# The period starts at 00:00 UTC on --start and ends at 00:00 UTC on --end (exclusive).

set -euo pipefail

START=""
END=""
MAAS_NAMESPACE="models-as-a-service"   # namespace of the MaaSSubscription objects
MONITORING_NAMESPACE=""                # default: monitoring-namespace in ConfigMap maas-parameters
LOKISTACK="usage"
CURL_TLS=()

usage() {
  cat <<'EOF'
Usage: export-usage.sh --start YYYY-MM-DD --end YYYY-MM-DD [options] > usage.csv

Options:
  --start DATE                 first day of the period, 00:00 UTC (required)
  --end DATE                   day after the period, 00:00 UTC, exclusive (required)
  --maas-namespace NS          namespace of the MaaSSubscription objects (default: models-as-a-service)
  --monitoring-namespace NS    namespace of the LokiStack (default: from ConfigMap maas-parameters)
  --cacert FILE                CA bundle for the LokiStack route certificate
  --insecure                   do not verify the route certificate (development clusters only)
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --start) START="$2"; shift 2 ;;
    --end) END="$2"; shift 2 ;;
    --maas-namespace) MAAS_NAMESPACE="$2"; shift 2 ;;
    --monitoring-namespace) MONITORING_NAMESPACE="$2"; shift 2 ;;
    --cacert) CURL_TLS=(--cacert "$2"); shift 2 ;;
    --insecure) CURL_TLS=(--insecure); shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ -z "$START" || -z "$END" ]]; then
  usage >&2
  exit 2
fi

start_s=$(date -u -d "$START" +%s)
end_s=$(date -u -d "$END" +%s)
range_s=$((end_s - start_s))
if (( range_s <= 0 )); then
  echo "--end must be after --start" >&2
  exit 2
fi
# The default LokiStack query limit (maxQueryLength) is 721 hours: export at most one month
# per run.
if (( range_s > 721 * 3600 )); then
  echo "The period is longer than 721 hours. Export one month per run." >&2
  exit 2
fi

if [[ -z "$MONITORING_NAMESPACE" ]]; then
  MONITORING_NAMESPACE=$(oc get configmap maas-parameters -n redhat-ods-applications \
    -o jsonpath='{.data.monitoring-namespace}' 2>/dev/null || true)
  MONITORING_NAMESPACE=${MONITORING_NAMESPACE:-redhat-ods-monitoring}
fi

token=$(oc whoami -t 2>/dev/null) || {
  echo "oc whoami -t returned no token. Log in with a token (oc login), not a client certificate." >&2
  exit 1
}
host=$(oc get route "$LOKISTACK" -n "$MONITORING_NAMESPACE" -o jsonpath='{.spec.host}')
base="https://${host}/api/logs/v1/application/loki/api/v1/query"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# Cost center per subscription (spec.tokenMetadata.costCenter). Subscriptions deleted since
# the period appear without a cost center.
oc get maassubscription -n "$MAAS_NAMESPACE" \
  -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.spec.tokenMetadata.costCenter}{"\n"}{end}' \
  > "$tmp/cost-centers.tsv"

# Successful requests only. Failed requests (wrong model, HTTP 403 or 429) carry no tokens.
selector='{service_name="models-as-a-service"} | response_code="200"'
by='subscription, user_id, model'

query() {
  curl -sS --fail-with-body "${CURL_TLS[@]}" -G \
    -H "Authorization: Bearer ${token}" \
    --data-urlencode "query=$1" \
    --data-urlencode "time=${end_s}" \
    "$base" > "$2"
}

query "sum by (${by}) (count_over_time(${selector} [${range_s}s]))" "$tmp/requests.json"
query "sum by (${by}) (sum_over_time(${selector} | unwrap tokens_prompt [${range_s}s]))" "$tmp/prompt.json"
query "sum by (${by}) (sum_over_time(${selector} | unwrap tokens_completion [${range_s}s]))" "$tmp/completion.json"

python3 - "$tmp" "$START" "$END" <<'EOF'
import csv, json, sys

tmp, start, end = sys.argv[1:4]

cost_centers = {}
with open(f"{tmp}/cost-centers.tsv") as f:
    for line in f:
        name, _, cc = line.rstrip("\n").partition("\t")
        if name:
            cost_centers[name] = cc

rows = {}
for column in ("requests", "prompt", "completion"):
    with open(f"{tmp}/{column}.json") as f:
        data = json.load(f)
    if data.get("status") != "success":
        sys.exit(f"Query for {column} failed: {data}")
    for r in data["data"]["result"]:
        m = r["metric"]
        key = (m.get("subscription", ""), m.get("user_id", ""), m.get("model", ""))
        rows.setdefault(key, {"requests": 0, "prompt": 0, "completion": 0})
        rows[key][column] = int(float(r["value"][1]))

out = csv.writer(sys.stdout, lineterminator="\n")
out.writerow(["period_start", "period_end", "cost_center", "subscription", "user", "model",
              "requests", "prompt_tokens", "completion_tokens"])
for (sub, user, model), v in sorted(rows.items(), key=lambda kv: (cost_centers.get(kv[0][0], ""), kv[0])):
    out.writerow([start, end, cost_centers.get(sub, ""), sub, user, model,
                  v["requests"], v["prompt"], v["completion"]])
EOF
