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
  |                                            |  path -> /v1/chat/completions,
  |                                            |  Authorization -> maas-gateway-caller token
  |                                            v
  |                         OpenShift router, Route topic-moderation (TLS, reencrypt)
  |                                            v
  |                         kube-rbac-proxy: token allowed?           namespace maas-guardrails
  |                                            v
  |                         NeMo Guardrails "topic-moderation"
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
| `guarded-model/h200/` | ExternalProvider and ExternalModel for the guardrails server, MaaSModelRef `gemma-4-31b-guarded`; template for the provider credential Secret | `maas-models` |
| `guarded-model/l40s/` | Same as `gemma-4-31b-l40s-guarded` (overlay) | `maas-models` |
| `maas-access/h200/` | Stage 05 access policy and subscriptions plus `gemma-4-31b-guarded`; access policy and subscription for the guardrails service account | `models-as-a-service` |
| `maas-access/l40s/` | Same for the L40S names (overlay) | `models-as-a-service` |
| `topic-moderation/h200/` | Namespace, NemoGuardrails with auth, guardrails configuration, service account `maas-gateway-caller` with its token, NetworkPolicy | `maas-guardrails` |
| `topic-moderation/l40s/` | Same with `gemma-4-31b-l40s` in `config.yaml` (overlay) | `maas-guardrails` |
| `test/` | Test messages with expected results, and a script that checks the policy against them | not applied |
| `granite-model/` | Deploying Granite Guardian and wiring it into NeMo Guardrails for harmful-content filtering. See `granite-model/README.md`. | `maas-models`, `maas-guardrails` |
| `harm-moderation/l40s/` | NeMo Guardrails server for the harm check: same role as `topic-moderation/`, but the input rail calls Granite Guardian (via a custom action) instead of asking the model to self-check. Reuses `topic-moderation`'s `maas-gateway-caller` service account instead of creating a second one. | `maas-guardrails` |

Status: **tested on the development cluster** (OpenShift AI 3.5.2, L40S overlays, 16 December
2026). See "Tested on the development cluster" for the results and "To test" for what is open.

## Design

Verified against these sources (branch `rhoai-3.5`, branch heads of 11 and 16 December 2026).
The OpenShift AI 3.5.2 images were built from earlier commits, and they differ in at least one
point that matters here (see the ExternalProvider below). Where the cluster and the source
disagree, this stage follows what a 3.5.2 cluster does.

| Source | Commit | Paths |
|---|---|---|
| `red-hat-data-services/models-as-a-service` | `c8fc332` | `maas-controller/pkg/controller/maas/providers_*.go`, `docs/content/install/external-model-setup.md`, `docs/content/configuration-and-management/quota-and-access-configuration.md` |
| `red-hat-data-services/ai-gateway-payload-processing` | `e9b10f9` | `pkg/controller/externalmodel/`, `pkg/controller/externalprovider/`, `pkg/plugins/model-provider-resolver/`, `pkg/plugins/apikey-injection/`, `pkg/plugins/nemo/` |
| `red-hat-data-services/trustyai-service-operator` | `e8a217a`, `26ba36b` | `controllers/nemo_guardrails/`, `controllers/utils/` (`route.go`, `auth.go`, `generic_object.go`, `configmap.go`) |
| `brancz/kube-rbac-proxy` | `master` | `pkg/authorization/rewrite/rewrite.go` |
| `red-hat-data-services/NeMo-Guardrails` | `051b3d7` | `scripts/entrypoint.sh`, `nemoguardrails/server/`, `nemoguardrails/header_forwarding.py`, `nemoguardrails/llm/`, `nemoguardrails/library/self_check/`, `nemoguardrails/library/topic_safety/` |

**The guardrails server is a MaaS model.** An `ExternalProvider` points at the guardrails Route.
An `ExternalModel` with a `MaaSModelRef` registers it under the name `gemma-4-31b-guarded`. The payload processor controller creates the
HTTPRoute `/maas-models/gemma-4-31b-guarded` on `maas-default-gateway` with a 300-second
timeout. MaaS attaches its authentication and token rate limit policies to it like to any model.
For each request the payload processor rewrites `model` to the `targetModel` (`gemma-4-31b`),
sets the path to `/v1/chat/completions` and replaces the user's `Authorization` header with the
provider credential.

Use the `inference.opendatahub.io` kinds. The payload processor resolves only these. The older
`maas.opendatahub.io` ExternalModel still exists in 3.5, but the payload processor does not read it.

**The provider endpoint is the Route, not the Service.** In OpenShift AI 3.5.2 the provider
controller always generates port 443 with TLS (HTTPRoute backend, ExternalName Service,
ServiceEntry, DestinationRule). It ignores the annotations `inference.opendatahub.io/port` and
`inference.opendatahub.io/tls`, which the `rhoai-3.5` branch head supports. With the plain-HTTP
Service on port 80 as endpoint, the gateway answers `500 NC cluster_not_found` and the request
never reaches the guardrails server (observed on the development cluster). The Route offers TLS on
443 through the default router, which matches what the controller generates.

**Auth on the guardrails server: kube-rbac-proxy and a service account token.** The Route is
reachable by anyone who can reach the default router. Without auth, they could call the guardrails
server directly and use the model with the guardrails service account's MaaS key, without MaaS
access control, token limits or attribution. With `security.opendatahub.io/enable-auth: "true"`
the operator puts kube-rbac-proxy in front of the server (Service port 443 to 8443, service CA
certificate) and makes the Route `reencrypt`. The proxy accepts a bearer token only if its identity
may `get` services in `maas-guardrails`. The service account `maas-gateway-caller` has exactly
that, and its token is the ExternalProvider credential. The payload processor sends it on every
guarded request; MaaS API keys and requests without a token get HTTP 401.

Two operator details matter:

- The operator writes `resourceName: topic-moderation-service` into the proxy configuration, but
  kube-rbac-proxy calls that field `name` and ignores it. The check covers all services in the
  namespace, so a Role limited with `resourceNames` is denied (HTTP 403). `gateway-caller.yaml`
  grants `get` on services in `maas-guardrails` only.
- The operator creates the Service, the Route and the proxy ConfigMap once and never updates them
  (`ReconcileGeneric` in `controllers/utils/generic_object.go`). Set the auth annotation before
  the first apply. To switch auth on for a running server, delete its Service and Route; the
  operator recreates them with the new settings.

**The token is a credential.** Anyone holding it can call the guardrails server, and through it
the model under the `guardrails-service` subscription. Keep it in the Secret only, and rotate it
like the MaaS key (see Apply).

**The NetworkPolicy admits only `openshift-ingress`, and only on the proxy port 8443.** The router
is the only direct client. Port 8000, the server without the proxy, is not reachable from other
pods.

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

- **ExternalProvider pointing at the plain-HTTP Service** (port 80, `inference.opendatahub.io/tls:
  "false"`). The first version of this stage. Does not work in OpenShift AI 3.5.2, which ignores the
  annotations (see above). Expected to work with a build that honours them; then the Route, the
  router hop and kube-rbac-proxy are no longer needed.
- **Route without auth**, with the NetworkPolicy opened for the router. Works, but anyone who
  reaches the router can call the guardrails server without MaaS. Use only for a short demo.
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
- **30 seconds per request.** kube-rbac-proxy cuts every guarded request after 30 seconds,
  streamed or not: non-streamed requests get HTTP 502, streams stop without a final chunk
  (observed on the development cluster, proxy log "context deadline exceeded"). Raising
  `proxyTimeout` in the operator's proxy ConfigMap and the router timeout on the Route did not
  change it. The router's default route timeout is also 30 seconds. Keep guarded answers short:
  limit `max_tokens`, and remember that thinking counts against the time.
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
- The MaaS gateway resolves the guardrails Route hostname and trusts the router certificate. The
  generated DestinationRule sets no CA. On the development cluster the router certificate comes
  from a public CA. With a private ingress CA this is **to test**.
- The guardrails pod resolves and trusts the MaaS gateway hostname. It trusts the OpenShift service
  CA and the `odh-trusted-ca-bundle` ConfigMap, if present in the namespace. For another CA, set
  `caBundleConfig` in `nemoguardrails.yaml`.

## Apply

Replace `maas.example.com` in `topic-moderation/h200/config/config.yaml` (and
`topic-moderation/l40s/config.yaml`) with your MaaS gateway hostname, and `apps.example.com` in
`guarded-model/h200/guarded-model.yaml` with your cluster's apps domain. The Route host is
`topic-moderation-maas-guardrails.<apps domain>`. Use the `l40s` directories on a development
cluster with the L40S model.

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

# 4. Guardrails server, the gateway's service account, and the MaaS key
oc kustomize manifests/09-guardrails/topic-moderation/h200  # review
oc apply -k manifests/09-guardrails/topic-moderation/h200
oc create secret generic maas-api-key -n maas-guardrails --from-literal=api-key='<maas-api-key>'

# 5. Gateway credential: the maas-gateway-caller token into the ExternalProvider Secret
TOKEN=$(oc get secret maas-gateway-caller-token -n maas-guardrails -o jsonpath='{.data.token}' | base64 -d)
oc create secret generic topic-moderation-credentials -n maas-models \
  --from-literal=api-key="$TOKEN" --dry-run=client -o yaml \
  | oc label --local -f - inference.llm-d.ai/ipp-managed=true -o yaml \
  | oc apply -f -
unset TOKEN
```

Until step 5 is done, the guarded model returns an error. If you applied an earlier version of
this stage (plain-HTTP Service, no auth), also run
`oc delete networkpolicy topic-moderation-from-maas-gateway -n maas-guardrails`, then delete the
Service and Route `topic-moderation` in `maas-guardrails` so that the operator recreates them with
auth (see Design).

To rotate the gateway token, delete the Secret `maas-gateway-caller-token`, apply step 4 again
and repeat step 5. The old token stops working when its Secret is deleted.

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
oc get svc,route topic-moderation -n maas-guardrails
oc logs -n maas-guardrails deployment/topic-moderation -c nemo-guardrails | head -20
oc get maasauthpolicy,maassubscription -n models-as-a-service
```

Expected: the ExternalProvider, the ExternalModel and the `MaaSModelRef` `gemma-4-31b-guarded`
ready, an HTTPRoute for it, the guardrails pod `Running` with two containers (`nemo-guardrails`,
`kube-rbac-proxy`) and the log line "Configuration validated", the Service on port 443, the Route
with termination `reencrypt`, and all policies and subscriptions `Active`.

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

The guardrails Route must not be usable without the gateway's token:

```bash
ROUTE=https://topic-moderation-maas-guardrails.apps.example.com/v1/chat/completions
BODY='{"model": "gemma-4-31b", "max_tokens": 20, "messages": [{"role": "user", "content": "Convert ls -l to Python"}]}'
curl -sS -o /dev/null -w '%{http_code}\n' $ROUTE -H "Content-Type: application/json" -d "$BODY"
curl -sS -o /dev/null -w '%{http_code}\n' $ROUTE -H "Authorization: Bearer $MAAS_API_KEY" -H "Content-Type: application/json" -d "$BODY"
```

Expected: `401` for both.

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
| 10 | Call the guardrails Service (port 8000 and 443) from a pod in another namespace | no connection (NetworkPolicy) |
| 11 | Gateway to guardrails through the Route with a private ingress CA | request reaches the server; otherwise the gateway does not trust the router certificate |
| 12 | Usage logs for a guarded request | entry for the user with 0 tokens; check and model calls with tokens under `guardrails-service` |
| 13 | A way to raise the 30-second limit of kube-rbac-proxy | complete answers longer than 30 seconds |
| 14 | Revoke the `guardrails-service` key, then send an on-topic request | error response, no answer from the model (the check fails closed) |
| 15 | Streaming without tools; non-streaming with `tools` (guarded) | streamed answer; tool call in the response |
| 16 | Streaming with `tools` (guarded) | HTTP 422 |
| 17 | Cline with the guarded model, plain chat and agent task | plain chat: answers and refusals; agent task: HTTP 422 if Cline sends `tools` in streamed requests |
| 18 | TLS from the guardrails pod to the MaaS gateway | no certificate error in the log; otherwise set `caBundleConfig` |

## Tested on the development cluster

OpenShift AI 3.5.2, L40S overlays (`gemma-4-31b-l40s-guarded`), 16 December 2026.

| Test | Result |
|---|---|
| ExternalProvider on the plain-HTTP Service (first version) | HTTP 500, gateway log `NC cluster_not_found`; requests never reached the server |
| ExternalProvider on the Route, auth on, token of `maas-gateway-caller` | guarded model answers; ExternalProvider, ExternalModel and `MaaSModelRef` ready |
| `test/check-topic-policy.py policy` against `gemma-4-31b-l40s` | 35 of 35 as expected |
| `test/check-topic-policy.py guarded` against `gemma-4-31b-l40s-guarded` | 35 of 35 as expected |
| Route without token, and with a MaaS user key | HTTP 401 for both |
| Role limited to `resourceNames: [topic-moderation-service]` | HTTP 403 from kube-rbac-proxy; works with `get` on services in the namespace |
| Non-streamed answer of about 45 seconds | HTTP 504 from the router after 30 seconds; with a 300-second route timeout, HTTP 502 from kube-rbac-proxy after 30 seconds |
| Streamed answer of about 45 seconds | first chunk after 1 second, stream cut after 30 seconds |
