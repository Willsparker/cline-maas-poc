# Stage 08: Eval Hub and GuideLLM benchmarks

Load tests for the models behind the MaaS gateway, used by the scaling use case (stage 07).
Two ways to run them, with the same GuideLLM image and the same workload:

- **Eval Hub** (OpenShift AI, TrustyAI component): jobs through a REST API, results kept in a
  database. Eval Hub reports mean values only.
- **Plain GuideLLM Job**: a Kubernetes Job with the full GuideLLM report (TTFT, ITL and
  latency percentiles, several concurrency levels in one run) and options that the Eval Hub
  adapter does not pass through.

Both send requests through the MaaS gateway with a MaaS API key, so the benchmark covers the
same path as Cline: gateway, Authorino, Limitador, endpoint picker, vLLM.

| Directory | Content | Status |
|---|---|---|
| `namespace/` | Namespace `maas-benchmarks` | drafted, runs on the development cluster |
| `evalhub/` | EvalHub instance; Secret templates for the database and the MaaS API key | drafted, runs on the development cluster |
| `tokenizer/` | PVC and Job that copies the tokenizer from the model's ModelCar image | drafted, runs on the development cluster |
| `runs/` | Eval Hub API requests: provider with the mirrored image, benchmark job template | drafted, runs on the development cluster |
| `guidellm-job/base/` | Plain GuideLLM Job, shared-prefix workload, results PVC | drafted, runs on the development cluster |
| `guidellm-job/no-prefix/` | Same Job with the control workload without shared prefixes | drafted, runs on the development cluster |

## Prerequisites

- Stages 03 to 05: the MaaS gateway, the model (stage 04) and a subscription for the benchmark
  user with token limits high enough for a load test (stage 05). One run at 32 concurrent
  requests with the shared-prefix workload sends about 200 requests per minute of 6,500 input
  tokens each.
- DataScienceCluster: `spec.components.trustyai.managementState: Managed`. Eval Hub is part
  of TrustyAI.
- A PostgreSQL database for Eval Hub. You can use the MaaS PostgreSQL server with a separate
  database and role (see below).
- Mirrored images:
  - `quay.io/evalhub/community-guidellm@sha256:f5b0eef6f2b46ff02feadc0cd2d69a85ff7d42bd40a0c83b7620a7b9772cab7f`
    (tag v0.5.4, contains GuideLLM 0.5.3). The Eval Hub image itself (server and job sidecar)
    is part of the OpenShift AI release images.
  - The model's ModelCar image, already mirrored for stage 04. It provides the tokenizer.

Check (read-only):

```bash
oc get datasciencecluster -o jsonpath='{.items[0].spec.components.trustyai.managementState}{"\n"}'
oc get crd evalhubs.trustyai.opendatahub.io
oc get llminferenceservice -n maas-models
```

## Apply

1. Namespace:

   ```bash
   oc apply -k manifests/08-evalhub/namespace
   ```

2. Database. On the PostgreSQL server, as an administrator:

   ```sql
   CREATE ROLE evalhub LOGIN PASSWORD '<password>';
   CREATE DATABASE evalhub OWNER evalhub;
   ```

   Then create the Secret `evalhub-db` as described in
   [`evalhub/db-secret-template.yaml`](evalhub/db-secret-template.yaml). Use
   `sslmode=require` if the server accepts TLS, otherwise `sslmode=disable`. If the PostgreSQL
   namespace restricts ingress with NetworkPolicies, allow TCP 5432 from `maas-benchmarks`.
   Without it, the Eval Hub server fails its readiness check with a database dial timeout.

3. Eval Hub:

   ```bash
   oc apply -k manifests/08-evalhub/evalhub
   oc get evalhub -n maas-benchmarks evalhub
   oc get route -n maas-benchmarks evalhub
   ```

4. MaaS API key. Create a key for the benchmark user (OpenShift AI dashboard or MaaS API),
   then the Secret `maas-api-key` as described in
   [`evalhub/api-key-secret-template.yaml`](evalhub/api-key-secret-template.yaml). If the
   gateway certificate is signed by an internal CA, add key `ca_cert` with the CA in PEM to
   the same Secret. The Eval Hub job sidecar then trusts this CA instead of the system roots.

5. Tokenizer. GuideLLM needs the tokenizer to build prompts with exact token counts, and the
   cluster cannot download it. The Job copies it from the ModelCar image:

   ```bash
   oc apply -k manifests/08-evalhub/tokenizer
   oc wait -n maas-benchmarks --for=condition=Complete job/copy-tokenizer-gemma-4-31b --timeout=15m
   ```

## Register the GuideLLM provider

The built-in `guidellm` provider references `quay.io/evalhub/community-guidellm:v0.5.0` by
tag. Tag references do not resolve through an ImageDigestMirrorSet, and the release mirrored
here is v0.5.4. Register a provider with the mirrored image by digest through the Eval Hub API.
The server assigns the provider ID.

```bash
EH=https://$(oc get route -n maas-benchmarks evalhub -o jsonpath='{.spec.host}')
TOKEN=$(oc whoami -t)
curl -s -X POST "$EH/api/v1/evaluations/providers" \
  -H "Authorization: Bearer $TOKEN" -H "X-Tenant: maas-benchmarks" \
  -H 'Content-Type: application/json' \
  --data @manifests/08-evalhub/runs/provider-guidellm-mirror.json
```

Note the `id` in the answer. In the 3.5.2 release, a provider ConfigMap with the label
`evalhub-provider-type: tenant` is mounted into the server but not loaded, so use the API.

The API needs a user who may use Eval Hub in the namespace. A namespace administrator works.
To test: whether the `evalhub-user` Role that the operator creates is enough for other users.

## Run a benchmark with Eval Hub

Copy [`runs/evalhub-shared-prefix.json`](runs/evalhub-shared-prefix.json), set the model URL
to your gateway hostname, `provider_id` to the ID from the registration, and the concurrency
in `rate`. Then:

```bash
curl -s -X POST "$EH/api/v1/evaluations/jobs" \
  -H "Authorization: Bearer $TOKEN" -H "X-Tenant: maas-benchmarks" \
  -H 'Content-Type: application/json' --data @my-run.json
curl -s "$EH/api/v1/evaluations/jobs/<job-id>" \
  -H "Authorization: Bearer $TOKEN" -H "X-Tenant: maas-benchmarks"
```

`status.state` changes to `completed`; `results` holds the metrics. Eval Hub starts a Job in
`maas-benchmarks`. Its sidecar adds the API key from the Secret to every model request.

Limits of Eval Hub in this release (verified against the source, see Sources):

- **Mean values only.** Eval Hub stores `requests_per_second`, `prompt_tokens_per_second`,
  `output_tokens_per_second`, `mean_ttft_ms` and `mean_itl_ms` from the first benchmark of a
  job. For P50 and P99, use the plain Job or the vLLM histograms (stage 07).
- **30 second request limit.** Every model request goes through the job sidecar's proxy,
  whose HTTP client has a fixed 30 s timeout for the whole streamed response. Keep the
  workload short enough that requests finish in less than 30 s at the chosen concurrency.
- **No request options.** The adapter does not pass `request_formatter_kwargs` to GuideLLM,
  so you cannot add fields to the request body. With a model that thinks by default (Gemma 4
  in stage 04), all output tokens are reasoning tokens. GuideLLM measures TTFT and ITL on
  content tokens only, so `mean_ttft_ms` and `mean_itl_ms` read 0. Throughput values are
  still valid.
- **No ramp-up.** The adapter does not pass `rampup` either, so all requests of a job start
  at the same moment. At the gateway, this can make some authorization checks miss their
  deadline (HTTP 500, see stage 03, "Authorization under load"). On the development cluster,
  concurrency 16 caused 7 to 8 failed requests at the start of each job; concurrency 32 turned
  into an error storm with almost no successful requests.
- `collections: []` in the EvalHub resource does not remove the default collections.

## Run a benchmark with the plain Job

```bash
oc apply -k manifests/08-evalhub/guidellm-job/base        # shared-prefix workload
oc logs -n maas-benchmarks -f job/guidellm-shared-prefix
```

Before applying, set `TARGET` in [`guidellm-job/base/job.yaml`](guidellm-job/base/job.yaml) to
your gateway hostname. A Job cannot be changed after it is created: for the next run, delete it
(`oc delete job -n maas-benchmarks guidellm-shared-prefix`, the reports stay on the PVC), change
`SEED`, and apply again. `guidellm-job/no-prefix/` runs the control workload.

The Job:

- runs the concurrency levels in `RATES` one after the other, each for `MAX_SECONDS`, and
  ignores the first `WARMUP` seconds of each level;
- spreads the first requests of each level over `RAMPUP` seconds, and stops a level after
  `MAX_ERRORS` errors (a level with errors is not a valid result);
- turns off thinking per request (`chat_template_kwargs.enable_thinking=false`), so that TTFT
  and ITL are measured;
- writes `benchmarks.json` and `benchmarks.csv` to the PVC `benchmark-results`, one directory
  per run, and prints the summary tables to the log;
- trusts the cluster's CA bundle through `SSL_CERT_FILE` (to test with an internal CA: expected
  result, no certificate errors with `"verify": true`).

To copy the reports, start a pod that mounts the PVC while no benchmark runs (the PVC is
ReadWriteOnce) and use `oc cp`.

## Workloads

| Workload | Prompt | Output | Purpose |
|---|---|---|---|
| Shared prefix | One of 80 system prompts of 6,000 tokens, plus 512 unique tokens | 128 tokens | Many users with long shared context, like Cline sessions with a large system prompt and repository context. Prefix-aware routing can keep each prefix on one replica. |
| No prefix | 4,096 unique tokens | 128 tokens | Control. Routing cannot reuse a cache. |

GuideLLM generates the text synthetically with the model's tokenizer. Requests set
`max_tokens` to the output length and `ignore_eos`, so every request returns exactly 128
tokens.

## Results on the development cluster

The comparison of the scheduler configurations, measured with the plain Job, is in
[stage 07](../07-llmd-scaling/README.md#results-on-the-development-cluster).

Eval Hub, shared-prefix workload, concurrency 16, 120 seconds, thinking on (Eval Hub cannot
turn it off), on the same day:

| Scheduler configuration | Requests/s | Output tok/s | Prompt tok/s | Mean TTFT, mean ITL |
|---|---|---|---|---|
| random | 0.29 | 39 | 2,012 | 0 (thinking, see above) |
| intelligent | 0.42 | 57 | 2,883 | 0 (thinking, see above) |

Both jobs had 7 to 8 failed requests at the start (no ramp-up, see above), which lowers the
means. Use these values to check that Eval Hub works end to end, and the plain Job for the
comparison.

Other observations:

- Pulling the GuideLLM image took about 2 minutes on the first run on a node.
- GuideLLM keeps all requests, including failed ones, in memory until the end of the run.
  With a 4Gi limit, the Job was killed (OOM) during an error storm with about 10,000 failed
  requests. The Job now requests 4Gi with an 8Gi limit and stops a level after 50 errors.

## Sources

- `red-hat-data-services/eval-hub`, branch `rhoai-3.5`, commit `99d1b7b`:
  `internal/eval_runtime_sidecar/proxy/http_client.go` (model proxy timeout, `ca_cert`),
  `internal/eval_hub/runtimes/k8s/sidecar_config_json.go`.
- `vllm-project/guidellm`, tag `v0.5.3`: `src/guidellm/__main__.py` (CLI options),
  `src/guidellm/schemas/request.py` (`GenerationRequestArguments`, request body extras),
  `src/guidellm/data/deserializers/synthetic.py` (synthetic data, seeds).
