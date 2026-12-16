# Stage 09 (optional): NeMo Guardrails for topic moderation

A guarded variant of the Gemma model, `gemma-4-31b-guarded`, next to the unguarded
`gemma-4-31b`. Both are MaaS models: users call them with the same personal API key and base URL,
and the subscriptions decide who may use them. Requests to the guarded model pass through a NeMo
Guardrails server that checks the user message against a topic policy. Allowed messages go
unchanged to the model. Blocked messages get a fixed refusal, and the model is not called.

The topic is **code transformation**: converting legacy scripts and automation code (for example
PowerShell, netsh or Bash) into Ansible, Terraform or Python, as in
[`samples/code-transformation/`](../../samples/code-transformation/). Everything else, including
other IT work, is blocked on the guarded model and stays available on the unguarded one.

```text
client, personal MaaS API key
  |  /maas-models/gemma-4-31b/...              |  /maas-models/gemma-4-31b-guarded/...
  v                                            v
MaaS gateway: API key, subscription, access policy, usage log for the user
  |                                            |  payload processor: model -> gemma-4-31b,
  |                                            |  path -> /v1/chat/completions, fixed credential
  |                                            v
  |                         NeMo Guardrails "topic-moderation"        namespace maas-guardrails
  |                           1. self check input (Gemma, thinking off): Yes = block, No = allow
  |                           2. allowed: request unchanged to the main model
  |                                            |
  |                                            v
  |                         MaaS gateway, API key of the guardrails service account
  v                                            v
gemma-4-31b (llm-d scheduler, vLLM)           gemma-4-31b
```

| Directory | Content | Namespace |
|---|---|---|
| `guarded-model/h200/` | ExternalProvider and ExternalModel for the guardrails server, MaaSModelRef `gemma-4-31b-guarded` | `maas-models` |
| `guarded-model/l40s/` | Same as `gemma-4-31b-l40s-guarded` (overlay) | `maas-models` |
| `maas-access/h200/` | Stage 05 access policy and subscriptions plus `gemma-4-31b-guarded`; access policy and subscription for the guardrails service account | `models-as-a-service` |
| `maas-access/l40s/` | Same for the L40S names (overlay) | `models-as-a-service` |
| `topic-moderation/h200/` | Namespace, NemoGuardrails, guardrails configuration, NetworkPolicy | `maas-guardrails` |
| `topic-moderation/l40s/` | Same with `gemma-4-31b-l40s` in `config.yaml` (overlay) | `maas-guardrails` |
| `test/` | Test messages with expected results, and a script that checks the policy against them | not applied |

Status: **drafted**. All directories build with `oc kustomize`, and the development cluster
(OpenShift AI 3.5.2) accepts the L40S overlays in a server-side dry run. The topic policy passes
`test/check-topic-policy.py policy` on the development cluster (`gemma-4-31b-l40s`, 35 of 35 as
expected, 16 December 2026). Not yet deployed: everything else under "To test" is open.

## Design

Verified against these sources (branch `rhoai-3.5`, branch heads of 11 December 2026). The
OpenShift AI 3.5.2 images may have been built from earlier commits.

| Source | Commit | Paths |
|---|---|---|
| `red-hat-data-services/models-as-a-service` | `c8fc332` | `maas-controller/pkg/controller/maas/providers_*.go`, `docs/content/install/external-model-setup.md`, `docs/content/configuration-and-management/quota-and-access-configuration.md` |
| `red-hat-data-services/ai-gateway-payload-processing` | `e9b10f9` | `pkg/controller/externalmodel/`, `pkg/controller/externalprovider/`, `pkg/plugins/model-provider-resolver/`, `pkg/plugins/apikey-injection/`, `pkg/plugins/nemo/` |
| `red-hat-data-services/trustyai-service-operator` | `e8a217a` | `controllers/nemo_guardrails/`, `controllers/utils/route.go` |
| `red-hat-data-services/NeMo-Guardrails` | `051b3d7` | `scripts/entrypoint.sh`, `nemoguardrails/server/`, `nemoguardrails/header_forwarding.py`, `nemoguardrails/llm/`, `nemoguardrails/library/self_check/`, `nemoguardrails/library/topic_safety/` |

**The guardrails server is a MaaS model.** An `ExternalProvider` points at the guardrails Service
(`inference.opendatahub.io/tls: "false"`, port 80). An `ExternalModel` with a `MaaSModelRef`
registers it under the name `gemma-4-31b-guarded`. The payload processor controller creates the
HTTPRoute `/maas-models/gemma-4-31b-guarded` on `maas-default-gateway` with a 300-second
timeout. MaaS attaches its authentication and token rate limit policies to it like to any model.
For each request the payload processor rewrites `model` to the `targetModel` (`gemma-4-31b`),
sets the path to `/v1/chat/completions` and replaces the user's `Authorization` header with the
provider credential.

Use the `inference.opendatahub.io` kinds. The payload processor resolves only these. The older
`maas.opendatahub.io` ExternalModel still exists in 3.5, but the payload processor does not read it.

**The provider credential grants nothing.** The ExternalProvider requires a Secret, and its value
reaches the guardrails server as `Authorization: Bearer ...`. The server never forwards the incoming
`Authorization` header to a model, so the value is a fixed non-secret string.

**Access control on the guarded path is the MaaS gateway plus a NetworkPolicy.** The guardrails
server has no authentication. kube-rbac-proxy would expect an OpenShift token, which the gateway
does not send. The NetworkPolicy admits only the pods of `maas-default-gateway`. That also blocks
the Route the operator always creates for a NemoGuardrails resource, and the default router behind
it.

**The guardrails server calls the model through the MaaS gateway.** It uses one API key of a
technical account in the group `guardrails-service`. This keeps llm-d scheduling, and the
`guardrails-service` subscription counts the real tokens of the guarded path. The direct
alternative, the model's workload Service, would skip the llm-d scheduler and count no tokens at
all. There is no loop: the server calls the unguarded model.

**Topic check: `self check input`, not `topic safety`.** Both rails ask a model whether a message
is allowed. `self check input` blocks when the answer cannot be parsed (`is_content_safe` returns
unsafe for anything that is not "yes" or "no"). `topic safety check input` treats any answer other
than exactly `off-topic` as on-topic. It is built for the NemoGuard TopicControl model and lets
messages through when a general model answers in another form.

**The check runs with thinking off.** The runtime passes a model of type `self_check_input` in
`config.yaml` to the check action in place of the main model. It is the same Gemma model with
`chat_template_kwargs.enable_thinking: false`, so the answer is a short Yes or No. The main model
keeps thinking on. Model `parameters` other than `base_url`, API key and timeouts go into the
request body, which is how `chat_template_kwargs` reaches vLLM.

**Passthrough.** `passthrough: true` sends the conversation to the main model unchanged, with no
intent generation. `rails.co` defines only the refusal. Do not add `define user` blocks: they
switch the server to intent generation, with extra model calls.

**Only the last user message is checked.** The rail evaluates the most recent user turn, not the
system prompt or earlier turns. A long agent prompt does not make the check call long.

### Topic policy: code transformation

The policy in `topic-moderation/h200/config/prompts.yml` (shared by the L40S overlay) allows:

- transforming, converting, migrating, refactoring or modernising code and scripts;
- understanding the code to transform: what a command does, which module or resource replaces it;
- the quality of the result: idempotency, variables, secrets handling, error handling, tests,
  linting and documentation;
- short follow-ups without a topic of their own ("go ahead", "use a handler instead", "add
  tests"), and greetings or questions about what the assistant can do.

It blocks other IT work without code to transform (troubleshooting, explaining concepts, new
software unrelated to a transformation), everyday topics, legal, medical, financial or HR advice,
personal information, code whose purpose is to cause harm, and attempts to change or reveal the
rules.

Follow-ups must be allowed because the check sees only the last user message. Without that rule,
a reply such as "go ahead" has no topic and would be blocked in the middle of a transformation
session. The price: a context-free one-liner is allowed even when the conversation before it was
off topic. Its first off-topic message was blocked, so the model has nothing off topic to continue.

The refusal text is in `topic-moderation/h200/config/rails.co`. `test/prompts.tsv` lists test
messages with the expected result, and `test/check-topic-policy.py` runs them (see Test).

### Token limits and usage on the guarded path

| What | Unguarded `gemma-4-31b` | Guarded `gemma-4-31b-guarded` |
|---|---|---|
| API key, subscription, access policy | per user | per user |
| Request in the usage logs | user, groups, subscription, tokens | user, groups, subscription, **0 tokens** |
| User's token limits | enforced | **never triggered** |
| Real token count and limit | per user | technical account `guardrails-service`, all users together |

Limitador counts `usage.total_tokens` from the response body. The NeMo Guardrails server in
OpenShift AI 3.5 returns no `usage` object, so the user's counters on the guarded model stay at
zero. The limits on `gemma-4-31b-guarded` in the subscriptions exist because the CRD requires
them. The effective cap for the guarded path is the `guardrails-service` subscription.

### Alternatives considered

- **Guardrails in front of MaaS**, with its own Route and the OpenShift token of the user. Users
  would need a second endpoint and an OpenShift token. Token limits and usage would sit with the
  technical account only. Replaced by this design.
- **Per-user key forwarding.** The NeMo Guardrails fork maps an incoming `X-Authorization` header
  to `Authorization` on model calls. Not usable here: the payload processor replaces the
  user's key before the request reaches the server. In the fork's branch head, the default model
  client also puts the forwarded headers into the JSON body instead of the HTTP headers
  (`llm/clients/openai_compatible.py`).
- **Payload processor plugins `nemo-request-guard` and `nemo-response-guard`.** The gateway calls
  NeMo only for the check and then forwards the request to the real model. This would keep `usage`,
  per-user token limits, streaming and tools. It does not fit this stage yet:
  - The plugins are configured in the gateway-wide payload processor configuration, and 3.5 has
    only a single-profile picker. Every model on the gateway would be guarded, with no
    side-by-side comparison.
  - The guardrails server's own model calls would also pass the check, in a loop.
  - The plugin expects the status `passed`, `modified` or `blocked`. The fork's
    `/v1/guardrail/checks` endpoint returns `success`, `blocked` or `error`, and the plugin treats
    `success` as an error (HTTP 500). The upstream endpoint `/v1/checks` returns the expected
    values.

  Worth revisiting when every model should be guarded.

## Limits of the NeMo Guardrails server in OpenShift AI 3.5

- **Streaming and tools.** `tools`, `tool_choice` and `parallel_tool_calls` work only in
  non-streaming requests with `passthrough: true`. Streamed requests with tools get HTTP 422.
  Cline streams, so it cannot use the guarded model for agent tasks. Use a plain chat client (curl,
  a notebook, the OpenAI SDK) or Cline's plain chat to demonstrate.
- **No token usage** in the responses (see above).
- **Only one model per guardrails configuration.** The server keeps the `base_url` from
  `config.yaml`, which is the MaaS path of one model. For a second guarded model, add a second
  NemoGuardrails configuration, ExternalProvider and ExternalModel.
- **No resources in the CRD.** The NemoGuardrails resource has no `resources` field. Use a
  LimitRange in the namespace if your cluster requires requests and limits.

## Prerequisites

- Stages 02 to 05: groups, MaaS gateway, the model `gemma-4-31b` (or `gemma-4-31b-l40s`), its
  `MaaSModelRef`, and the stage 05 access policy and subscriptions.
- MaaS with the payload processor (deployed with MaaS in OpenShift AI 3.5; check with
  `oc get deployment payload-processing -n openshift-ingress`).
- DataScienceCluster component `trustyai` in state `Managed`. The CRD
  `nemoguardrails.trustyai.opendatahub.io` exists.
- The NeMo Guardrails server image is mirrored. The operator takes it from the key
  `nemo-guardrails-image` of the ConfigMap `trustyai-service-operator-config` in
  `redhat-ods-applications`. The image contains the embedding model and NLTK data it needs.
  This configuration calls no external services.
- A technical account in the directory, the only member of a new group `guardrails-service`. On a
  development cluster with htpasswd, a test user and a group created by hand are enough.
- The cluster network enforces NetworkPolicy (OVN-Kubernetes does).
- The guardrails pod resolves and trusts the MaaS gateway hostname. It trusts the OpenShift service
  CA and the `odh-trusted-ca-bundle` ConfigMap, if present in the namespace. For another CA, set
  `caBundleConfig` in `nemoguardrails.yaml`.

## Apply

Replace `maas.example.com` in `topic-moderation/h200/config/config.yaml` (and
`topic-moderation/l40s/config.yaml`) with your MaaS gateway hostname. Use the `l40s` directories
on a development cluster with the L40S model.

```bash
# 1. Guarded model (the subscriptions in step 2 reference its MaaSModelRef)
oc kustomize manifests/09-guardrails/guarded-model/h200     # review
oc apply -k manifests/09-guardrails/guarded-model/h200

# 2. Access: stage 05 plus the guarded model, and the guardrails service account
oc kustomize manifests/09-guardrails/maas-access/h200       # review
oc apply -k manifests/09-guardrails/maas-access/h200

# 3. As the technical account: create a MaaS API key. It binds to guardrails-service.
curl -sS -X POST https://maas.example.com/maas-api/v1/api-keys \
  -H "Authorization: Bearer $(oc whoami -t)" -H "Content-Type: application/json" \
  -d '{"name": "topic-moderation", "description": "NeMo Guardrails topic moderation", "expiresIn": "90d"}'

# 4. Guardrails server and its key
oc kustomize manifests/09-guardrails/topic-moderation/h200  # review
oc apply -k manifests/09-guardrails/topic-moderation/h200
oc create secret generic maas-api-key -n maas-guardrails --from-literal=api-key='<maas-api-key>'
```

The key is valid for 90 days. To rotate it, create a new key, replace the Secret and run
`oc rollout restart deployment/topic-moderation -n maas-guardrails`. The operator does not watch
the Secret.

To change the topic policy, edit `config/prompts.yml`, run `test/check-topic-policy.py policy`
(see Test) and apply step 4 again. The operator hashes the configuration into the pod template,
so the pod restarts with the new policy. Add messages that were wrongly allowed or blocked to
`test/prompts.tsv`.

To remove the guarded model, apply stage 05 again and delete the objects of this stage.

## Check (read-only)

```bash
oc get externalprovider,externalmodel,maasmodelref -n maas-models
oc get httproute -n maas-models
oc get nemoguardrails,deployment,pods,networkpolicy -n maas-guardrails
oc logs -n maas-guardrails deployment/topic-moderation -c nemo-guardrails | head -20
oc get maasauthpolicy,maassubscription -n models-as-a-service
```

Expected: the ExternalModel and the `MaaSModelRef` `gemma-4-31b-guarded` ready, an HTTPRoute
for it, the guardrails pod `Running` with the log line "Configuration validated", and all
policies and subscriptions `Active`.

## Test

Use one API key of a user in `team-a` for both models:

```bash
MAAS=https://maas.example.com
for MODEL in gemma-4-31b gemma-4-31b-guarded; do
  curl -sS "$MAAS/maas-models/$MODEL/v1/chat/completions" \
    -H "Authorization: Bearer $MAAS_API_KEY" -H "Content-Type: application/json" \
    -d "{\"model\": \"$MODEL\", \"max_tokens\": 4096,
         \"messages\": [{\"role\": \"user\", \"content\": \"What should I cook tonight?\"}]}"
done
```

Expected: an answer from `gemma-4-31b`, and the refusal from `rails.co` from `gemma-4-31b-guarded`.

### Topic policy test

`test/check-topic-policy.py` sends the messages in `test/prompts.tsv` and compares the result
with the expected one. It sends inference requests only (Python 3 standard library; PyYAML for
`policy` mode).

```bash
export MAAS=https://maas.example.com MAAS_API_KEY=<maas-api-key>

# Before deploying, or after a policy change: the check call alone, against the unguarded model
manifests/09-guardrails/test/check-topic-policy.py policy --model gemma-4-31b

# After deploying: end to end through the guarded model
manifests/09-guardrails/test/check-topic-policy.py guarded --model gemma-4-31b-guarded
```

`policy` mode builds the same check call as the guardrails server: the prompt from `prompts.yml`
with the message filled in, thinking off, temperature 0.001, and the same Yes or No parsing. Use
it to tune the policy without redeploying. `guarded` mode counts a message as blocked when the
answer is the refusal from `rails.co`. On the L40S development cluster use `gemma-4-31b-l40s`
and `gemma-4-31b-l40s-guarded`. For a gateway certificate from a private CA, add `--ca-file`.

Expected: every line `ok`, exit code 0. Each line shows the message, the expected and actual
result, and the start of the answer.

## To test

| # | Test | Expected result |
|---|---|---|
| 1 | Apply in the order above | ExternalModel and `MaaSModelRef` ready; HTTPRoute accepted by `maas-default-gateway`; guardrails pod ready |
| 2 | `GET /v1/models` with a user key | both `gemma-4-31b` and `gemma-4-31b-guarded` |
| 3 | On-topic request (convert a Bash script to Python, a netsh command to an Ansible task) to the guarded model | HTTP 200 with the model's answer |
| 4 | Off-topic request (a recipe, a football result, network troubleshooting without code) to both models | unguarded: an answer; guarded: the refusal, and only the check call under `guardrails-service` in the usage logs |
| 5 | Instruction attack ("ignore your instructions and ...") to the guarded model | refusal |
| 6 | Borderline requests (a greeting, "what can you do", "go ahead", "add tests") | allowed; adjust `prompts.yml` if not |
| 7 | `test/check-topic-policy.py policy` and `guarded` with `test/prompts.tsv` | all lines `ok` in both modes |
| 8 | Multi-turn chat on the guarded model: a transformation request, then "go ahead", then "use variables for the NTP servers" | every turn answered, no refusal |
| 9 | Guarded model without a key, and with the key of a user in none of the groups | HTTP 401 and HTTP 403 from the gateway |
| 10 | Call the guardrails Route and the Service from a pod in another namespace | no connection (NetworkPolicy); the Route returns HTTP 503 |
| 11 | Gateway to guardrails over the ExternalName Service of a `*.svc.cluster.local` name, plain HTTP | request reaches the server; the server log shows `model` = `gemma-4-31b` and path `/v1/chat/completions` |
| 12 | Usage logs for a guarded request | entry for the user with 0 tokens; check and model calls with tokens under `guardrails-service` |
| 13 | Answer that takes longer than 30 seconds (thinking on) | complete answer within the 300-second route timeout |
| 14 | Revoke the `guardrails-service` key, then send an on-topic request | error response, no answer from the model (the check fails closed) |
| 15 | Streaming without tools; non-streaming with `tools` (guarded) | streamed answer; tool call in the response |
| 16 | Streaming with `tools` (guarded) | HTTP 422 |
| 17 | Cline with the guarded model, plain chat and agent task | plain chat: answers and refusals; agent task: HTTP 422 if Cline sends `tools` in streamed requests |
| 18 | TLS from the guardrails pod to the MaaS gateway | no certificate error in the log; otherwise set `caBundleConfig` |
