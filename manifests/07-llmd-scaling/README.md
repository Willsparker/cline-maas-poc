# Stage 07: scaling with llm-d scheduling

The scaling use case compares two ways of spreading requests over the replicas of one model:

- **Baseline:** each request goes to a random replica.
- **llm-d scheduling:** the endpoint picker scores replicas by prefix cache affinity, queue
  depth and KV cache utilisation, and picks the best one.

Both use the same model deployment (stage 04, Gemma 4 31B on 2 replicas of 2x L40S). Only the
endpoint picker configuration changes, so the vLLM pods, their warm-up and their caches stay
the same between the runs. The benchmarks come from stage 08.

| Directory | Content | Status |
|---|---|---|
| `l40s/scheduler-configs/` | ConfigMap with both endpoint picker configurations (`random`, `intelligent`) | drafted, runs on the development cluster |
| `l40s/random/` | Stage 04 Gemma L40S model, endpoint picker set to `random` | drafted, runs on the development cluster |
| `l40s/intelligent/` | Stage 04 Gemma L40S model, endpoint picker set to `intelligent` (the default) | drafted, runs on the development cluster |

## Why a random baseline

The llm-d endpoint picker in OpenShift AI 3.5 has three pickers: `max-score-picker`,
`random-picker` and `weighted-random-picker`. There is no round-robin picker. With many
requests, random selection spreads the load as evenly as round-robin and, like round-robin,
ignores caches and queues.

The alternative, a model without `router.scheduler`, sends traffic through a Kubernetes
Service, so the gateway proxy balances the load (least request by default). That changes the
routing path and the model deployment between the runs, and the baseline would not be
plain round-robin either. Keeping the endpoint picker and changing only its configuration
gives a cleaner comparison.

## Switch the configuration

```bash
oc apply -k manifests/07-llmd-scaling/l40s/random        # baseline
oc apply -k manifests/07-llmd-scaling/l40s/intelligent   # llm-d scheduling (default)
```

Check which configuration is active (read-only):

```bash
oc get llminferenceservice -n maas-models gemma-4-31b-l40s \
  -o jsonpath='{.spec.router.scheduler.config}{"\n"}'
oc get deploy -n maas-models gemma-4-31b-l40s-kserve-router-scheduler \
  -o jsonpath='{.spec.template.spec.containers[0].args}' | tr ',' '\n' | grep -A1 config-text
oc get pods -n maas-models
```

What happens on a switch (observed on the development cluster):

- KServe writes the selected key into the `--config-text` argument of the scheduler
  Deployment. Only the scheduler pod restarts. The vLLM pods keep running.
- The scheduler Deployment uses the `Recreate` strategy. For about 85 seconds no endpoint
  picker is ready and model requests fail. Switch only while no benchmark runs, and wait until
  the new scheduler pod is ready.
- Removing `config` from the LLMInferenceService does **not** restore the default: KServe keeps
  the last configuration from the Deployment. To go back, apply `l40s/intelligent/`, which
  sets the default configuration explicitly.
- After a switch, the endpoint picker starts with an empty view of the replicas' prefix
  caches. vLLM keeps its caches. Change the benchmark seed between runs (stage 08) so that each
  run starts with prefixes that no replica has cached yet.

## Run the comparison

For each configuration:

1. Apply the configuration and wait until the scheduler pod is ready.
2. Run the Eval Hub jobs of stage 08 ("Run the benchmarks"): a warm-up job, then the
   shared-prefix workload at concurrency 4, 8 and 16 and the no-prefix workload at 16, one job
   at a time. Thinking stays on; the latency percentiles come from vLLM.
3. After both configurations, run `scripts/benchmarks/evalhub-report.py`: it reads the Eval Hub
   jobs and the vLLM metrics for the measured window of each job and prints the comparison
   table (stage 08, "Results").

Stay at 16 concurrent requests or below with Eval Hub: its jobs start all requests at once,
which can fail authorization checks at the gateway (stage 03, "Authorization under load"). For
higher concurrency, use the optional plain GuideLLM Job of stage 08, which has a ramp-up
(`RAMPUP`), with a new `SEED` per run.

Leave `l40s/intelligent/` applied at the end.

## Metrics

The GuideLLM report gives the client view (through the gateway). The cluster monitoring
stack (Thanos, `openshift-monitoring`) gives the server view per replica. Query each
concurrency level over its window (`[<duration>]` at the end time of the level):

| Metric | Query |
|---|---|
| TTFT P50, P99 | `histogram_quantile(0.99, sum by (le) (increase(vllm:time_to_first_token_seconds_bucket{namespace="maas-models",model_name="gemma-4-31b-l40s"}[2m])))` |
| ITL P50, P99 | same with `vllm:inter_token_latency_seconds_bucket` |
| Request latency P50, P99 | same with `vllm:e2e_request_latency_seconds_bucket` |
| Prefix cache hit rate | `sum(increase(vllm:prefix_cache_hits_total{...}[2m])) / sum(increase(vllm:prefix_cache_queries_total{...}[2m]))` |
| Requests per replica | `sum by (pod) (increase(vllm:request_success_total{...}[2m]))` |
| KV cache usage per replica | `max by (pod) (max_over_time(vllm:kv_cache_usage_perc{...}[2m]))` |
| Queue per replica | `avg by (pod) (avg_over_time(vllm:num_requests_waiting{...}[2m]))` |
| GPU activity per replica | `avg by (exported_pod) (avg_over_time(DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO{exported_namespace="maas-models"}[2m]))` |

vLLM counts reasoning tokens in its TTFT, so the server values are valid with or without
thinking. On the development cluster, `DCGM_FI_DEV_GPU_UTIL_RATIO` only reported 0 or 1;
`DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO` (share of time the graphics engine is active) is more
useful.

## Results on the development cluster

Measured on 16 December 2026: OpenShift AI 3.5.2, Gemma 4 31B FP8-dynamic, 2 replicas of
2x L40S (tensor parallel 2), `max-num-seqs` 32, KV cache about 330,000 tokens per replica.
Plain GuideLLM Job (stage 08) through the MaaS gateway with a MaaS API key, thinking off,
128 output tokens per request. Each concurrency level ran 120 seconds, of which the first 20
are warm-up, with a 10 second ramp-up. Client values come from GuideLLM; prefix cache hits,
requests per replica and GPU activity come from Thanos for the same windows. **Each
configuration ran once, so these are indications, not statistically solid results.**

Shared-prefix workload (80 system prompts of 6,000 tokens, plus 512 unique tokens):

| Concurrency | Config | Requests/s | Output tok/s | TTFT P50 / P99 (s) | ITL P50 / P99 (ms) | Latency P50 / P99 (s) | Prefix cache hits | Requests per replica | GPU active per replica |
|---|---|---|---|---|---|---|---|---|---|
| 8 | random | 0.46 | 52 | 4.8 / 10.3 | 99 / 180 | 18.0 / 25.9 | 7% | 21 / 25 | 0.71 / 0.87 |
| 8 | intelligent | 0.52 | 59 | 3.1 / 5.9 | 97 / 149 | 15.2 / 22.1 | 6% | 26 / 28 | 0.89 / 0.90 |
| 16 | random | 0.56 | 63 | 7.1 / 13.5 | 166 / 369 | 24.7 / 50.0 | 4% | 20 / 39 | 0.95 / 0.99 |
| 16 | intelligent | 0.62 | 68 | 5.9 / 13.6 | 128 / 321 | 24.0 / 43.9 | 14% | 30 / 36 | 0.97 / 0.99 |
| 32 | random | 0.50 | 55 | 14.1 / 37.6 | 318 / 485 | 53.3 / 82.3 | 8% | 26 / 27 | 0.98 / 0.99 |
| 32 | intelligent | 0.52 | 59 | 12.4 / 39.1 | 245 / 609 | 48.4 / 93.8 | 13% | 24 / 42 | 0.97 / 0.98 |
| 48 | random | 0.44 | 50 | 30.3 / 54.3 | 485 / 637 | 88.9 / 114.9 | 6% | 13 / 37 | 0.97 / 0.97 |
| 48 | intelligent | 0.45 | 51 | 24.7 / 48.3 | 390 / 640 | 76.1 / 113.1 | 8% | 10 / 31 | 0.97 / 0.98 |

No-prefix workload (4,096 unique tokens):

| Concurrency | Config | Requests/s | Output tok/s | TTFT P50 / P99 (s) | ITL P50 / P99 (ms) | Latency P50 / P99 (s) | Requests per replica | GPU active per replica |
|---|---|---|---|---|---|---|---|---|
| 16 | random | 0.62 | 68 | 7.3 / 14.9 | 153 / 265 | 29.4 / 36.0 | 27 / 43 | 0.65 / 0.73 |
| 16 | intelligent | 0.80 | 85 | 2.7 / 8.0 | 132 / 201 | 19.7 / 27.6 | 28 / 35 | 0.99 / 1.00 |
| 48 | random | 0.74 | 82 | 10.6 / 36.2 | 284 / 457 | 45.9 / 86.6 | 38 / 52 | 0.95 / 0.98 |
| 48 | intelligent | 0.75 | 82 | 11.6 / 40.4 | 332 / 504 | 52.0 / 82.6 | 36 / 40 | 0.97 / 0.98 |

A second shared-prefix run with fewer, longer prefixes (40 system prompts of 9,000 tokens),
concurrency 16, 240 seconds:

| Config | Requests/s | TTFT P50 / P99 (s) | Latency P50 / P99 (s) | Prefix cache hits |
|---|---|---|---|---|
| random | 0.44 | 8.6 / 19.8 | 31.6 / 62.6 | 16% |
| intelligent | 0.50 | 6.4 / 25.5 | 30.6 / 68.7 | 20% |

What the numbers show:

- At low and medium load (concurrency 8 and 16), the default llm-d configuration served 11 to
  29% more requests per second than random routing. Median TTFT was 17 to 63% lower.
- Most of the gain on this hardware comes from load-aware balancing, not from prefix cache
  reuse. Random routing left one replica idle part of the time (GPU activity 0.65 and 0.73
  without prefixes at concurrency 16, against 0.99 and 1.00), and its queues formed unevenly.
- Prefix cache hit rates stayed low in both configurations (4 to 20%). With prompts of 6,500
  to 9,500 tokens, the deployment completed only about 0.5 requests per second, so each
  shared prefix came up only a few times per run. Prefix-aware routing had little to reuse.
- At concurrency 32 and above, both replicas were saturated (GPU activity above 0.97) and the
  differences shrank to the size of run-to-run noise. Latency at that load is far above what
  interactive users accept, for both configurations.

To test on the target hardware:

- With faster replicas (more requests per second per prefix), prefix reuse and the advantage
  of prefix-aware routing should grow. Expected result: a clearly higher prefix cache hit rate
  and lower TTFT for the `intelligent` configuration on the shared-prefix workload.
- Repeat each run at least three times and compare the medians.
- A workload closer to Cline use: fewer prefixes (one per user session or repository), each
  reused many times.

## Sources

- `red-hat-data-services/kserve`, branch `rhoai-3.5` (OpenShift AI 3.5.2 pins `ca4a57f8`):
  scheduler configuration (`spec.router.scheduler.config`, `--config-text`).
- `red-hat-data-services/llm-d-router` at `5647c049` (endpoint picker image of 3.5.2): plugin
  types (`random-picker`, `max-score-picker`, scorers).
- `vllm-project/vllm`, tag `v0.24.0`: metric names.
