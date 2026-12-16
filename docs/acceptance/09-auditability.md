# Acceptance criterion: auditability

**Criterion.** Every API key can be traced to a person from creation to revocation; administrative
changes to models, access policies and subscriptions are recorded with who and when; model usage
is attributed per user and subscription; the records can be exported.

**Status.** Key trail, usage attribution and the evidence export verified on a development cluster
(OpenShift 4.22, OpenShift AI 3.5.2, Connectivity Link 1.4.4). Durable forwarding (stage 06) and
the hosted control plane path are **to test**.

## Where the evidence comes from

| Evidence | Source | History | How to read it |
| --- | --- | --- | --- |
| Keys per user: name, subscription, created, expires, status, last used | MaaS key store (PostgreSQL), through the MaaS API | as long as the database keeps the rows; revoked keys are kept | `POST /maas-api/v1/api-keys/search` as a MaaS administrator; script `api-keys.csv` |
| Revocation time, groups at creation | maas-api log events (`Created API key`, `Revoked API key`, `Bulk revoked API keys`) | pod log only (days) unless forwarded | script `maas-api-events.csv`, `key-trail.csv`; LokiStack tenant `application` with stage 06 |
| Who changed MaaS policies, subscriptions, models, OpenShift AI, groups, RBAC | API server audit log | hours on the nodes unless forwarded | stage 06 forwarding into the LokiStack tenant `audit`; script `api-audit-changes.csv` |
| Requests and tokens per user, subscription, model | MaaS usage logs in the LokiStack `usage` | LokiStack retention | usage dashboards in the OpenShift AI dashboard; script `usage-by-user.csv` |
| Current configuration and its last writer | Kubernetes objects (`managedFields`) | current state only | script `config/` |
| Export to a SIEM | ClusterLogForwarder output (syslog, HTTP, Splunk, Kafka, OTLP) | as the SIEM keeps it | stage 06 overlay `audit-forwarding-siem` (example) |
| Single records for a quick check (requests, key events, changes) | LokiStack `usage`, tenants `application` and `audit` | LokiStack retention | web console, Observe > Logs, with stage 06 [`logging-console`](../../manifests/06-usage-logging/README.md#read-the-records-in-the-web-console) |

A MaaS administrator, for the MaaS API, is a user who may `create maasauthpolicies` in the MaaS
namespace (`maas-api/internal/auth/sar_admin_checker.go`, branch `rhoai-3.5`).

## Prerequisites

- Personal accounts only, no shared accounts: the trail attributes everything to the OpenShift user
  name. User names must map to persons (directory accounts).
- Usage logging enabled (LokiStack `usage`, MaaS `Config` `spec.usageLogging: true`).
- For durable records: stage 06 [audit forwarding](../../manifests/06-usage-logging/README.md). On
  hosted control planes, also the management cluster part described there.
- For the test: a test user in a consumer group (for example `team-a`), a MaaS administrator
  account, and the evidence script [scripts/audit-evidence.py](../../scripts/audit-evidence.py).

## Test procedure

Run the steps in order and note the times (UTC). Replace `<maas-host>` and `<model>`.

### 1. Key trail per user

1. As the test user, create an API key in the OpenShift AI dashboard (Models as a Service, API
   keys), for example `audit-test`.
2. Send one request with the key:

   ```bash
   curl -s https://<maas-host>/v1/chat/completions -H "Authorization: Bearer $KEY" \
     -H 'Content-Type: application/json' \
     -d '{"model":"<model>","messages":[{"role":"user","content":"Say OK."}],"max_tokens":20}'
   ```

3. Revoke the key in the dashboard. Send the request again.
4. As the administrator, run the evidence script:

   ```bash
   scripts/audit-evidence.py --days 1 --out local/audit-evidence
   ```

Expected:

- Step 3: the second request returns HTTP 403 (expired or revoked key, as documented in
  `docs/content/user-guide/inference.md` of the MaaS source; seen on the development cluster). A
  request without a key returns 401.
- `key-trail.csv` has a row for `audit-test` with the test user, the subscription, the creation
  time, `status` `revoked`, `revokedAt` with the time of step 3, `lastUsedAt` with the time of
  step 2, the user's groups at creation and `revoked_by_owner` `yes`.
- `maas-api-events.csv` has the `Created API key` and `Revoked API key` events with the key ID.

### 2. Offboarding: revoke all keys of a user

As the administrator, revoke all keys of the test user:

```bash
curl -s -X POST https://<maas-host>/maas-api/v1/api-keys/bulk-revoke \
  -H "Authorization: Bearer $(oc whoami -t)" -H 'Content-Type: application/json' \
  -d '{"username":"<user>"}'
```

Expected: every key of the user has `status` `revoked`; `maas-api-events.csv` has one
`Bulk revoked API keys` event with the count. Bulk revocation logs no per-key event, so
`revokedAt` of these keys reads "bulk revoke or before the events start". **To test.**

### 3. Administrative change

As the administrator, change a token limit of a subscription (in Git with GitOps, or for the test
directly):

```bash
oc patch maassubscription team-a -n models-as-a-service --type json \
  -p '[{"op":"replace","path":"/spec/modelRefs/0/tokenRateLimits/0/limit","value":400000}]'
```

Then read the change trail:

```bash
# with stage 06 forwarding (durable)
scripts/audit-evidence.py --days 1 --audit-from loki --events-from loki --out local/audit-evidence
# standalone control plane, without forwarding (recent hours only; streams every audit file
# of every control plane node, which takes several minutes)
scripts/audit-evidence.py --days 1 --audit-from node-logs --out local/audit-evidence
# hosted control planes, without forwarding: read the audit sidecars on the management cluster
scripts/audit-evidence.py --days 1 --audit-from hcp --mgmt-kubeconfig <mgmt-kubeconfig> \
  --hcp-namespace <hosted-control-plane-namespace> --out local/audit-evidence
```

Expected: `api-audit-changes.csv` has a `patch` on `maassubscriptions` `team-a` with the
administrator's user name, the time and response code 200. `has_request_body` is `yes` only with
the `WriteRequestBodies` audit profile. `config/objects.csv` shows the new generation and the
time of the last write. Reset the limit afterwards. **To test** with `loki` and `hcp`; verified
with `node-logs` on the development cluster (a `patch` of an LLMInferenceService by a cluster
administrator, followed by the controller updates, which the filter drops).

### 4. Usage attribution

Expected: `usage-by-user.csv` has a row per user, subscription and model with the requests and
prompt, completion and total tokens of the period, matching the MaaS usage dashboards.

### 5. Export

Expected: the output directory holds CSV files and `summary.md` that can be handed to an auditor,
and with the SIEM overlay the same records arrive in the SIEM. **To test** (SIEM integration is
environment-specific).

## Known gaps in OpenShift AI 3.5

| Gap | Effect | Mitigation |
| --- | --- | --- |
| No revocation time or revoking user in the key store | revocation time only from the maas-api event | forward the maas-api events (stage 06) |
| maas-api hashes user names per process | events do not name the user; the key ID links them to the owner | join with the key store (script `key-trail.csv`) |
| Bulk revocation logs a count, not the keys | no per-key revocation time | record offboarding in the ticket; the key status is still `revoked` |
| Usage records have no key ID (`key_id` stays `-` with Connectivity Link 1.4.4) | usage per user and subscription, not per key | sufficient for per-user attribution |
| Requests rejected before authentication (for example HTTP 404 for an unknown model) carry no user | not attributed | none needed: no model was used |
| `Default` audit profile records no request bodies | who and when, not what | GitOps history, or `WriteRequestBodies` |
| Pod logs and node audit logs rotate | short history without forwarding | stage 06 audit forwarding; retention on the LokiStack |

## Data protection

The evidence contains user names, groups and usage per person. Store exports outside the
repository (for example under `local/`, which is ignored by git), limit read access to the
LokiStack tenants `audit` and `application`, and agree retention with the data protection officer.
