# OpenShift AI 3.5 Models as a Service on an air-gapped OpenShift cluster

A reference implementation for running **Models as a Service (MaaS)** with Red Hat OpenShift AI
3.5 on an air-gapped OpenShift 4.22 cluster: self-hosted large language models behind one
OpenAI-compatible endpoint, with personal API keys, access per user group, token limits and
per-user usage data, used by a coding agent (Cline) in OpenShift Dev Spaces.

The content is generic and parameterised. Platform owners review it, replace the placeholders
with their own values and apply it stage by stage. Everything is written to be reviewable,
idempotent and free of secrets.

> This is a community reference, not an official Red Hat product or a supported configuration.
> Check the support status of each capability (some are Technology Preview) in the
> OpenShift AI 3.5 documentation before you rely on it.

## What it sets up

```text
   Developers (Cline in OpenShift Dev Spaces)          Benchmarks (GuideLLM via Eval Hub)
                   |  HTTPS, personal API key                        |
                   v                                                 v
   +------------------------------------------------------------------------------+
   |  MaaS gateway: Gateway API + Red Hat Connectivity Link (Kuadrant)             |
   |  API key authentication, subscriptions per group, token limits, routing       |
   +------------------------------------------------------------------------------+
          |                       |                              |
          v                       v                              v
   Gemma 4 31B (FP8)        gpt-oss-120b              optional: NeMo Guardrails
   llm-d + vLLM             llm-d + vLLM              (topic moderation)
          |
   usage logs -> LokiStack "usage" (S3)    metrics -> user workload monitoring
   identity: OpenShift OAuth with LDAP (Active Directory) and group sync
```

- **Self-service access:** users log in with their directory account and create, list and revoke
  their own API keys in the OpenShift AI dashboard. API keys are stored in PostgreSQL.
- **Subscriptions and token limits:** access per user group, with token limits per subscription
  and model (for example per minute and per day).
- **Models:** ModelCar images served by vLLM with llm-d intelligent inference scheduling, tool
  calling enabled for agent workloads.
- **Usage attribution:** MaaS usage logging to a LokiStack for per-user records, plus
  Prometheus metrics per subscription and model; export and an example showback calculation.
- **Auditability:** API key trail per user, administrative changes from the API audit log and
  per-user usage, forwarded to the LokiStack (optionally a SIEM) and exported with a read-only script.
- **Benchmarks:** GuideLLM through Eval Hub, round-robin baseline compared with llm-d scheduling
  (TTFT, TPOT, output tokens per second, P50 and P99).
- **Client:** Cline with the OpenAI Compatible provider, and an MCP tool server over Streamable
  HTTP.
- **Optional guardrails:** a guarded model variant in MaaS, served through NeMo Guardrails with a
  topic check that keeps conversations on code transformation.

## Status

| Stage | Directory | Content | Status |
| --- | --- | --- | --- |
| Prerequisite checks | `scripts/` | Read-only `oc` checks against the prerequisites | planned |
| 00 Operators | `manifests/00-operators/` | Operator subscriptions | planned |
| 01 OpenShift AI | `manifests/01-rhoai/` | GitOps chart values, DSCInitialization, DataScienceCluster | planned |
| 02 Identity | [`manifests/02-identity/`](manifests/02-identity/) | LDAP identity provider, group sync CronJob, OpenShift AI dashboard access | dashboard access **drafted**, LDAP planned |
| 03 Gateway and MaaS | [`manifests/03-gateway-maas/`](manifests/03-gateway-maas/) | Gateway with LoadBalancer, MetalLB or Route exposure; Connectivity Link, MaaS with PostgreSQL | gateway **drafted**, Connectivity Link and MaaS planned |
| 04 Models | [`manifests/04-models/`](manifests/04-models/) | LLMInferenceService and MaaSModelRef for H200 and L40S | **drafted** |
| 05 Subscriptions | [`manifests/05-subscriptions/`](manifests/05-subscriptions/) | Access policy, subscriptions and token limits per group | **drafted** |
| 06 Usage logging | [`manifests/06-usage-logging/`](manifests/06-usage-logging/) | LokiStack and MaaS usage logging; forwarding of API key events and API audit events; console log view | audit forwarding **drafted**, console log view tested on dev cluster, LokiStack and usage logging planned |
| 07 Scaling | [`manifests/07-llmd-scaling/`](manifests/07-llmd-scaling/) | Endpoint picker configurations: random baseline and prefix-aware llm-d scheduling, with switching procedure and metrics | **drafted** |
| 08 Eval Hub | [`manifests/08-evalhub/`](manifests/08-evalhub/) | Eval Hub (SQLite) with a mirrored GuideLLM provider, tokenizer through S3, benchmark workloads, optional plain GuideLLM Job | **drafted**, tested on dev cluster |
| 09 Guardrails (optional) | [`manifests/09-guardrails/`](manifests/09-guardrails/) | Guarded model variant behind NeMo Guardrails topic moderation, next to the unguarded model | **drafted** |
| Client samples | `clients/` | Cline provider settings, MCP server configuration | planned |
| Runbooks | [`docs/acceptance/`](docs/acceptance/) | One runbook and test procedure per acceptance criterion | auditability **drafted**, others planned |
| Audit evidence export | [`scripts/audit-evidence.py`](scripts/audit-evidence.py) | Read-only export of the API key trail, key events, usage per user and admin changes | **tested on dev cluster** |
| Benchmark report | [`scripts/benchmarks/`](scripts/benchmarks/) | Read-only report for the Eval Hub GuideLLM jobs, with P50 and P99 from the vLLM metrics | **tested on dev cluster** |
| Usage export and showback | [`scripts/showback/`](scripts/showback/) | Usage export from the MaaS usage logs and example showback per cost center, user and model (price per 1,000 tokens as parameter, worked example at 1 EUR) | **drafted**, export tested on dev cluster |
| Code transformation samples | [`samples/code-transformation/`](samples/code-transformation/) | Legacy PowerShell, netsh and Bash scripts to transform; Cline results for PS-1, SH-2 and SH-3 in [`transformed/`](samples/code-transformation/transformed/) | **drafted**, 3 of 10 transformed |
| Network troubleshooting samples | [`samples/network-troubleshooting/`](samples/network-troubleshooting/) | Synthetic network logs with planted incidents for an agent to investigate through the Splunk MCP Server | **drafted** |
| Splunk for development | [`dev/splunk/`](dev/splunk/) | Standalone Splunk with the Splunk MCP Server app on a development cluster, for testing only (not a stage) | **tested on dev cluster** |
| Development cluster reference | [`reference/dev-cluster/`](reference/dev-cluster/) | Cleaned export of a working development installation, for comparison (not applied) | **exported** |

## Versions

| Component | Version |
| --- | --- |
| OpenShift Container Platform | 4.22 (hosted control planes, x86_64), air-gapped with oc-mirror v2 |
| Red Hat OpenShift AI | 3.5.2 |
| Red Hat AI Inference | 3.5.0 (vLLM 0.24.0) |
| Red Hat Connectivity Link | 1.4.4 |
| Loki Operator | stable-6.6 |
| OpenShift AI GitOps chart | `oci://registry.redhat.io/rhai/rhai-on-openshift-chart` v3.5 |
| GuideLLM provider for Eval Hub | `quay.io/evalhub/community-guidellm:v0.5.4` |

Models (Red Hat ModelCar images from `registry.redhat.io`):

| Model | Image | Accelerator |
| --- | --- | --- |
| Gemma 4 31B instruct, FP8-block | `rhai/modelcar-redhatai-gemma-4-31b-it-fp8-block:3.0` | 1x H200 |
| gpt-oss-120b | `rhai/modelcar-gpt-oss-120b-essential:3.0` | 1x H200 |
| Gemma 4 31B instruct, FP8-dynamic | `rhai/modelcar-redhatai-gemma-4-31b-it-fp8-dynamic:3.0` | 2x L40S per replica |
| gpt-oss-120b | `rhai/modelcar-gpt-oss-120b-essential:3.0` | 4x L40S |
| Granite Guardian 3.2 5B (optional) | `rhai/modelcar-granite-guardian-3-2-5b:3.0` | 1x L40S |

Optional, not validated by Red Hat: Inkling 2 Mini on 1x H200, with a self-built ModelCar and
the upstream vLLM 0.35.0 image (`docker.io/vllm/vllm-openai:v0.35.0`). See
[`manifests/04-models/README.md`](manifests/04-models/README.md#inkling-2-mini).

## Prerequisites (summary)

- OpenShift 4.22 with the images for OpenShift AI, the required operators and the model images
  mirrored, and the cluster configured to pull from the mirror.
- GPU nodes with the NVIDIA GPU Operator and Node Feature Discovery; cert-manager, Leader Worker
  Set, Connectivity Link 1.4.4, Cluster Observability, OpenTelemetry and Loki operators.
  OpenShift Service Mesh 3 available in the mirrored catalog; Service Mesh 2 not installed.
- A load balancer address for the gateway (for example MetalLB, if the platform has none), a DNS
  record and a TLS certificate for its hostname. Without a load balancer, stage 03 describes an
  alternative through the default router.
- User workload monitoring enabled.
- An LDAP directory (for example Active Directory) reachable over LDAPS, with groups for
  administrators and each consumer team.
- PostgreSQL 14 or later for the MaaS API key store and Eval Hub.
- S3-compatible object storage and block storage for the LokiStack.

The prerequisite check script (planned) verifies these with read-only commands.

## How to use it

1. Clone the repository and read the README of the stage you are about to apply.
2. Put your environment values (hostnames, groups, storage endpoints) in `local/`, which is
   ignored by git, or in your own GitOps overlay. Never commit real values or secrets.
3. Review the rendered manifests: `oc kustomize manifests/<stage>/<dir>`.
4. Apply the stages in order: `oc apply -k manifests/<stage>/<dir>`.
5. Run the checks and the test procedure for the stage, and compare with the expected results.

## Conventions

| Item | Placeholder |
| --- | --- |
| Model namespace | `maas-models` |
| Groups and subscriptions | `admins`, `team-a`, `team-b`; OpenShift AI administrators `rhoai-admins` |
| Hostnames | `maas.example.com`, `*.example.com` |
| IP addresses | RFC 5737 documentation ranges |
| Other values | `<s3-endpoint>`, `<bucket-name>` and similar |

- Scripts that inspect a cluster use read-only `oc` commands only, plus read-only API queries
  with the caller's own token (for example the MaaS API key search).
- Secrets are provided as documented templates with placeholders.
- Anything not yet verified is marked "to test".

## Known constraints

- MaaS token limits apply to Chat Completions, Completions and Embeddings requests. Streamed
  responses are counted only when the client requests usage reporting
  (`stream_options.include_usage`).
- MaaS usage logging needs a LokiStack named `usage` in the MaaS monitoring namespace, created
  before usage logging is enabled.
- The NeMo Guardrails server in OpenShift AI 3.5 rejects streamed requests that carry tools
  (HTTP 422) and reports no token usage. Demonstrate guardrails with a plain chat client.
- In Cline, set the context window and maximum output tokens manually per model, and configure
  MCP servers with `"type": "streamableHttp"` explicitly.
- The L40S model configurations are not Red Hat validated configurations.
- The MaaS key store records no revocation time; maas-api logs it, with user names hashed. Forwarding
  these events and the API audit log needs the Red Hat OpenShift Logging operator, which is not a
  MaaS prerequisite (stage 06).

## Contributing

Read [CLAUDE.md](CLAUDE.md) first; it applies to people and to Claude Code alike. In short:

- Run `./hack/install-git-hooks.sh` once per clone and add the denylist you receive from the
  project lead. The hooks block commits that contain customer-specific terms.
- Use placeholders for every environment value. Customer-specific content never enters this
  repository.
- Verify behaviour against the `rhoai-3.5` branches of the upstream sources and name them.
