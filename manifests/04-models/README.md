# Stage 04: model deployments

`LLMInferenceService` resources (KServe with llm-d, vLLM runtime) for two models, each with a
`MaaSModelRef` that registers it with Models as a Service.

| Directory | Model | Accelerator | Replicas x GPUs | Context | Status |
|---|---|---|---|---|---|
| `h200/` | Gemma 4 31B FP8-block (`gemma-4-31b`) | H200 | 1 x 1 | 131072 | Red Hat validated configuration |
| `h200/` | gpt-oss-120b (`gpt-oss-120b`) | H200 | 1 x 1 | 131072 | Red Hat validated configuration |
| `l40s/gemma-4-31b/` | Gemma 4 31B FP8-dynamic (`gemma-4-31b-l40s`) | L40S | 2 x 2 (TP 2) | 65536 | Not validated by Red Hat; runs on the development cluster (see below) |
| `l40s/gpt-oss-120b/` | gpt-oss-120b (`gpt-oss-120b-l40s`) | L40S | 1 x 4 (TP 4) | 131072 | Not validated, to test |

The name in brackets is the model name clients send. Each L40S directory needs four L40S GPUs,
so on a single 4x L40S node deploy one of them at a time.

`h200-l40s/` combines two Gemma deployments for a cluster with both GPU types:

| Model name | Accelerator | Replicas x GPUs | Context | Status |
|---|---|---|---|---|
| `gemma-4-31b` | H200, FP8-block | 1 x 1 | 131072 | Red Hat validated configuration |
| `gemma-4-31b-l40s` | L40S, FP8-dynamic | 1 x 2 (TP 2) | 65536 | Not validated by Red Hat; runs on the development cluster with two replicas |

`h200-l40s/gemma-4-31b-h200-l40s.yaml` is a dedicated manifest with both deployments. They
match `h200/gemma-4-31b.yaml` and `l40s/gemma-4-31b/`, except that the L40S deployment runs
one replica; keep them in sync when you change one of them. The resources have the same
names as in those directories, so apply only one directory per model. It needs one free H200 and two free L40S GPUs on one
node. The L40S variant uses FP8-dynamic because vLLM has no native FP8-block kernel for L40S
(see the comments in its manifest). The two deployments differ in quantisation, context length
and speed, so clients see two models, not one model with two backends. Use
`05-subscriptions/h200-l40s/` for access and token limits.

If the L40S model was switched with a stage 07 overlay before, applying `h200-l40s/` removes
the scheduler configuration reference, but KServe keeps the last configuration. Apply
`07-llmd-scaling/l40s/intelligent/` first to return to the default.

Versions: OpenShift AI 3.5.2 with the vLLM image referenced by the operator (Red Hat AI
Inference 3.5, vLLM 0.24.0). The manifests do not set `image`, so the operator's mirrored
image is used.

## Prerequisites

- Stage 03 is complete: Connectivity Link and the `maas-default-gateway` Gateway in
  `openshift-ingress`. Without the Kuadrant `AuthPolicy` CRD, the OpenShift AI controller does
  not keep the model's HTTPRoute.
- The Gateway's `allowedRoutes` selects namespaces labelled
  `maas.opendatahub.io/gateway-access: "true"` (set in `namespace/namespace.yaml`).
- The ModelCar images are mirrored and pullable with the cluster's global pull secret.
- GPU nodes carry the `nvidia.com/gpu.product` label used in `nodeSelector` (check with
  `oc get nodes -L nvidia.com/gpu.product`) and the `nvidia.com/gpu:NoSchedule` taint, which
  the manifests tolerate.
- Each GPU node has enough disk for the ModelCar images (33 GB for Gemma, 65 GB for gpt-oss).

## How the vLLM arguments are built

The OpenShift AI preset `kserve-config-llm-template` starts vLLM with the model path, the served
model names, port 8000, TLS and `--tensor-parallel-size` (from `spec.parallelism.tensor`).
The `args` of the `main` container are appended to that command line.

- Do not override `command`: that drops the TLS, port and model name wiring.
- The preset runs the command line through `eval`. Wrap JSON values in single quotes inside
  the argument, for example `--default-chat-template-kwargs='{"enable_thinking":true}'`.
- `spec.parallelism.tensor` does not request GPUs. Set `nvidia.com/gpu` in `resources`.

## Apply and check

```bash
# Review first (or h200-l40s, l40s/gemma-4-31b, l40s/gpt-oss-120b)
oc kustomize manifests/04-models/h200

# Apply (platform owners)
oc apply -k manifests/04-models/h200

# Read-only checks
oc get llminferenceservice,maasmodelref -n maas-models
oc get pods -n maas-models -o wide
oc logs -n maas-models <pod> -c main | grep -iE 'vllm version|backend|max_model_len|KV cache'
```

The `MaaSModelRef` becomes `Ready` only after a MaaS authorization policy and a subscription
reference the model (stage 05).

## Observed on the development cluster

`l40s/gemma-4-31b/` was applied unchanged on 10 December 2026 (OpenShift AI 3.5.2, one node with
4x L40S, connected cluster):

- **Startup.** About 11 minutes from pod creation to `Ready`: 7.5 minutes to pull the ModelCar
  from `registry.redhat.io`, then 3.5 minutes to load the weights and capture CUDA graphs. Well
  within the startup probe budget. With a mirror close to the cluster the pull is faster.
- **vLLM.** Version `0.24.0+rhaiv.15`, Triton attention, PyNCCL all-reduce for TP 2.
- **Memory.** About 40 of 46 GB used per GPU. KV cache 22.4 GiB per replica, which holds
  329,617 tokens: about five requests at the full 65,536-token context.
- **Routing.** At first the controller writes the HTTPRoute with an InferencePool backend in
  the `inference.networking.x-k8s.io` group. The OpenShift Gateway rejects it
  (`ResolvedRefs=False`, `InvalidKind`). The controller then switches the route to
  `inference.networking.k8s.io` and records the switch in an annotation, after which the
  route resolves. No action is needed, but the rejected condition is visible for a short time.
  Source: `red-hat-data-services/kserve`, branch `rhoai-3.5`,
  `pkg/controller/v1alpha2/llmisvc/router.go`.
- **MaaS.** With a MaaS authorization policy and subscription in place, the `MaaSModelRef` is
  `Ready`, `/v1/models` lists the model as `publishers/maas-models/models/gemma-4-31b-l40s`,
  and requests to `https://<maas-host>/maas-models/gemma-4-31b-l40s/v1/chat/completions` with a
  personal API key return HTTP 200. Without a key: HTTP 401.
- **Tool calling.** A request with one tool returns `finish_reason: tool_calls` with a valid
  call in `tool_calls`.
- **Thinking.** Thinking is on by default, and the reasoning tokens count against
  `max_tokens`: a 512-token budget was used up by reasoning before any answer. Set a generous
  maximum output in clients. A request can turn thinking off with
  `"chat_template_kwargs": {"enable_thinking": false}`.

## To test

| # | Test | Applies to | Expected result |
|---|---|---|---|
| 1 | vLLM version and selected kernels in the startup log | all | vLLM 0.24.0; attention and MoE backends as noted in each manifest (Gemma on L40S: observed) |
| 2 | Streamed chat completion with `stream_options.include_usage` | all | final chunk contains `usage` |
| 3 | Streamed tool calls with integer and boolean arguments | Gemma 4 | arguments keep their JSON types (an open upstream vLLM issue reports values returned as strings) |
| 4 | Tool calling with prompts above 30,000 tokens | gpt-oss-120b | valid tool calls, no parser error |
| 5 | Multi-step tool use with thinking on and off | both models | reasoning is returned in the `reasoning` field; tool loops complete |
| 6 | Gemma 4 with the model's bundled chat template and with vLLM's `tool_chat_template_gemma4.jinja` | Gemma 4 | pick the template with better tool-call results |
| 7 | FP8-block vs FP8-dynamic tool-calling quality on H200 | Gemma 4 | the model cards report better agentic tool-calling recovery for FP8-dynamic; decide whether to switch |
| 8 | Startup time and memory on L40S; output correctness at TP 4 over PCIe | L40S | pods ready within the startup probe budget; coherent output (Gemma at TP 2: observed; gpt-oss at TP 4: to test) |
| 9 | Decode speed on L40S (Triton attention for Gemma 4, Marlin MXFP4 for gpt-oss) | L40S | measured with GuideLLM in stage 08 |
| 10 | `--kv-cache-dtype=fp8` to double the KV cache | optional | accuracy unchanged on the test prompts |

## Optional: distributed tracing

Tracing needs the OpenShift AI tracing stack (DSCInitialization `spec.monitoring.traces` with the
Tempo operator). KServe then adds tracing to vLLM and the llm-d scheduler of a model only if its
LLMInferenceService has `spec.tracing`. The default endpoint `http://otel-collector:4317` does
not exist, so set the OpenShift AI collector:

```yaml
spec:
  tracing:
    exporterEndpoint: http://data-science-collector-collector.redhat-ods-monitoring.svc.cluster.local:4317
    exporter: otlp
    sampler: parentbased_traceidratio
    samplerArg: "0.1"
```

Adding or changing `spec.tracing` restarts the model pods. If all GPUs on the node are in use,
the rolling update cannot start the new pod: reduce `replicas` by one first, then restore it
when the new pod is ready. Tested on the development cluster with the L40S Gemma
configuration; vLLM logs the endpoint at startup (`otlp_traces_endpoint`). See
[the development cluster notes](../../reference/dev-cluster/README.md#enabling-tracing-on-the-development-cluster).

## Baseline for the llm-d comparison

All manifests enable the llm-d endpoint picker (`router.scheduler: {}`) with the default,
prefix-aware configuration. For the baseline, stage 07 keeps the endpoint picker and switches
it to a configuration with only a random picker (the endpoint picker has no round-robin
picker). The model and its vLLM pods stay unchanged; only the scheduler pod restarts. See
[stage 07](../07-llmd-scaling/).
