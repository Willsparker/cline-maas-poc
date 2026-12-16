# CLAUDE.md

Guidance for Claude Code and for people working in this repository.

## What this repository is

A generic, reusable reference implementation: **Red Hat OpenShift AI 3.5 Models as a Service
(MaaS) on an air-gapped OpenShift cluster**. It contains prerequisite checks, GitOps-ready
manifests in apply order, client configuration samples, runbooks per acceptance criterion and
sample code. Platform owners of the target cluster apply the content; contributors usually
have **no access to the target cluster** and test on their own development clusters.

**The repository is public.** Read the next section before you write anything.

## Rule zero: nothing customer-specific

Never commit, and never put in a commit message, branch name, issue or pull request:

- names, abbreviations, sector or parent organisation of any customer;
- names or email addresses of people (customer or Red Hat);
- customer hostnames, domains, IP ranges, registry URLs, AD group names, namespaces, site,
  room or meeting details;
- links to or IDs of internal documents (Google Docs or Drive), and any internal Red Hat
  reference: Jira keys, Slack, internal docs, statements about future product releases or
  plans, special support arrangements;
- a description of a specific customer environment. Third-party products may appear only as
  optional, generic examples, never as "the target environment".

Every environment value is a parameter with a neutral placeholder (see Conventions).
Customer-specific values go in `local/`, which is gitignored. **When unsure whether something
is customer-specific, leave it out and ask.**

Enforcement:

- Run `./hack/install-git-hooks.sh` once per clone. The `pre-commit` and `commit-msg` hooks
  block commits whose added lines, file names or message match the denylist in
  `.git/info/customer-denylist`.
- The denylist is never tracked. Get it from the project lead through an internal channel.
  Without it, the hooks block every commit.
- Never bypass the hooks (`--no-verify`). They do not check branch names, issue or PR text:
  check those yourself.
- Findings, progress and decisions are tracked in internal Red Hat documents (ask the project
  lead). New findings go there, not into this repository, and their content is never copied
  here verbatim.

## Quick start

```bash
git clone https://github.com/mamurak/cline-maas-poc.git
cd cline-maas-poc
./hack/install-git-hooks.sh
# place the denylist at .git/info/customer-denylist, then re-run the script to confirm
```

Useful tools: `oc` 4.22 (includes `oc kustomize`), `python3`, `podman` (optional, for parsing
the PowerShell samples in a container), `terraform`, `ansible-lint`.

## Layout

| Path | Content | Status |
| --- | --- | --- |
| `manifests/<NN>-<stage>/` | Kustomize directories, numbered in apply order (00 operators to 09 guardrails) | `04-models`, `05-subscriptions`, `07-llmd-scaling`, `08-evalhub` and `09-guardrails` drafted, `02-identity` and `03-gateway-maas` partly, others planned |
| `samples/code-transformation/` | Synthetic legacy scripts (PowerShell, netsh, Bash) for the code transformation use case, with briefs and review criteria; Cline results for PS-1, SH-2, SH-3 in `transformed/` | drafted, 3 of 10 transformed |
| `samples/network-troubleshooting/` | Synthetic network log generator, HEC loader Job and troubleshooting scenarios with answer key | drafted |
| `dev/` | Test fixtures for development clusters only, not applied to the target (`dev/splunk/`: Splunk with the MCP Server app) | tested on dev cluster |
| `reference/dev-cluster/` | Cleaned export of the development cluster configuration, for reference only (not applied) | exported 9 Dec |
| `hack/` | Repository tooling (git hooks and installer, read-only dev cluster export) | done |
| `scripts/` | Read-only prerequisite checks (planned); usage export and showback in `showback/`; benchmark report in `benchmarks/` | showback drafted, export and benchmark report tested on dev cluster |
| `clients/` | Cline provider settings and MCP server configuration samples | planned |
| `docs/acceptance/` | Runbook and test procedure per acceptance criterion | auditability drafted, others planned |
| `local/` | Customer-specific values and notes (gitignored, never committed) | |

The root `README.md` lists every stage and its status.

## Baseline versions

| Component | Version |
| --- | --- |
| OpenShift | 4.22, hosted control planes, x86_64, air-gapped (oc-mirror v2, Quay mirror) |
| OpenShift AI | 3.5.2 (Red Hat AI Inference 3.5.0 = vLLM 0.24.0) |
| Connectivity Link | 1.4.4 (Kuadrant, Authorino, Limitador) |
| Loki Operator | stable-6.6, LokiStack size 1x.pico |
| GitOps chart | `oci://registry.redhat.io/rhai/rhai-on-openshift-chart` v3.5, `skipCrdCheck: true` |
| Eval Hub GuideLLM provider | `quay.io/evalhub/community-guidellm:v0.5.4` |
| Client | Cline (OpenAI Compatible provider) in OpenShift Dev Spaces |

## Conventions

Placeholders and neutral names:

| Item | Use |
| --- | --- |
| Model namespace | `maas-models` |
| Groups and subscriptions | `admins`, `team-a`, `team-b` (OpenShift AI administrators: `rhoai-admins`) |
| Hostnames | `maas.example.com`, `*.example.com`, `corp.example.com` |
| IP addresses | RFC 5737 only: `192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24` |
| Other values | `<s3-endpoint>`, `<bucket-name>`, `<ldap-host>` and similar |
| Secrets | never real; Secret templates with `<placeholder>` values, or `CHANGE-ME-...` in samples |

Manifests:

- Kustomize, one directory per stage, applied with `oc apply -k`. Every manifest is reviewable
  and idempotent.
- No secrets in git. Provide documented Secret templates.
- Images and ModelCars by digest (digests resolve through the mirror's ImageDigestMirrorSet).
- Comments explain why a value is set and mark anything not validated by Red Hat.

Scripts:

- Anything that talks to a cluster uses **read-only `oc` commands only** (`get`, `describe`,
  `explain`, `logs`, `adm node-logs`, `auth can-i`, `whoami`). Write them for the platform
  owners who run them.
- Read-only HTTP queries to APIs served on the cluster are allowed when they use the caller's own
  token (`oc whoami -t`) and change nothing, for example the MaaS API key search
  (`POST /maas-api/v1/api-keys/search`) or the LokiStack query API. Name every such query in the
  script header.

Documentation:

- Mark anything unverified as **"to test"**, with the expected result.
- Short, plain sentences. **No em dashes in prose.**

LLMInferenceService specifics (verified against the KServe rhoai-3.5 source):

- The preset `kserve-config-llm-template` starts vLLM; `args` of the `main` container are
  appended. Do not override `command`.
- The command line goes through `eval`: wrap JSON values in single quotes inside the argument,
  for example `--default-chat-template-kwargs='{"enable_thinking":true}'`.
- `spec.parallelism.tensor` does not request GPUs; set `nvidia.com/gpu` in `resources`.
- Do not set `image` unless needed; the operator's mirrored vLLM image is used.

## Verifying behaviour

docs.redhat.com returns 403 for automated fetches. Verify behaviour against the `rhoai-3.5`
branches of the upstream sources and name the source (repository, branch or tag, path, commit)
in your summary or pull request:

| Topic | Source |
| --- | --- |
| LLMInferenceService, presets, llm-d scheduler | `red-hat-data-services/kserve`, branch `rhoai-3.5` (OpenShift AI 3.5.2 pins commit `ca4a57f8`) |
| MaaS (MaaSModelRef, subscriptions, usage logging) | `red-hat-data-services/models-as-a-service`, branch `rhoai-3.5` |
| Operator, DSC, monitoring | `red-hat-data-services/rhods-operator`, branch `rhoai-3.5` (tag `rhoai-3.5.2`) |
| GitOps chart | `red-hat-data-services/odh-gitops`, branch `rhoai-3.5` |
| NeMo Guardrails | `red-hat-data-services/NeMo-Guardrails`, branch `rhoai-3.5` |
| LokiStack | `openshift/loki` (operator API and sizes) |
| vLLM flags and parsers | `vllm-project/vllm`, tag `v0.24.0` |

Before committing:

```bash
oc kustomize manifests/<stage>/<dir>                 # every kustomization builds
oc apply -k manifests/<stage>/<dir> --dry-run=server # only on a dev cluster where the CRDs exist
bash -n <script>.sh                                  # syntax of shell scripts
grep -rn $'\u2014' --exclude-dir=.git .              # no em dashes
```

The hooks run the denylist scan on every commit.

## Working with Claude Code in this repository

- Follow rule zero in everything you write, including commit messages and summaries meant for
  pull requests.
- Commit only when asked. Push only after the person you work with confirms.
- On clusters, run read-only commands unless the person you work with explicitly approves a
  change. Ask before anything that is hard to reverse.
- Do not copy content from internal documents into the repository. Use the information, write
  generic text, and keep internal references out.
- If a value is environment-specific, add a placeholder and document it instead of guessing.
