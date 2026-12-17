# Stage 05: access and subscriptions

Who may call which model, and with how many tokens. A user needs both:

- a **MaaSAuthPolicy** whose subjects include one of the user's groups (access), and
- a **MaaSSubscription** owned by one of the user's groups (token quota).

| Object | Groups | Token limits per user and model | Priority |
|---|---|---|---|
| MaaSAuthPolicy `coding-assistant-access` | `admins`, `team-a`, `team-b` | | |
| MaaSSubscription `admins` | `admins` | 2,000,000 per minute, 100,000,000 per 24 hours | 300 |
| MaaSSubscription `team-a` | `team-a` | 500,000 per minute, 20,000,000 per 24 hours | 200 |
| MaaSSubscription `team-b` | `team-b` | 200,000 per minute, 5,000,000 per 24 hours | 100 |

| Directory | Models |
|---|---|
| `h200/` | `gemma-4-31b`, `gpt-oss-120b` |
| `l40s/` | `gemma-4-31b-l40s` (overlay of `h200/` for a single 4x L40S node) |
| `h200-l40s/` | `gemma-4-31b`, `gemma-4-31b-l40s` (overlay of `h200/` for `04-models/h200-l40s/`) |
| `h200-inkling-2-mini/` | `gemma-4-31b`, `gpt-oss-120b`, `inkling-2-mini` (overlay of `h200/` for `04-models/h200/` plus `04-models/inkling-2-mini/`) |

The limits are examples. Size them to the number of users and the GPU capacity.

## How it works

Verified against `red-hat-data-services/models-as-a-service`, branch `rhoai-3.5`, and on the
development cluster (OpenShift AI 3.5.2):

- **Token limits count per user.** The controller creates one Kuadrant `TokenRateLimitPolicy` per
  model. Its counters key on the subscription and the user ID, so every member of `team-a` has
  their own 500,000 tokens per minute. Prompt and completion tokens both count. Source:
  `maas-controller/pkg/controller/maas/ratetier.go` (`buildGroupedLimits`).
- **An API key is bound to one subscription** when it is created. Without an explicit choice,
  `maas-api` picks the highest priority subscription the user's groups can access. Give every
  subscription a distinct priority; a tie sets the `SpecPriorityDuplicate` condition.
- **API keys keep the groups from creation time.** After a group change, the user needs a new key.
  Source: `docs/content/concepts/api-key-authentication.md`.
- **No unlimited option in 3.5.2.** The installed CRD requires `tokenRateLimits` for every model;
  the `unlimited` field in the current branch is newer than OpenShift AI 3.5.2. The `admins`
  subscription therefore has high limits instead.
- **Showback.** `tokenMetadata.costCenter` appears as the `cost_center` label on the MaaS metrics.
  The usage logs (stage 06) carry the subscription name per request.
- The `MaaSModelRef` of a model becomes `Ready` only when an access policy and a subscription
  reference it.

## Prerequisites

- Stage 02: the groups exist in OpenShift (synced from the directory) and the users are members.
- Stage 04: the `MaaSModelRef` objects exist in `maas-models` with the names used here.

## Apply and check

```bash
oc kustomize manifests/05-subscriptions/h200    # review (or l40s, h200-l40s)
oc apply -k manifests/05-subscriptions/h200

# Read-only checks
oc get maasauthpolicy,maassubscription -n models-as-a-service
oc get maasmodelref -n maas-models
oc get tokenratelimitpolicy -n maas-models \
  -o jsonpath='{range .items[*].spec.limits.*}{.rates}{"  "}{.when[0].predicate}{"\n"}{end}'
```

Expected: all objects in phase `Active`, the models `Ready`, and one limit per subscription in
the `TokenRateLimitPolicy`.

## Test per group

As a member of each group (for example in the OpenShift AI dashboard, or with the user's OpenShift
token against `https://maas.example.com/maas-api/v1/api-keys`):

1. Create an API key. Expected: the key is bound to the group's subscription.
2. `GET https://maas.example.com/v1/models` with the key. Expected: the models of the
   subscription.
3. Send a chat completion. Expected: HTTP 200, and the usage log shows the user, the groups and
   the subscription.
4. A user in none of the groups. Expected: creating an API key fails with `invalid_subscription`
   ("Unable to resolve a subscription for this API key"), and a request with the user's
   OpenShift token returns HTTP 403 ("no matching subscription found for user").
5. Exceed a limit, for example with a temporary subscription with a small limit owned by one test
   user and a higher priority. Expected: HTTP 429 until the window ends.

Tokens are counted when a response completes, and a request is refused only once the counter is
over the limit. A user can therefore exceed a limit by the tokens of one request; with a coding
agent, one request can be tens of thousands of tokens.

## Observed on the development cluster

On 11 December 2026 `l40s/` was applied unchanged, with htpasswd test users in groups created by
hand (see the development cluster reference):

- All subscriptions and the access policy became `Active`, with the limits above in the
  `TokenRateLimitPolicy` of `gemma-4-31b-l40s`.
- API keys created by `maas-admin`, `user-a1` and `user-b1` were bound to `admins`, `team-a` and
  `team-b`. Each key listed the model and completed a chat request.
- The usage logs showed each request with the user, the groups and the subscription.
- The temporary access policy and subscription for all authenticated users, used to test the
  model before this stage, were then removed. A user in no group got the results of test 4.
- Test 5 with a temporary subscription of 100 tokens per minute: two requests of 52 tokens each
  returned HTTP 200, all further requests HTTP 429. The temporary subscription was removed
  afterwards.
