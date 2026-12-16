# Development cluster configuration (reference)

Configuration exported from the development cluster that the stages in `manifests/` are built
and tested on. It shows what a working installation looks like. It is **not** a set of stage
manifests: do not apply it as is.

Exported on 9 December 2026 (MaaS platform objects added on 10 December) with [`hack/export-dev-cluster.sh`](../../hack/export-dev-cluster.sh)
(read-only `oc get`). Run the script again to refresh the files, then review the diff.

## Development cluster

| Item | Value |
| --- | --- |
| Platform | OpenShift 4.22.24 on AWS, connected (not air-gapped) |
| GPU node | 1 node with 4x NVIDIA L40S (46 GB, PCIe), tainted `nvidia.com/gpu:NoSchedule` |
| Domains | replaced with `example.com` and `apps.example.com` in the exported files |

Differences from the target environment: the cluster is connected (no mirror, no
ImageDigestMirrorSet), has no H200 GPUs and no Active Directory, and runs Dev Spaces on x86_64.

## Content

| Path | Objects |
| --- | --- |
| `operators/` | Namespace, OperatorGroup and Subscription per operator (OpenTelemetry, Loki and Tempo added on 10 December) |
| `gpu/` | NodeFeatureDiscovery instance, NVIDIA ClusterPolicy |
| `storage/` | OpenShift Data Foundation StorageCluster (Ceph RBD, CephFS, Multicloud Object Gateway for S3) |
| `devspaces/` | CheCluster |
| `identity/` | Red Hat build of Keycloak instance and realm; OAuth with the Keycloak and htpasswd identity providers; groups (stand-in for LDAP and group sync) |
| `rhoai/` | DSCInitialization, DataScienceCluster, dashboard configuration (`modelAsService: true`), dashboard access (`Auth`) |
| `monitoring/` | `cluster-monitoring-config` with user workload monitoring enabled; ObjectBucketClaim and LokiStack `usage` for MaaS usage logging (`usage-logging.yaml`); trace writer RBAC workaround (`tracing.yaml`) |
| `maas/kuadrant.yaml` | Kuadrant instance, Authorino with the TLS listener, the annotated Authorino Service |
| `maas/gateway.yaml` | GatewayClass `openshift-default`, gateway proxy resource options, Gateway `maas-default-gateway` |
| `maas/postgres.yaml` | PostgreSQL 16 for the MaaS API key store (PVC, Service, Deployment; the Secrets are not exported) |
| `maas/operator-created.yaml` | Objects the OpenShift AI operator created, for comparison: MaaS Config, MaasTenantConfig, AITenant, the default data science Gateway |
| `benchmarks/` | ObjectBucketClaim for the tokenizer bucket of the benchmarks; NetworkPolicy that let Eval Hub reach the MaaS PostgreSQL (no longer used since the switch to SQLite) |

Which stage manifests from `manifests/` are applied on this cluster, and how the live objects
differ from them, is listed in [`applied-manifests.md`](applied-manifests.md).

## How the files are cleaned

- `status`, server-generated metadata, and OLM, SCC and pod-security labels and annotations are
  removed.
- OperatorGroups get the namespace name instead of the generated name.
- Cluster domains become `example.com`, private IPv4 addresses become `192.0.2.10`, email
  domains become `example.com`.
- Passwords, client secrets and tokens become `CHANGE-ME-...`. Secrets are not exported.

Not exported:

- **Dependency subscriptions:** OLM creates these itself, for example Authorino, Limitador and
  DNS for Connectivity Link, the ODF component operators, and the DevWorkspace operator.
- **Default instances an operator creates on its own:** CertManager `cluster`, ArgoCD
  `openshift-gitops`, DevWorkspaceOperatorConfig.
- **The MachineSet that sets the GPU taint,** because it holds AWS-specific IDs.

## Observations for the stages

- **Pinned operators.** OpenShift AI (`stable-3.5`, `rhods-operator.3.5.2`) and Connectivity Link
  (`stable-1.4`, `rhcl-operator.v1.4.4`) use `installPlanApproval: Manual` with `startingCSV`.
  Stage 00 should do the same, so that versions match the mirrored catalog.
- **Enabling MaaS.** In OpenShift AI 3.5.2, MaaS is enabled with
  `spec.components.aigateway.modelsAsAService.managementState: Managed`. The older field
  `kserve.modelsAsService` stays `Removed`.
- **The Gateway comes first.** With MaaS enabled, the operator creates the MaaS `Config`, a
  `MaasTenantConfig` in `models-as-a-service` and an `AITenant` in `ai-tenants`. All of them
  reference the Gateway `openshift-ingress/maas-default-gateway`, which the administrator must
  create. Until it exists, `ModelsAsAServiceReady` is `False` with "gateway
  openshift-ingress/maas-default-gateway not found". Observed on the development cluster.
- **The default Gateway is not for models.** The `data-science-gateway` created by the operator
  only admits routes from `openshift-ingress` and `redhat-ods-applications`. Models use
  `maas-default-gateway`.
- **MaaS usage logging.** It is off by default (`Config.spec.usageLogging: false`).
- **Leader Worker Set.** The operator is installed but has no `LeaderWorkerSetOperator` instance,
  so the LeaderWorkerSet API is not available. Only multi-node deployments need it.
- **Identity on the development cluster.** It has no directory, so it does not use LDAP. Test
  users log in through htpasswd (see below); the cluster administrator uses Keycloak over OpenID
  Connect. The realm
  allows any redirect URI and direct access grants, which is acceptable only for a development
  cluster. The Keycloak groups are not synchronised to OpenShift groups.
- **User workload monitoring.** Enabled with `cluster-monitoring-config`
  (`enableUserWorkload: true`). The OpenShift AI monitoring stack below does not depend on it.

## Installing the MaaS platform on the development cluster

On 10 December 2026 the MaaS platform was installed by following Phases 2 to 4 of the community
guide [rhoai-maas-guide](https://github.com/rh-aiservices-bu/rhoai-maas-guide) (commit
`d2e6c3b`), with these deviations and observations:

- **Skipped:** Phase 1, because its Subscriptions use the unpinned channels `stable`
  (Connectivity Link) and `stable-3.x` (OpenShift AI). Also skipped: the guide's
  DataScienceCluster, which enables components outside this repository's scope, and its GPU
  HardwareProfile.
- **Authorino serving certificate.** The guide creates the Authorino Service with the
  `service.beta.openshift.io/serving-cert-secret-name` annotation before the Kuadrant
  instance. With Connectivity Link 1.4.4, the Authorino operator then took over the Service and
  removed the annotation, so `authorino-server-cert` was never created. Annotating the Service
  after Kuadrant was `Ready` worked, and the annotation persisted.
- **Authorino CA environment.** `SSL_CERT_FILE` and `REQUESTS_CA_BUNDLE` are set on the
  `authorino` Deployment with `oc set env`. That Deployment is operator-managed and not
  exported. The values persisted after the operator reconciled. To test: they survive an
  operator upgrade.
- **DNS.** On AWS, OpenShift created a DNSRecord for the Gateway listener hostname
  (`maas.apps.<domain>`) pointing at the cloud load balancer. Without a cloud load balancer,
  the Gateway needs MetalLB and a DNS record or passthrough Route instead.
- **Database secret in two namespaces.** In OpenShift AI 3.5, `maas-api` runs in
  `redhat-ai-gateway-infra` and reads `maas-db-config` there. Its connection URL must use the
  fully qualified Service name `postgres.redhat-ods-applications.svc`.
- **Route label.** The Gateway admits routes only from namespaces labelled
  `maas.opendatahub.io/gateway-access: "true"`. The operator sets the label on
  `redhat-ai-gateway-infra`, and `manifests/04-models` sets it on the model namespace.
- **Result.** `ModelsAsAServiceReady=True`. `/maas-api/health` returns
  `{"status":"healthy"}` over the ingress certificate, and `/v1/models` without an API key
  returns HTTP 401.

## Deploying the Gemma model on the development cluster

On 10 December 2026 `manifests/04-models/l40s/gemma-4-31b` was applied unchanged; the results
are in [the stage 04 README](../../manifests/04-models/README.md#observed-on-the-development-cluster).
For the test, a temporary MaaS authorization policy and subscription for all authenticated users
were created by hand (not exported, not part of this repository). They were removed on
11 December 2026, after stage 05 was applied.

The MaaS API key cleanup CronJob in `redhat-ai-gateway-infra` failed its first run, which
started before `maas-api` was ready. The next scheduled run succeeded. No action is needed.

## Enabling MaaS monitoring on the development cluster

On 10 December 2026 the OpenShift AI and MaaS monitoring was enabled in three steps: metrics
(this section), then usage logging and tracing (next sections).

1. **Red Hat build of OpenTelemetry operator** (`operators/opentelemetry.yaml`), pinned like the
   other operators. The OpenShift AI monitoring controller requires it as soon as metrics or
   traces are set, in addition to the Cluster Observability Operator. The Tempo operator is only
   required for traces. Source: `red-hat-data-services/rhods-operator`, tag `rhoai-3.5.2`,
   `internal/controller/services/monitoring/monitoring_controller_support.go`
   (`checkMonitoringPreconditions`).
2. **DSCInitialization metrics** (`rhoai/dscinitialization.yaml`): `replicas: 1`, storage `5Gi`,
   retention `90d` (the operator defaults). The operator then creates a MonitoringStack, a
   ThanosQuerier, Perses with data sources, and an OpenTelemetry collector in
   `redhat-ods-monitoring`. The collector scrapes every ServiceMonitor and PodMonitor labelled
   `monitoring.opendatahub.io/scrape: "true"`: Limitador, the MaaS gateway, `maas-api`, and the
   vLLM and scheduler pods of each model.
3. **MaaS gateway telemetry** (`maas/operator-created.yaml`, `MaasTenantConfig default-tenant`):
   `spec.telemetry.enabled: true`. The CRD shows `true` as default, but with `telemetry` unset
   the controller treats it as off. Source: `red-hat-data-services/models-as-a-service`, branch
   `rhoai-3.5`, `maas-controller/pkg/platform/tenantreconcile/postrender.go`
   (`isTelemetryEnabled`). The controller then creates the Kuadrant TelemetryPolicy
   `maas-telemetry` and the Istio Telemetry `latency-per-subscription` in `openshift-ingress`.

Result:

- The Limitador metrics `authorized_calls` and `authorized_hits` (tokens) carry the labels
  `subscription`, `model`, `organization_id` and `cost_center` for requests made after telemetry
  was enabled. Older counts stay in a series without these labels. The MaaS usage dashboard
  (`dashboard-3-maas-usage-admin`) reads these metrics from the OpenShift AI Thanos querier.
- A streamed request with `stream_options.include_usage` returns the token usage in its final
  chunk.
- Per-user metrics: `spec.telemetry.metrics.captureUser: true` was set later the same day. The
  Limitador metrics then also carry a `user` label. The CRD warns about data protection
  implications: decide this per environment.
- To test: the Istio request duration metric shows `subscription="unknown"` for all requests,
  although the gateway AuthPolicy injects `X-MaaS-Subscription`. Expected: the subscription
  name.

## Enabling MaaS usage logging on the development cluster

1. **Loki operator** (`operators/loki.yaml`), channel `stable-6.6`, pinned.
2. **Object storage:** an ObjectBucketClaim `loki-usage` on the OpenShift Data Foundation
   Multicloud Object Gateway (`monitoring/usage-logging.yaml`). The LokiStack Secret
   `loki-usage-s3` (keys `bucketnames`, `endpoint`, `access_key_id`, `access_key_secret`) was
   built from the claim's ConfigMap and Secret and is not exported. The endpoint is
   `https://s3.openshift-storage.svc:443`, so the LokiStack trusts the service CA through the
   ConfigMap `openshift-service-ca.crt` (`spec.storage.tls.caName`).
3. **LokiStack `usage`** in `redhat-ods-monitoring` (the MaaS monitoring namespace, from the
   `maas-parameters` ConfigMap), size `1x.pico`, tenant mode `openshift-logging`, with OTLP
   stream labels `service.name`, `subscription`, `model`, `response_type` and
   `kubernetes_namespace_name`. Ready after about 4 minutes.
4. **MaaS `Config default`:** `spec.usageLogging: true`. The controller then created the
   EnvoyFilter `maas-model-access-logs`, the OpenTelemetry collector `usage-logs`, the tenancy
   proxy and the Perses dashboards `dashboard-4-maas-usage-logs-admin` and
   `dashboard-5-maas-usage-logs`.

Result: every inference request produces one record in the LokiStack (`application` tenant),
with `user_id`, `groups`, `subscription`, `model`, `response_code` and the prompt, completion
and total tokens, including streamed requests with `include_usage`. No prompt content.

To test: `key_id` and `key_name` are `-` for requests made with an API key. The access log
reads them from the wasm filter state (`wasm.kuadrant.auth.identity.keyId`), which stays empty
with Connectivity Link 1.4.4, although the gateway AuthPolicy exposes `keyId` and `keyName`.
Expected: the API key ID and name. Source: `red-hat-data-services/models-as-a-service`, branch
`rhoai-3.5`, `deployment/components/observability/usage-logs/envoy-otel-access-log.yaml`.

## Enabling tracing on the development cluster

1. **Tempo operator** (`operators/tempo.yaml`), channel `stable`, pinned.
2. **DSCInitialization traces:** `sampleRatio: "0.1"`, `storage.backend: pv`, retention `2160h`
   (the operator defaults). The operator creates a TempoMonolithic with OpenShift multitenancy
   (tenant `redhat-ods-monitoring`) on a 10Gi volume, adds a traces pipeline from its
   OpenTelemetry collector to Tempo, and creates an `Instrumentation`.
3. **Write access for the collector (workaround):** the collector authenticates to the Tempo
   gateway with its ServiceAccount token, but OpenShift AI 3.5.2 does not grant that account
   write access to the tenant. Every export failed with `PermissionDenied: forbidden` until the
   ClusterRole and ClusterRoleBinding in `monitoring/tracing.yaml` were added (`create` on
   `tempo.grafana.com`, resource `redhat-ods-monitoring`, name `traces`).
4. **Tracing per model:** KServe injects tracing into vLLM and the llm-d scheduler only when the
   LLMInferenceService has `spec.tracing`. Its default endpoint `http://otel-collector:4317`
   does not exist; the OpenShift AI collector Service is
   `data-science-collector-collector.redhat-ods-monitoring.svc.cluster.local:4317`. See the
   optional tracing section in [the stage 04 README](../../manifests/04-models/README.md).
   Source: `red-hat-data-services/kserve`, branch `rhoai-3.5`,
   `pkg/apis/serving/v1alpha2/llm_inference_service_types.go` (`TracingSpec`) and
   `pkg/controller/v1alpha2/llmisvc/tracing.go`.

Result: Tempo receives traces from the services `inference-scheduler` (root span
`gateway.request`) and `inference-server-decode` (vLLM).

Observations:

- The `Instrumentation` created by the operator points to `data-science-collector:4317`, a
  Service that does not exist. Workloads that rely on automatic instrumentation would not
  deliver traces. The model tracing above does not use it.
- Changing `spec.tracing` rolls the model pods. With all GPUs in use and two replicas, the
  rolling update stalls: `maxUnavailable` of 25% rounds down to 0, and the new pod waits for
  GPUs. On the development cluster the model was scaled to one replica, changed, and scaled
  back to two; one replica served throughout.

## Setting up user access on the development cluster

The target environment uses LDAP with group sync (stage 02). The development cluster has no
directory, so on 11 December 2026 user access was set up with an htpasswd identity provider as a
stand-in:

1. **htpasswd Secret:** five test users (`maas-admin`, `user-a1`, `user-a2`, `user-b1`, and
   `user-c1` in no group) with bcrypt hashes, stored as Secret `htpasswd-users` (key `htpasswd`)
   in `openshift-config`. The passwords are not part of this repository.
2. **Identity provider:** appended to the existing Keycloak provider (`identity/oauth.yaml`),
   once, so that Keycloak stays in place:

   ```bash
   oc patch oauth cluster --type json -p '[{"op":"add","path":"/spec/identityProviders/-",
     "value":{"name":"htpasswd","mappingMethod":"claim","type":"HTPasswd",
     "htpasswd":{"fileData":{"name":"htpasswd-users"}}}}]'
   ```

   The OAuth server pods were replaced in about one minute. With `mappingMethod: claim`, user
   names must be unique across both providers.
3. **Groups by hand** instead of group sync (`identity/groups.yaml`), with the placeholder names
   of stages 02 and 05. The Keycloak user `admin` is also in `admins`, so that the cluster
   administrator keeps model access.
4. **Stage 02 `auth/`** and **stage 05 `l40s/`** applied unchanged. The results are in the READMEs
   of [stage 02](../../manifests/02-identity/README.md#observed-on-the-development-cluster) and
   [stage 05](../../manifests/05-subscriptions/README.md#observed-on-the-development-cluster).

Each test user logged in with `oc` and showed the expected groups.

## Running the scaling benchmarks on the development cluster

On 16 December 2026, stages 07 and 08 were applied for the scaling use case:

1. **Eval Hub database:** role and database `evalhub` in the MaaS PostgreSQL
   (`redhat-ods-applications`, PostgreSQL 16, no TLS, so `sslmode=disable` in the Secret
   `evalhub-db`). The namespace has a NetworkPolicy that blocks other namespaces, and the Eval
   Hub server failed its readiness check with a database dial timeout until
   `benchmarks/evalhub-db-networkpolicy.yaml` was added.
2. **Stage 08** applied as described in its README: namespace, Eval Hub, tokenizer copy, the
   GuideLLM provider registered through the API, a MaaS API key of `maas-admin` (subscription
   `admins`) in the Secret `maas-api-key`.
3. **Stage 07:** the scheduler configuration was switched between `random` and `intelligent`
   with the overlays while no benchmark ran. `intelligent` is applied again.
4. **Benchmarks:** the plain GuideLLM Job and Eval Hub jobs, about 80 minutes of load in
   total.
5. **Simplified procedure, later the same day:** Eval Hub switched to SQLite (the `evalhub`
   database, its role and the NetworkPolicy stay in place but are unused), the tokenizer moved
   to an S3 bucket from `benchmarks/test-data-objectbucketclaim.yaml`, the provider was
   registered again, and two short jobs ran with thinking on. The report script
   `scripts/benchmarks/evalhub-report.py` produced the table in the stage 08 README. The results are in the READMEs of
   [stage 07](../../manifests/07-llmd-scaling/README.md#results-on-the-development-cluster) and
   [stage 08](../../manifests/08-evalhub/README.md#results-on-the-development-cluster).
