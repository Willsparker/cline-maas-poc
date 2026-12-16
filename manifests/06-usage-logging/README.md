# Stage 06: usage logging and audit forwarding

Per-user usage records for showback, and a durable audit trail for API keys and administrative
changes.

| Directory | Content | Status |
| --- | --- | --- |
| (planned) | LokiStack `usage`, S3 Secret template, MaaS `usageLogging` | planned; see the [dev cluster reference](../../reference/dev-cluster/monitoring/usage-logging.yaml) |
| `logging-operator/` | Red Hat OpenShift Logging operator 6.6 (Namespace, OperatorGroup, Subscription) | drafted, **to test** |
| `audit-forwarding/` | ClusterLogForwarder `maas-audit`: maas-api events and API audit events into the LokiStack `usage` | drafted, **to test** |
| `audit-forwarding-siem/` | Optional overlay: the same forwarder with an extra syslog output to a SIEM | example, **to test** |
| `logging-console/` | UIPlugin `logging`: the console view Observe > Logs for the LokiStack `usage` (needs the Cluster Observability Operator) | tested on dev cluster |

The runbook and test procedure for auditability are in
[docs/acceptance/09-auditability.md](../../docs/acceptance/09-auditability.md). The evidence export
is [scripts/audit-evidence.py](../../scripts/audit-evidence.py).

## Why audit forwarding is needed

Verified on a development cluster (OpenShift 4.22, OpenShift AI 3.5.2) and against
`red-hat-data-services/models-as-a-service`, branch `rhoai-3.5` (commit `a3e21ea1`):

- **The key store keeps the state of a key, not its history.** Table `api_keys` has `created_at`,
  `expires_at`, `last_used_at` and `status`. Revoking sets `status = 'revoked'`; there is no
  revocation time and no revoking user (`maas-api/internal/api_keys/store_postgres.go`).
- **maas-api logs every key event.** `Created API key` (key ID, key prefix, groups) and
  `Revoked API key` (key ID). User names are replaced by an HMAC with a random key per process
  (`maas-api/internal/logger/redaction.go`): the same user has a different hash in another pod or
  after a restart. The key ID links an event to the owner in the key store.
- **Pod logs are short-lived.** On the development cluster the maas-api log reached back about two
  days; events of older keys were gone. `oc logs deploy/maas-api` also reads only one pod.
- **The API server audit log rotates within hours.** On the development cluster the current files
  covered about eight hours. The default audit profile (`Default`) records who changed which object
  and when, without the request body.

The forwarder copies both sources into the LokiStack `usage`, next to the MaaS usage logs, so that
one store holds the evidence for usage and auditability:

| Pipeline | Input | LokiStack tenant |
| --- | --- | --- |
| `maas-api-events` | container `maas-api` in `redhat-ai-gateway-infra` (health probes dropped) | `application` |
| `maas-admin-changes` | Kubernetes and OpenShift API audit events, filtered to writes on MaaS, model, OpenShift AI, identity, RBAC and logging objects; Secrets as metadata only | `audit` |

The audit filter rules are in [clusterlogforwarder.yaml](audit-forwarding/clusterlogforwarder.yaml).
RBAC changes made by service accounts (operator reconciles) are dropped; changes by people and
by GitOps service accounts to the other objects are kept.

## Prerequisites

- The LokiStack `usage` in `redhat-ods-monitoring` (OpenShift AI usage logging).
- The `cluster-logging` operator package in the mirror. It is not part of the MaaS prerequisites;
  add it to the ImageSetConfiguration (channel `stable-6.6`, matching the Loki operator).
- Retention: by default the LokiStack keeps logs as long as the object storage keeps them. Set
  `spec.limits.global.retention.days` (and per tenant, if audit records must be kept longer than
  usage records) to the retention your audit policy requires. **To test.**
- Optional: an API server audit profile that records request bodies (see below).

## Hosted control planes

With hosted control planes, the API servers and their audit logs run on the **management cluster**,
in the hosted control plane namespace. The `api-audit` input on the hosted cluster then collects
nothing; the maas-api pipeline works unchanged. Verified against `openshift/hypershift`, main
(commit `903ad17a`), `control-plane-operator/controllers/hostedcontrolplane/v2/assets/`:

- The `kube-apiserver`, `openshift-apiserver` and `oauth-openshift` pods each have a sidecar
  container `audit-logs` that writes the audit log to stdout. MaaS custom resources are served by
  `kube-apiserver`; OpenShift groups and users by `openshift-apiserver`.
- The management cluster administrators can forward these containers with a ClusterLogForwarder
  on the management cluster (an `application` input with `namespace: <hosted-control-plane-namespace>`
  and the container `audit-logs`), or configure `spec.auditWebhook` on the `HostedCluster` to send
  audit events to a webhook. Until then, the evidence script reads the sidecars directly
  (`--audit-from hcp`); history is limited to the pod logs.
- The audit profile of a hosted cluster is set in the `HostedCluster` on the management cluster,
  `spec.configuration.apiServer.audit.profile`, not in the hosted cluster's `APIServer` resource.

What a hosted control plane environment needs for a complete audit trail:

| Item | Where | Who |
| --- | --- | --- |
| `cluster-logging` operator package (stable-6.6) in the mirror and installed | hosted cluster | platform owners |
| ClusterLogForwarder `maas-audit` (this stage) | hosted cluster | platform owners |
| Forwarding of the `audit-logs` containers of `kube-apiserver` and `openshift-apiserver`, or an audit webhook | management cluster | management cluster administrators |
| Read access to those audit records for the auditors | management cluster or the target store | management cluster administrators |
| Decision on the audit profile (`Default` or `WriteRequestBodies`) | `HostedCluster` | platform owners with the management cluster administrators |

## Audit profile

| Profile | Records | Use |
| --- | --- | --- |
| `Default` | metadata of every request: user, verb, object, time, response code | who changed what and when |
| `WriteRequestBodies` | additionally the request body of create, update and patch | also what was changed; more volume |

OpenShift logs sensitive resources such as Secrets, Routes and OAuth clients at metadata level
only, whatever the profile. With `Default`, the content
of a change is reconstructed from Git (GitOps) or from the configuration snapshot of the evidence
script.

## Apply and check

```bash
oc kustomize manifests/06-usage-logging/logging-operator      # review
oc apply -k manifests/06-usage-logging/logging-operator
oc get installplan -n openshift-logging                       # approve the install plan (Manual)
oc get csv -n openshift-logging

oc apply -k manifests/06-usage-logging/audit-forwarding       # or audit-forwarding-siem
oc get clusterlogforwarder maas-audit -n openshift-logging \
  -o jsonpath='{range .status.conditions[*]}{.type}={.status} {.message}{"\n"}{end}'
oc get pods -n openshift-logging                              # collector DaemonSet maas-audit
```

Expected (**to test**): the forwarder reports `Ready=True`; collector pods run on every node.
After an API key is created, the event appears in the LokiStack within a minute:

```bash
LOKI=https://$(oc get route usage -n redhat-ods-monitoring -o jsonpath='{.spec.host}')
curl -sG -H "Authorization: Bearer $(oc whoami -t)" \
  "$LOKI/api/logs/v1/application/loki/api/v1/query_range" \
  --data-urlencode 'query={kubernetes_container_name="maas-api"} |= "API key"' \
  --data-urlencode "start=$(date -d '-1 hour' +%s)000000000"
```

## Read the records in the web console

`logging-console/` adds the logging view of the Cluster Observability Operator to the web console
and points it at the LokiStack `usage`. Install the operator first (package
`cluster-observability-operator`; on air-gapped clusters it must be in the mirror), then:

```bash
oc apply -k manifests/06-usage-logging/logging-console
oc get uiplugin logging -o jsonpath='{range .status.conditions[*]}{.type}={.status} {.message}{"\n"}{end}'
# expected: Reconciled=True, Available=True, Degraded=False; reload the console afterwards
```

The view is **Observe > Logs** in the Administrator perspective. It queries the LokiStack with the
token of the logged-in user: cluster administrators see every tenant, other users need the
ClusterRoles `cluster-logging-application-view` or `cluster-logging-audit-view`, which the operator
creates. The records contain user names: grant these roles only to auditors.

How to use the page:

1. Choose the tenant in **Select a tenant** (`application` for usage records and maas-api events,
   `audit` for API audit events) and a time range (up to **Last 2 weeks**, or a custom range).
2. Click **Show Query**, replace the query with one of the queries below and click **Run Query**.
3. Expand a row to see every field of the record, sorted by name. **Export as CSV** saves the
   current result with one column per field.

Each record is one row. Verified on the development cluster (Cluster Observability Operator 1.5.6,
logging view 6.2):

| Question | Tenant | Query |
| --- | --- | --- |
| All model requests | `application` | `{log_type="application", service_name="models-as-a-service"}` |
| Requests of one user | `application` | `{log_type="application", service_name="models-as-a-service"} \| user_id="<user>"` |
| Requests of one subscription or model | `application` | `{log_type="application", service_name="models-as-a-service"} \| subscription="team-a"` (or `\| model=~".*<model>"`) |
| Rejected requests (no key, revoked key, rate limit) | `application` | `{log_type="application", service_name="models-as-a-service"} \| response_code=~"401\|403\|429"` |
| API key events (created, revoked, bulk revoked) | `application` | `{log_type="application", kubernetes_namespace_name="redhat-ai-gateway-infra", kubernetes_container_name="maas-api"} \|= "API key" \| json \| line_format "{{.message}}"` |
| Changes to MaaS and model objects, with user | `audit` | `{log_type="audit"} \| json \| objectRef_apiGroup=~"maas.opendatahub.io\|serving.kserve.io" \| line_format "{{.verb}} {{.objectRef_resource}}/{{.objectRef_name}} in {{.objectRef_namespace}} by {{.user_username}}: {{.responseStatus_code}}"` |

In the table, `\|` stands for `|`. Notes:

- Usage records carry the fields `user_id`, `groups`, `subscription`, `model`, `response_code` and
  `tokens_prompt`, `tokens_completion`, `tokens_total`. The log line itself only holds the response
  code and the path. `model` holds the full model path, hence the regular expression. `-` in the
  token fields means the response carried no token count (for example a streamed request without
  `stream_options.include_usage`).
- API key events name the key ID (`keyId` or `id`), not the user: maas-api hashes user names. The
  key ID links an event to its owner in the key store (`key-trail.csv` of the evidence script does
  this join).
- The `audit` tenant is empty on hosted control planes (see above). Groups and users are in
  `user.openshift.io`, RBAC in `rbac.authorization.k8s.io`; extend the `objectRef_apiGroup`
  expression to see them.
- The view loads 100 records at a time (`spec.logging.logsLimit` of the UIPlugin changes it); at
  the end of the table, **More data available, Click to load** loads the next ones. **Export as
  CSV** saves the records loaded so far. The console is for looking things up; for evidence that
  covers a whole period, use the evidence script.
