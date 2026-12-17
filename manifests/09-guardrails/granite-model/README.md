# Granite Guardian: harmful-content filtering

An example of a second kind of guardrail next to `topic-moderation/`: instead of asking the main
model to judge its own input (the `self check input` rail), a dedicated safety classifier,
[Granite Guardian](https://huggingface.co/ibm-granite/granite-guardian-3.2-5b), judges it. Given a
message and a risk category, it answers a single token, "Yes" or "No", for that category alone.

**Granite Guardian does not do topic filtering.** It only screens for harmful content, using its
built-in `harm` risk category. It is not a substitute for the topic self-check in
`topic-moderation/`, and this example does not attempt topic restriction at all: an off-topic but
harmless message passes the harm check unchanged.

## What is here

| Directory | Content | Namespace |
|---|---|---|
| `granite-model/l40s/` | `LLMInferenceService` and `MaaSModelRef` for `granite-guardian-3-2-5b-l40s`; S3 Secret template (L40S only, no H200 counterpart) | `maas-models` |
| `../harm-moderation/l40s/` | NeMo Guardrails server wired to call Granite Guardian instead of the self-check rail | `maas-guardrails` |

Granite Guardian is deployed the same way as any other model in this repository (an
`LLMInferenceService` with a `MaaSModelRef`), not as a special case. It is never added to a
user-facing `MaaSAuthPolicy` or `MaaSSubscription`: only the `guardrails-service` technical
account may call it (`../maas-access/l40s/`), the same account `topic-moderation` already uses to
call the main model.

`harm-moderation/l40s/config/actions.py` is the wiring: a custom NeMo Guardrails action that
calls Granite Guardian through the MaaS gateway with `chat_template_kwargs:
{"guardian_config": {"risk_name": "harm"}}`, at `temperature: 0` for a reproducible answer, and
blocks the request on "Yes" or on any error from the call (fails closed).
`harm-moderation/l40s/config/rails.co` wires that action into an input rail. See
`../topic-moderation/h200/nemoguardrails.yaml` for why NeMo Guardrails needs
`security.opendatahub.io/enable-auth` and a NetworkPolicy at all; `harm-moderation` reuses the same
`maas-gateway-caller` service account `topic-moderation` creates, rather than creating a second
one.

No ModelCar is published for Granite Guardian yet, unlike `gemma-4-31b`. Following
`../../04-models/inkling-2-mini/` (see that directory's README.md, section "Inkling 2 Mini"),
model files come from S3 instead: `spec.model.uri` is an `s3://` prefix, and KServe's
`storage-initializer` init container downloads it before vLLM starts, using the credentials in
the Secret named by the `serving.kserve.io/storageSecretName` annotation
(`granite-model/l40s/s3-secret-template.yaml`). `granite-guardian-3-2-5b-l40s.yaml` has
placeholder `uri`, bucket and revision values until the files are uploaded.

## Deploy

Requires `topic-moderation/l40s/` already applied (for the shared service account), and the
Granite Guardian model files uploaded to S3 and the Secret created (see "What is here" above):

```bash
hf download ibm-granite/granite-guardian-3.2-5b \
  --revision <hf-revision> --local-dir granite-guardian-3-2-5b
rm -rf granite-guardian-3-2-5b/.cache
aws s3 sync granite-guardian-3-2-5b/ s3://<bucket-name>/models/granite-guardian-3-2-5b/<hf-revision>/ \
  --endpoint-url https://<s3-endpoint>

oc apply -k manifests/09-guardrails/granite-model/l40s
oc apply -k manifests/09-guardrails/harm-moderation/l40s
```

Then wire it into MaaS the same way `topic-moderation` is wired into `guarded-model/` and
`maas-access/`: an `ExternalProvider`/`ExternalModel` pointing at `harm-moderation`'s Route, a
`MaaSModelRef`, and `granite-guardian-3-2-5b-l40s` added to the `guardrails-service` subscription.
`../guarded-model/l40s/guarded-model-harm.yaml` and `../maas-access/l40s/kustomization.yaml` do
this already, as a worked example to adapt.

Replace `maas.example.com` (in `harm-moderation/l40s/config/config.yaml`) and `apps.example.com`
(in `guarded-model/l40s/guarded-model-harm.yaml`) the same way as for `topic-moderation` (see the
main `09-guardrails/README.md`, "Apply").
