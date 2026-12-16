# Stage 08: Eval Hub and GuideLLM benchmarks

Load tests for the models behind the MaaS gateway, used by the scaling use case (stage 07).
GuideLLM runs as Eval Hub jobs (OpenShift AI, TrustyAI component): each job is started through
the Eval Hub REST API and runs as a Kubernetes Job in the benchmark namespace. Every request
goes through the MaaS gateway with a MaaS API key, so the benchmark covers the same path as
Cline: gateway, Authorino, Limitador, endpoint picker, vLLM.

The procedure is built for an air-gapped cluster and keeps the moving parts to a minimum:

| Topic | How this stage handles it |
|---|---|
| Images | One extra image to mirror (GuideLLM). Eval Hub itself is part of the OpenShift AI release |
| Tokenizer | Five files copied out of a running model pod with `oc exec`, uploaded to S3, and downloaded by each job. No PVC, no helper pod |
| Database | SQLite inside the Eval Hub pod. No database server, Secret or NetworkPolicy |
| Provider image | Registered once through the API with the mirrored image by digest |
| Thinking | Stays on. P50 and P99 come from the vLLM metrics, which are valid with or without thinking |
| Results | One read-only script reads the Eval Hub jobs and the vLLM metrics and prints the comparison table |

| Directory | Content | Status |
|---|---|---|
| `namespace/` | Namespace `maas-benchmarks` | drafted, runs on the development cluster |
| `evalhub/` | EvalHub instance with SQLite; Secret template for the MaaS API key | drafted, runs on the development cluster |
| `evalhub-postgresql/` | The same EvalHub with PostgreSQL, for a job history that survives restarts | drafted, ran on the development cluster before the switch to SQLite |
| `test-data-s3/` | Secret template for the S3 bucket with the tokenizer | drafted, runs on the development cluster |
| `tokenizer/` | Alternative without S3: PVC and a Job that copies the tokenizer from the ModelCar image | drafted, ran on the development cluster |
| `runs/` | Eval Hub API requests: provider with the mirrored image, job templates for both workloads | drafted, runs on the development cluster |
| `guidellm-job/` | Optional plain GuideLLM Job, without Eval Hub (full GuideLLM report, ramp-up, thinking off) | drafted, ran on the development cluster |

The report script is [`scripts/benchmarks/evalhub-report.py`](../../scripts/benchmarks/).

## Prerequisites

- Stages 03 to 05: the MaaS gateway, the model (stage 04) and a subscription for the benchmark
  user with token limits high enough for a load test (stage 05). 16 concurrent requests with
  the shared-prefix workload send about 40 requests per minute of 6,500 input tokens each.
- DataScienceCluster: `spec.components.trustyai.managementState: Managed`.
- Mirrored image:
  `quay.io/evalhub/community-guidellm@sha256:f5b0eef6f2b46ff02feadc0cd2d69a85ff7d42bd40a0c83b7620a7b9772cab7f`
  (tag v0.5.4, contains GuideLLM 0.5.3, 3.7 GB).
- An S3 bucket (or a prefix in an existing bucket) with an access key that may read and write
  it. The bucket of the usage logging stack works if a separate prefix is used.
- On the workstation: `oc`, `python3`, and `curl` 7.75 or later (for `--aws-sigv4`).
- The user who runs the benchmarks is an administrator of `maas-benchmarks` and may read the
  cluster monitoring (`cluster-monitoring-view`).
- No other load on the model during the runs.

Check (read-only):

```bash
oc get datasciencecluster -o jsonpath='{.items[0].spec.components.trustyai.managementState}{"\n"}'
oc get crd evalhubs.trustyai.opendatahub.io
oc get llminferenceservice -n maas-models
curl --version | head -1
```

## Set up

1. **Namespace and Eval Hub:**

   ```bash
   oc apply -k manifests/08-evalhub/namespace
   oc apply -k manifests/08-evalhub/evalhub
   oc get evalhub -n maas-benchmarks evalhub          # phase Ready
   oc get route -n maas-benchmarks evalhub
   ```

   With SQLite, the job history and the registered provider live in the memory of the Eval Hub
   pod. If the pod restarts, register the provider again (step 4); results of earlier jobs are
   gone, so save the job list after the runs (see "Results"). For a durable history, apply
   `evalhub-postgresql/` instead, with a database `evalhub` and the Secret from
   [`evalhub/db-secret-template.yaml`](evalhub/db-secret-template.yaml). If the PostgreSQL
   namespace restricts ingress with NetworkPolicies, allow TCP 5432 from `maas-benchmarks`.

2. **MaaS API key.** Create a key for the benchmark user (OpenShift AI dashboard or MaaS API),
   then the Secret `maas-api-key` as described in
   [`evalhub/api-key-secret-template.yaml`](evalhub/api-key-secret-template.yaml). If the
   gateway certificate is not signed by a public CA, add `ca_cert`.

3. **Tokenizer through S3.** GuideLLM builds prompts with exact token counts and needs the
   model's tokenizer; the cluster cannot download it. The running model pods have it under
   `/mnt/models`. Copy the five files to the workstation (read-only for the pod):

   ```bash
   oc get pods -n maas-models | grep gemma-4-31b-l40s          # pick a vLLM pod, not the scheduler
   POD=<vllm-pod>
   mkdir -p tokenizer
   for f in tokenizer.json tokenizer_config.json config.json chat_template.jinja generation_config.json; do
     oc exec -n maas-models "$POD" -c main -- cat "/mnt/models/$f" > "tokenizer/$f"
   done
   ls -l tokenizer          # five files, none empty (tokenizer.json is about 32 MB)
   python3 -c 'import json; [json.load(open(f"tokenizer/{f}")) for f in ("tokenizer.json", "tokenizer_config.json", "config.json")]; print("ok")'
   ```

   If a file is empty or the JSON check fails, the `oc exec` stream was cut: copy that file
   again. Then upload the files to `s3://<bucket>/gemma-4-31b/`:

   ```bash
   S3=https://<s3-endpoint>; BUCKET=<bucket>; REGION=<region>
   read -r AK; read -rs SK          # access key ID, then the secret key (not echoed)
   for f in tokenizer/*; do
     curl -sS --fail -o /dev/null -w "%{http_code} $f\n" --aws-sigv4 "aws:amz:$REGION:s3" \
       --user "$AK:$SK" -T "$f" "$S3/$BUCKET/gemma-4-31b/$(basename "$f")"
   done
   ```

   Expected: `200` for each file. Add `--cacert <ca.pem>` if the workstation does not trust the
   S3 certificate. Then create the Secret `test-data-s3` with the same credentials, as described
   in [`test-data-s3/secret-template.yaml`](test-data-s3/secret-template.yaml), and `unset AK SK`.

   The init container of each Eval Hub job trusts only public CAs. If the S3 endpoint uses a
   certificate from a private CA, the jobs fail in the init container with a certificate error
   (to test on the target cluster). Use an `http://` endpoint inside the cluster if the storage
   offers one, or the PVC alternative below.

4. **Register the GuideLLM provider.** The built-in `guidellm` provider references its image by
   tag (`v0.5.0`). Tag references do not resolve through an ImageDigestMirrorSet, and the release
   mirrored here is v0.5.4. Register a provider with the mirrored image by digest; the server
   assigns its ID:

   ```bash
   EH=https://$(oc get route -n maas-benchmarks evalhub -o jsonpath='{.spec.host}')
   TOKEN=$(oc whoami -t)
   curl -sS -X POST "$EH/api/v1/evaluations/providers" \
     -H "Authorization: Bearer $TOKEN" -H "X-Tenant: maas-benchmarks" \
     -H 'Content-Type: application/json' \
     --data @manifests/08-evalhub/runs/provider-guidellm-mirror.json
   ```

   Note `resource.id` in the answer (`<provider-id>`). In OpenShift AI 3.5, a provider ConfigMap
   is mounted into the server but not loaded, so use the API. The provider requests 2 CPUs and
   4 GiB memory per job (limits 4 CPUs and 8 GiB) and no GPU.

5. **Job templates.** Copy [`runs/evalhub-shared-prefix.json`](runs/evalhub-shared-prefix.json)
   and [`runs/evalhub-no-prefix.json`](runs/evalhub-no-prefix.json) to a working directory and
   set the model URL (your gateway host name), `<provider-id>` and `<bucket>`. `@PICKER@` and
   `@RATE@` are filled in per job by the helper below.

### Alternative without S3: tokenizer on a PVC

Without a usable S3 endpoint, put the tokenizer on a PVC and replace `test_data_ref` in both
templates with `{"pvc": {"claim_name": "tokenizers", "sub_path": "gemma-4-31b"}}`.
[`tokenizer/`](tokenizer/) creates the PVC and a Job that copies the files from the ModelCar
image on a GPU node, where the image is already cached (it needs 100m CPU and 128 MiB there):

```bash
oc apply -k manifests/08-evalhub/tokenizer
oc wait -n maas-benchmarks --for=condition=Complete job/copy-tokenizer-gemma-4-31b --timeout=15m
```

The PVC is ReadWriteOnce, so only one job can mount it at a time. Some storage drivers ignore
the pod's fsGroup and leave a new volume writable only by root; the copy then fails with
"permission denied". Check with `oc get csidriver <provisioner> -o jsonpath='{.spec.fsGroupPolicy}'`
(`None` means the driver ignores fsGroup) and use another storage class.

## Run the benchmarks

Helpers, in the shell that runs the jobs:

```bash
EH=https://$(oc get route -n maas-benchmarks evalhub -o jsonpath='{.spec.host}')
TOKEN=$(oc whoami -t)
submit() {          # submit <workload> <picker> <concurrency>: start one job, wait until it ends
  local resp id state
  resp=$(sed -e "s/@PICKER@/$2/g" -e "s/@RATE@/$3/g" "evalhub-$1.json" \
    | curl -sS -X POST "$EH/api/v1/evaluations/jobs" -H "Authorization: Bearer $TOKEN" \
        -H "X-Tenant: maas-benchmarks" -H 'Content-Type: application/json' --data @-)
  id=$(printf '%s' "$resp" | python3 -c 'import sys, json; print(json.load(sys.stdin)["resource"]["id"])' 2>/dev/null) \
    || { echo "rejected: $resp"; return 1; }
  echo "job $id: $1 $2 $3"
  while sleep 15; do
    state=$(curl -sS "$EH/api/v1/evaluations/jobs/$id" -H "Authorization: Bearer $TOKEN" \
      -H "X-Tenant: maas-benchmarks" | python3 -c 'import sys, json; print(json.load(sys.stdin)["status"]["state"])')
    case "$state" in completed|failed|cancelled) echo "job $id: $state"; break;; esac
  done
}
```

Run one job at a time: parallel jobs would load the model together and spoil each other's
results. Per endpoint picker configuration (stage 07), for example:

```bash
submit shared-prefix random 16          # warm-up after the switch, not counted
submit shared-prefix random 4
submit shared-prefix random 8
submit shared-prefix random 16
submit no-prefix random 16              # control
```

Then switch the endpoint picker (stage 07) and run the same list with `intelligent`. Each job
takes about 3 minutes (120 seconds of load, of which the first 20 are warm-up, plus start-up).
The first job on a node also pulls the GuideLLM image, a few minutes more.

## Results

```bash
python3 scripts/benchmarks/evalhub-report.py --save-jobs evalhub-jobs.json
```

The script prints one line per completed job: requests and output tokens per second from Eval
Hub, and TTFT, inter-token latency (TPOT) and request latency at P50 and P99, plus the prefix
cache hit rate, from the vLLM metrics over the measured window of the job. It only reads (Eval
Hub job list, Thanos Querier). Keep `evalhub-jobs.json` and the table as evidence.

The vLLM percentiles start when a request reaches a replica, so they exclude the gateway and
the endpoint picker, which are the same for both configurations. vLLM counts reasoning tokens,
so the values are valid with thinking on.

## Limits of Eval Hub in OpenShift AI 3.5

Verified against the source (see Sources) and on the development cluster:

- **Mean values only**, from the first benchmark of a job: one job per concurrency level, and
  the percentiles from vLLM.
- **No request options.** The adapter does not pass `request_formatter_kwargs` to GuideLLM.
  With a model that thinks by default (Gemma 4 in stage 04), all output tokens are reasoning
  tokens, and GuideLLM measures TTFT and ITL on answer tokens only, so `mean_ttft_ms` and
  `mean_itl_ms` read 0. Requests and tokens per second are valid; use the vLLM percentiles for
  latency. Switching thinking off on the model is not needed.
- **No ramp-up.** All requests of a job start at the same moment. The gateway gives each
  authorization check 200 ms and fails slower ones with HTTP 500 (stage 03, "Authorization
  under load"). On the development cluster, 16 simultaneous requests caused 7 to 8 failed
  requests at the start of a job, and 32 an error storm. Stay at 16 or below, or test more
  Authorino replicas first.
- **30 second limit per request.** Every model request goes through the job sidecar, whose
  HTTP client has a fixed 30 second timeout for the whole streamed response.
- `collections: []` does not remove the default collections; they are not used.

## Optional: plain GuideLLM Job

[`guidellm-job/`](guidellm-job/) runs GuideLLM as a plain Job, without Eval Hub: all concurrency
levels in one run, the full GuideLLM report with percentiles, a ramp-up, and thinking off per
request. It needs the tokenizer on the PVC (alternative above) and the `backend-kwargs` key in
`maas-api-key`. Set `TARGET` in [`guidellm-job/base/job.yaml`](guidellm-job/base/job.yaml) to
your gateway host name, then:

```bash
oc apply -k manifests/08-evalhub/guidellm-job/base          # shared-prefix workload
oc logs -n maas-benchmarks -f job/guidellm-shared-prefix
```

A Job cannot be changed after it is created: for the next run, delete it (the reports stay on
the PVC `benchmark-results`), change `SEED`, and apply again. `guidellm-job/no-prefix/` runs the
control workload. The Job trusts the cluster's CA bundle through `SSL_CERT_FILE` (to test with
an internal CA).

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

The simplified procedure (SQLite, tokenizer through S3 on an ObjectBucketClaim, thinking on,
report script) ran on 16 December 2026 with a short job (shared prefix, concurrency 4, 60
seconds, `intelligent` configuration):

| Req/s | Out tok/s | TTFT P50 / P99 (ms) | ITL P50 / P99 (ms) | Latency P50 / P99 (s) | Failed requests |
|---|---|---|---|---|---|
| 0.41 | 55 | 3,750 / 4,975 | 38 / 1,025 | 8.2 / 14.8 | 0 |

- The init container downloaded the five tokenizer files (30 MB) in about one second.
- Eval Hub reported the job as completed 5 seconds after GuideLLM stopped; the report script
  uses this offset to place the measured window.
- Copying the files with `oc exec ... cat` over an unstable connection once produced an empty
  `config.json`: check the files before the upload, as shown above.

Earlier runs with PostgreSQL and the tokenizer on a PVC, concurrency 16, 120 seconds, thinking
on:

| Scheduler configuration | Requests/s | Output tok/s | Prompt tok/s | Mean TTFT, mean ITL |
|---|---|---|---|---|
| random | 0.29 | 39 | 2,012 | 0 (thinking, see above) |
| intelligent | 0.42 | 57 | 2,883 | 0 (thinking, see above) |

Both jobs had 7 to 8 failed requests at the start (no ramp-up), which lowers the means.

Other observations:

- Pulling the GuideLLM image took about 2 minutes on the first run on a node.
- GuideLLM keeps all requests, including failed ones, in memory until the end of the run.
  With a 4Gi limit, a run was killed (OOM) during an error storm with about 10,000 failed
  requests. The provider and the plain Job now have an 8Gi limit.

## Sources

- `red-hat-data-services/eval-hub`, branch `rhoai-3.5`, commits `99d1b7b` and `c76b59e`:
  `internal/eval_runtime_sidecar/proxy/http_client.go` (model proxy timeout, `ca_cert`),
  `internal/eval_hub/runtimes/k8s/job_builders.go` (S3 init container, no CA mount),
  `cmd/eval_runtime_init/main.go` (S3 download, required Secret keys, path-style URLs),
  `pkg/api/evaluations.go` (`test_data_ref` with `s3` or `pvc`).
- EvalHub CRD of OpenShift AI 3.5.2: `spec.database.type` is `sqlite` or `postgresql`; with
  SQLite, the operator configures an in-memory database (`evalhub-config` ConfigMap).
- `vllm-project/guidellm`, tag `v0.5.3`: `src/guidellm/__main__.py` (CLI options),
  `src/guidellm/data/deserializers/synthetic.py` (synthetic data needs a tokenizer).
