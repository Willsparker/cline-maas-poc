#!/usr/bin/env python3
"""Export read-only audit evidence for Models as a Service (MaaS) on OpenShift AI 3.5.

Collects, for a period of N days, the evidence for the auditability acceptance criterion:

  api-keys.csv           every API key in the MaaS key store: owner, subscription, created,
                         expires, status, last used (MaaS API, admin search)
  maas-api-events.csv    API key lifecycle events from maas-api: created, revoked, bulk revoked,
                         unauthorized attempts (pod logs, or the LokiStack if forwarded)
  key-trail.csv          api-keys.csv joined with the events: adds the revocation time and the
                         groups at creation, as far as the events still exist
  usage-by-user.csv      requests and tokens per user, subscription and model (MaaS usage logs)
  api-audit-changes.csv  who changed MaaS policies, subscriptions, models, OpenShift AI,
                         identity and RBAC objects (API server audit log; optional)
  config/                current MaaS, model and group objects as YAML, with the last writer
  summary.md             what was collected, from which source, and the known gaps

The script only reads. Cluster access uses read-only oc commands (get, logs, adm node-logs,
whoami, auth can-i). Two read-only HTTP queries use the caller's own oc token: the MaaS API key
search (POST /maas-api/v1/api-keys/search) and the LokiStack query API.

Requirements: python3 (standard library only), oc logged in with a token (oc whoami -t) as a
MaaS administrator, that is a user allowed to create maasauthpolicies in the MaaS namespace.
The output contains user names: store it outside git (for example under local/).

Examples:
  scripts/audit-evidence.py --out local/audit-evidence
  scripts/audit-evidence.py --days 3 --events-from loki --audit-from loki --out local/audit
  scripts/audit-evidence.py --audit-from node-logs --out local/audit      # standalone control plane
  scripts/audit-evidence.py --audit-from hcp --mgmt-kubeconfig <mgmt-kubeconfig> \\
      --hcp-namespace <hosted-control-plane-namespace> --out local/audit
"""

import argparse
import csv
import datetime as dt
import json
import os
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

# Objects whose changes form the admin trail. Keep in sync with the kubeAPIAudit filter in
# manifests/06-usage-logging/audit-forwarding/clusterlogforwarder.yaml.
WATCHED = {
    "maas.opendatahub.io": {"maasauthpolicies", "maassubscriptions", "maasmodelrefs",
                            "maastenantconfigs", "configs", "externalmodels", "tenants",
                            "aitenants"},
    "serving.kserve.io": {"llminferenceservices", "llminferenceserviceconfigs"},
    "datasciencecluster.opendatahub.io": {"datascienceclusters"},
    "dscinitialization.opendatahub.io": {"dscinitializations"},
    "user.openshift.io": {"groups", "users", "identities"},
    "config.openshift.io": {"oauths", "apiservers"},
    "rbac.authorization.k8s.io": {"clusterrolebindings", "rolebindings", "clusterroles", "roles"},
    "observability.openshift.io": {"clusterlogforwarders"},
    "loki.grafana.com": {"lokistacks"},
}
SECRET_NAMESPACES = {"openshift-config", "redhat-ods-applications", "redhat-ods-monitoring",
                     "redhat-ai-gateway-infra", "models-as-a-service", "maas-models"}
WRITE_VERBS = {"create", "update", "patch", "delete", "deletecollection"}

# Objects exported to config/ (resource, all namespaces).
CONFIG_OBJECTS = [
    "maasauthpolicies.maas.opendatahub.io",
    "maassubscriptions.maas.opendatahub.io",
    "maasmodelrefs.maas.opendatahub.io",
    "maastenantconfigs.maas.opendatahub.io",
    "llminferenceservices.serving.kserve.io",
    "groups.user.openshift.io",
]

MAAS_API_MESSAGES = ("Created API key", "Revoked API key", "Bulk revoked API keys",
                     "Revoked tenant API keys", "Unauthorized API key revocation attempt",
                     "Unauthorized API key access attempt", "Unauthorized bulk revoke attempt")


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def oc(args, kubeconfig=None, check=True):
    cmd = ["oc"] + (["--kubeconfig", kubeconfig] if kubeconfig else []) + args
    res = subprocess.run(cmd, capture_output=True, text=True)
    if check and res.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:6])} ...: {res.stderr.strip()}")
    return res.stdout


def oc_stream(args, kubeconfig=None):
    """Yield stdout lines of a read-only oc command without holding all of it in memory."""
    cmd = ["oc"] + (["--kubeconfig", kubeconfig] if kubeconfig else []) + args
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as p:
        for line in p.stdout:
            yield line


class Http:
    def __init__(self, token, ca_file=None, insecure=False):
        self.token = token
        if insecure:
            self.ctx = ssl._create_unverified_context()
        else:
            self.ctx = ssl.create_default_context(cafile=ca_file)

    def request(self, method, url, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=120) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {url.split('?')[0]}: HTTP {e.code} {e.read()[:300]!r}")


def write_csv(path, rows, fields):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def iso(ts_ns):
    return dt.datetime.fromtimestamp(int(ts_ns) / 1e9, dt.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ")


# ---------------------------------------------------------------- API keys (MaaS key store)

def export_keys(http, maas_url):
    keys, offset = [], 0
    while True:
        body = {"filters": {"status": ["active", "revoked", "expired"], "includeEphemeral": True},
                "sort": {"by": "created_at", "order": "asc"},
                "pagination": {"limit": 100, "offset": offset}}
        page = http.request("POST", f"{maas_url}/maas-api/v1/api-keys/search", body)
        keys.extend(page.get("data", []))
        if not page.get("has_more"):
            return keys
        offset += 100


# ---------------------------------------------------------------- maas-api events

def parse_maas_api(line, source):
    """Return an event dict for an API key lifecycle line of maas-api, else None."""
    i = line.find("{")
    if i < 0:
        return None
    try:
        rec = json.loads(line[i:])
    except ValueError:
        return None
    # Lines forwarded by the logging collector wrap the original line in "message".
    if isinstance(rec.get("message"), str) and rec["message"].lstrip().startswith("{"):
        try:
            rec = json.loads(rec["message"])
        except ValueError:
            return None
    msg = rec.get("message") or rec.get("msg")
    if msg not in MAAS_API_MESSAGES:
        return None
    # handler.go and service.go each log "Created API key"; keep the handler line (has keyId).
    if msg == "Created API key" and "keyId" not in rec:
        if rec.get("groups") is not None:
            return {"_groups": rec.get("id"), "groups": rec.get("groups")}
        return None
    # store_postgres.go logs "Revoked API key" with "id" only; keep the handler line.
    if msg == "Revoked API key" and "keyId" not in rec:
        return None
    return {
        "time": rec.get("timestamp", ""),
        "event": msg,
        "key_id": rec.get("keyId", ""),
        "user_hash": rec.get("username") or rec.get("requestingUser") or "",
        "revoked_by_hash": rec.get("revokedBy", ""),
        "target_user_hash": rec.get("targetUser") or rec.get("keyOwner") or "",
        "count": rec.get("count", ""),
        "request_id": rec.get("request_id", ""),
        "source": source,
    }


def collect_events(lines, source):
    events, groups = [], {}
    for line in lines:
        e = parse_maas_api(line, source)
        if not e:
            continue
        if "_groups" in e:
            groups[e["_groups"]] = e["groups"]
        else:
            events.append(e)
    for e in events:
        if e["event"] == "Created API key" and e["key_id"] in groups:
            e["groups_at_creation"] = " ".join(
                g for g in groups[e["key_id"]] if not g.startswith("system:"))
    return events


def events_from_pods(days):
    log("maas-api events: reading the logs of all maas-api pods")
    out = oc(["logs", "-n", "redhat-ai-gateway-infra",
              "-l", "app.kubernetes.io/name=maas-api,app.kubernetes.io/component=api",
              f"--since={days * 24}h", "--tail=-1", "--prefix", "--max-log-requests=20"])
    return collect_events(out.splitlines(), "pod logs")


def loki_range(http, base, tenant, query, start_ns, end_ns, limit=5000):
    """Yield (ts_ns, line) for a LogQL log query, paging forward in time."""
    cursor = start_ns
    while True:
        params = urllib.parse.urlencode({"query": query, "start": cursor, "end": end_ns,
                                         "limit": limit, "direction": "forward"})
        res = http.request("GET", f"{base}/api/logs/v1/{tenant}/loki/api/v1/query_range?{params}")
        entries = sorted((int(ts), line) for s in res["data"]["result"] for ts, line in s["values"])
        for ts, line in entries:
            yield ts, line
        if len(entries) < limit:
            return
        cursor = entries[-1][0] + 1


def loki_instant(http, base, tenant, query):
    params = urllib.parse.urlencode({"query": query})
    res = http.request("GET", f"{base}/api/logs/v1/{tenant}/loki/api/v1/query?{params}")
    return res["data"]["result"]


def events_from_loki(http, loki, start_ns, end_ns):
    log("maas-api events: querying the LokiStack (tenant application)")
    q = ('{kubernetes_namespace_name="redhat-ai-gateway-infra",'
         'kubernetes_container_name="maas-api"} |~ "API key|bulk revoke"')
    return collect_events((line for _, line in loki_range(http, loki, "application", q,
                                                           start_ns, end_ns)), "LokiStack")


# ---------------------------------------------------------------- usage per user

def export_usage(http, loki, days):
    sel = '{service_name="models-as-a-service"} | user_id!="-"'
    rng = f"[{days}d]"
    rows = {}

    def row(m):
        k = (m.get("user_id", ""), m.get("subscription", ""), m.get("model", ""))
        return rows.setdefault(k, {"user_id": k[0], "subscription": k[1], "model": k[2],
                                   "requests": 0, "requests_2xx": 0, "requests_429": 0,
                                   "tokens_prompt": 0, "tokens_completion": 0,
                                   "tokens_total": 0})

    q = f"sum by (user_id, subscription, model, response_code) (count_over_time({sel} {rng}))"
    for r in loki_instant(http, loki, "application", q):
        n = int(float(r["value"][1]))
        x = row(r["metric"])
        x["requests"] += n
        code = r["metric"].get("response_code", "")
        if code.startswith("2"):
            x["requests_2xx"] += n
        elif code == "429":
            x["requests_429"] += n
    for field in ("tokens_prompt", "tokens_completion", "tokens_total"):
        q = (f"sum by (user_id, subscription, model) "
             f"(sum_over_time({sel} | unwrap {field} {rng}))")
        for r in loki_instant(http, loki, "application", q):
            row(r["metric"])[field] += int(float(r["value"][1]))
    return sorted(rows.values(), key=lambda r: (r["user_id"], r["subscription"], r["model"]))


# ---------------------------------------------------------------- API audit events

def keep_audit(e):
    if e.get("stage") != "ResponseComplete" or e.get("verb") not in WRITE_VERBS:
        return False
    o = e.get("objectRef") or {}
    if o.get("subresource"):
        return False
    group, res = o.get("apiGroup", ""), o.get("resource", "")
    if group == "" and res == "secrets":
        return o.get("namespace") in SECRET_NAMESPACES
    if res not in WATCHED.get(group, ()):
        return False
    groups = (e.get("user") or {}).get("groups") or []
    if (e.get("user") or {}).get("username") == "system:kube-controller-manager":
        return False
    if "system:serviceaccounts" in groups and is_operator_noise(group, res):
        return False
    return True


def is_operator_noise(group, res):
    """Objects that operators reconcile constantly; only changes by people are kept."""
    return (group in ("rbac.authorization.k8s.io", "loki.grafana.com", "user.openshift.io")
            or (group == "" and res == "secrets")
            or (group == "serving.kserve.io" and res == "llminferenceserviceconfigs"))


def audit_row(e, source):
    o = e.get("objectRef") or {}
    imp = (e.get("impersonatedUser") or {}).get("username", "")
    return {
        "time": e.get("requestReceivedTimestamp", ""),
        "user": (e.get("user") or {}).get("username", ""),
        "impersonated_user": imp,
        "verb": e.get("verb", ""),
        "api_group": o.get("apiGroup", ""),
        "resource": o.get("resource", ""),
        "namespace": o.get("namespace", ""),
        "name": o.get("name", ""),
        "response_code": (e.get("responseStatus") or {}).get("code", ""),
        "user_agent": e.get("userAgent", ""),
        "source_ips": " ".join(e.get("sourceIPs") or []),
        "audit_id": e.get("auditID", ""),
        "has_request_body": "yes" if "requestObject" in e else "no",
        "source": source,
    }


def parse_audit_lines(lines, start, source):
    rows = []
    for line in lines:
        i = line.find("{")
        if i < 0:
            continue
        try:
            e = json.loads(line[i:])
        except ValueError:
            continue
        if e.get("requestReceivedTimestamp", "") < start:
            continue
        if keep_audit(e):
            rows.append(audit_row(e, source))
    return rows


ROTATED = re.compile(r"audit-(\d{4}-\d{2}-\d{2})T(\d{2})-(\d{2})-(\d{2})")


def audit_from_node_logs(start):
    """Standalone control plane: read the current and rotated audit logs on the masters."""
    rows = []
    for path in ("kube-apiserver", "openshift-apiserver"):
        listing = oc(["adm", "node-logs", "--role=master", f"--path={path}/"], check=False)
        for entry in listing.splitlines():
            parts = entry.split()
            if len(parts) != 2 or not parts[1].endswith(".log"):
                continue
            node, name = parts
            m = ROTATED.search(name)
            if m and f"{m.group(1)}T{m.group(2)}:{m.group(3)}:{m.group(4)}" < start:
                continue  # rotated before the period started
            log(f"API audit: {node} {path}/{name}")
            rows += parse_audit_lines(oc_stream(["adm", "node-logs", node,
                                                 f"--path={path}/{name}"]), start, "node logs")
    return rows


def audit_from_hcp(kubeconfig, namespace, days, start):
    """Hosted control planes: the audit-logs sidecars on the management cluster."""
    rows = []
    for app in ("kube-apiserver", "openshift-apiserver"):
        log(f"API audit: management cluster, {namespace}, {app} audit-logs containers")
        lines = oc_stream(["logs", "-n", namespace, "-l", f"app={app}", "-c", "audit-logs",
                           f"--since={days * 24}h", "--tail=-1", "--max-log-requests=10"],
                          kubeconfig=kubeconfig)
        rows += parse_audit_lines(lines, start, "management cluster pod logs")
    return rows


def audit_from_loki(http, loki, start_ns, end_ns, start):
    log("API audit: querying the LokiStack (tenant audit)")
    groups = "|".join(re.escape(g) for g in WATCHED) + "|\"secrets\""
    q = f'{{log_type="audit"}} |~ `{groups}`'
    return parse_audit_lines((line for _, line in loki_range(http, loki, "audit", q,
                                                              start_ns, end_ns)),
                             start, "LokiStack")


# ---------------------------------------------------------------- configuration snapshot

def export_config(outdir):
    os.makedirs(os.path.join(outdir, "config"), exist_ok=True)
    rows = []
    for res in CONFIG_OBJECTS:
        raw = oc(["get", res, "-A", "-o", "json", "--show-managed-fields"], check=False)
        if not raw:
            continue
        items = json.loads(raw).get("items", [])
        for it in items:
            md = it["metadata"]
            last = max(md.get("managedFields") or [{}], key=lambda f: f.get("time", ""))
            rows.append({"resource": res.split(".")[0], "namespace": md.get("namespace", ""),
                         "name": md["name"], "created": md.get("creationTimestamp", ""),
                         "generation": md.get("generation", ""),
                         "last_write": last.get("time", ""), "last_manager": last.get("manager", ""),
                         "last_operation": last.get("operation", "")})
        with open(os.path.join(outdir, "config", f"{res.split('.')[0]}.yaml"), "w") as f:
            f.write(oc(["get", res, "-A", "-o", "yaml"], check=False))
    write_csv(os.path.join(outdir, "config", "objects.csv"), rows,
              ["resource", "namespace", "name", "created", "generation", "last_write",
               "last_manager", "last_operation"])
    return rows


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="output directory (keep it out of git)")
    ap.add_argument("--days", type=int, default=7, help="period in days, ending now (default 7)")
    ap.add_argument("--maas-namespace", default="models-as-a-service",
                    help="namespace of the MaaS policies and subscriptions")
    ap.add_argument("--maas-url", help="https://<maas-host>; default: from the Gateway")
    ap.add_argument("--loki-url", help="https://<lokistack-route>; default: Route usage")
    ap.add_argument("--events-from", choices=["pods", "loki"], default="pods",
                    help="maas-api events from pod logs (short history) or the LokiStack "
                         "(needs the stage 06 audit forwarding)")
    ap.add_argument("--audit-from", choices=["none", "node-logs", "loki", "hcp"], default="none",
                    help="API audit events: none, node-logs (standalone control plane), loki "
                         "(stage 06 audit forwarding), hcp (management cluster)")
    ap.add_argument("--mgmt-kubeconfig", help="kubeconfig of the management cluster (hcp)")
    ap.add_argument("--hcp-namespace", help="hosted control plane namespace (hcp)")
    ap.add_argument("--ca-file", help="CA bundle for the MaaS and LokiStack endpoints")
    ap.add_argument("--insecure", action="store_true",
                    help="skip TLS verification (development clusters only)")
    a = ap.parse_args()
    if a.audit_from == "hcp" and not (a.mgmt_kubeconfig and a.hcp_namespace):
        ap.error("--audit-from hcp needs --mgmt-kubeconfig and --hcp-namespace")

    user = oc(["whoami"]).strip()
    token = oc(["whoami", "-t"], check=False).strip()
    if not token:
        sys.exit("oc whoami -t returned no token: log in with a user token (oc login).")
    if oc(["auth", "can-i", "create", "maasauthpolicies.maas.opendatahub.io",
           "-n", a.maas_namespace], check=False).strip() != "yes":
        sys.exit(f"{user} is not a MaaS administrator (cannot create maasauthpolicies in "
                 f"{a.maas_namespace}); the key search would return only the caller's keys.")

    http = Http(token, a.ca_file, a.insecure)
    maas_url = a.maas_url or "https://" + oc(
        ["get", "gateway", "maas-default-gateway", "-n", "openshift-ingress",
         "-o", "jsonpath={.spec.listeners[0].hostname}"]).strip()
    loki = a.loki_url or "https://" + oc(
        ["get", "route", "usage", "-n", "redhat-ods-monitoring",
         "-o", "jsonpath={.spec.host}"], check=False).strip()

    now = dt.datetime.now(dt.timezone.utc)
    start_dt = now - dt.timedelta(days=a.days)
    start = start_dt.strftime("%Y-%m-%dT%H:%M:%S")
    start_ns, end_ns = int(start_dt.timestamp() * 1e9), int(now.timestamp() * 1e9)
    os.makedirs(a.out, exist_ok=True)
    notes = []

    log("API keys: MaaS key search")
    keys = export_keys(http, maas_url)
    write_csv(os.path.join(a.out, "api-keys.csv"), keys,
              ["id", "username", "name", "description", "subscription", "tenant", "creationDate",
               "expirationDate", "status", "lastUsedAt", "ephemeral"])

    events = (events_from_loki(http, loki, start_ns, end_ns) if a.events_from == "loki"
              else events_from_pods(a.days))
    events.sort(key=lambda e: e["time"])
    write_csv(os.path.join(a.out, "maas-api-events.csv"), events,
              ["time", "event", "key_id", "user_hash", "revoked_by_hash", "target_user_hash",
               "count", "groups_at_creation", "request_id", "source"])
    first_event = events[0]["time"] if events else ""

    created = {e["key_id"]: e for e in events if e["event"] == "Created API key"}
    revoked = {e["key_id"]: e for e in events if e["event"] == "Revoked API key"}
    trail = []
    for k in keys:
        c, r = created.get(k["id"], {}), revoked.get(k["id"], {})
        revoked_at = r.get("time", "")
        if k["status"] == "revoked" and not revoked_at:
            revoked_at = ("bulk revoke or before the events start"
                          if first_event else "no maas-api events available")
        trail.append({**k, "groups_at_creation": c.get("groups_at_creation", ""),
                      "created_event": "yes" if c else "no", "revokedAt": revoked_at,
                      "revoked_by_owner": ("yes" if r and c and r.get("revoked_by_hash") ==
                                           c.get("user_hash") else "")})
    write_csv(os.path.join(a.out, "key-trail.csv"), trail,
              ["id", "username", "name", "subscription", "groups_at_creation", "creationDate",
               "expirationDate", "status", "revokedAt", "revoked_by_owner", "lastUsedAt",
               "created_event", "ephemeral"])

    usage = []
    if loki != "https://":
        log("Usage: MaaS usage logs per user")
        try:
            usage = export_usage(http, loki, a.days)
        except RuntimeError as err:
            notes.append(f"Usage logs could not be read: {err}")
    else:
        notes.append("No Route usage in redhat-ods-monitoring; pass --loki-url.")
    write_csv(os.path.join(a.out, "usage-by-user.csv"), usage,
              ["user_id", "subscription", "model", "requests", "requests_2xx", "requests_429",
               "tokens_prompt", "tokens_completion", "tokens_total"])

    audit = []
    if a.audit_from == "node-logs":
        audit = audit_from_node_logs(start)
    elif a.audit_from == "hcp":
        audit = audit_from_hcp(a.mgmt_kubeconfig, a.hcp_namespace, a.days, start)
    elif a.audit_from == "loki":
        audit = audit_from_loki(http, loki, start_ns, end_ns, start)
    audit.sort(key=lambda r: r["time"])
    if a.audit_from != "none":
        write_csv(os.path.join(a.out, "api-audit-changes.csv"), audit,
                  ["time", "user", "impersonated_user", "verb", "api_group", "resource",
                   "namespace", "name", "response_code", "user_agent", "source_ips", "audit_id",
                   "has_request_body", "source"])

    log("Configuration: MaaS, model and group objects")
    objects = export_config(a.out)

    n_rev = sum(1 for k in keys if k["status"] == "revoked")
    n_rev_known = sum(1 for t in trail if t["status"] == "revoked" and t["revokedAt"][:1].isdigit())
    profile = oc(["get", "apiserver", "cluster", "-o", "jsonpath={.spec.audit.profile}"],
                 check=False).strip() or "unknown"
    with open(os.path.join(a.out, "summary.md"), "w") as f:
        f.write(f"""# MaaS audit evidence

- Exported: {now.strftime('%Y-%m-%dT%H:%M:%SZ')} by `{user}`; period: last {a.days} days (from {start}Z)
- MaaS endpoint: {maas_url}

| Evidence | File | Records | Source |
| --- | --- | --- | --- |
| API keys (all statuses) | api-keys.csv | {len(keys)} | MaaS key store (admin search) |
| Key lifecycle events | maas-api-events.csv | {len(events)} | maas-api, {a.events_from}; first event {first_event or 'none'} |
| Key trail | key-trail.csv | {len(trail)} | revocation time known for {n_rev_known} of {n_rev} revoked keys |
| Usage per user, subscription, model | usage-by-user.csv | {len(usage)} | LokiStack usage, tenant application |
| Admin changes | api-audit-changes.csv | {len(audit) if a.audit_from != 'none' else 'not collected'} | API server audit log, {a.audit_from}; audit profile {profile} |
| Current configuration | config/ | {len(objects)} | oc get, with last writer from managedFields |

Known gaps (OpenShift AI 3.5):

- The key store records no revocation time and no revoking user. The time comes from the maas-api
  event; maas-api replaces user names with a hash that changes per pod and restart.
  `revoked_by_owner` is "yes" only when the create and revoke events carry the same hash.
- Usage records carry the user and the subscription, not the key (`key_id` stays empty with
  Connectivity Link 1.4.4). Requests rejected before authentication (for example 404 for an
  unknown model) have no user.
- Pod logs and the API server audit log rotate; without the stage 06 audit forwarding the history
  is short. API audit events contain request bodies only with the WriteRequestBodies or
  AllRequestBodies audit profile.
""")
        for n in notes:
            f.write(f"- {n}\n")
    log(f"Done: {a.out}/summary.md")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as err:
        sys.exit(f"error: {err}")
