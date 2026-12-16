# Usage export and showback

Map the token usage of MaaS to costs per cost center, user and model, for a price per 1,000
tokens that you choose. Two steps:

| File | What it does | Needs the cluster |
|---|---|---|
| [`export-usage.sh`](export-usage.sh) | Exports one period of usage from the MaaS usage logs to CSV | yes, read-only |
| [`showback.py`](showback.py) | Applies the price and prints the cost tables (Markdown) or a costed CSV | no |
| [`sample-usage.csv`](sample-usage.csv) | Synthetic usage for one month, used in the worked example below | no |

The price in this README is **hypothetical: 1 EUR per 1,000 tokens** (1,000 EUR per million
tokens). Real prices are an internal decision; see [Choosing a price](#choosing-a-price).

## Where the numbers come from

- **Tokens per user, subscription and model:** the MaaS usage logs in the LokiStack `usage`
  (stage 06). Every inference request writes one record with `user_id`, `subscription`, `model`,
  `response_code` and `tokens_prompt`, `tokens_completion`, `tokens_total`. The export sums them
  over the period with LogQL and keeps successful requests (HTTP 200) only. Failed requests carry
  no tokens. Some successful requests are logged with `-` instead of token counts (see
  [Limitations](#limitations)); the export counts them as requests, skips their tokens and prints
  a warning per user and model.
- **Cost center per subscription:** `spec.tokenMetadata.costCenter` of each `MaaSSubscription`
  (stage 05), read with `oc get` at export time. The usage logs carry the subscription name but
  not the cost center.
- **Why not the Prometheus metrics:** the Limitador counter `authorized_hits_total` has the labels
  `cost_center`, `subscription`, `model` and `user` and suits dashboards. For a statement it is
  less suitable: `increase()` extrapolates, returns fractions, and returns 0 for a series with a
  single sample. The usage logs are exact. For a dashboard:

  ```promql
  sum by (cost_center, user, model) (increase(authorized_hits_total{cost_center!=""}[30d]))
  ```

## Run it

Export (as a user who can read application logs in the MaaS monitoring namespace, logged in with
a token):

```bash
./export-usage.sh --start 2026-11-01 --end 2026-12-01 > usage-2026-11.csv
```

The period runs from 00:00 UTC on `--start` to 00:00 UTC on `--end` (exclusive), at most one
month per run (the default LokiStack query limit is 721 hours). Options: `--maas-namespace`,
`--monitoring-namespace` (default from the ConfigMap `maas-parameters`), `--cacert FILE` for a
route certificate signed by an internal CA.

Cost tables:

```bash
./showback.py usage-2026-11.csv --price 1.00 --currency EUR              # Markdown tables
./showback.py usage-2026-11.csv --price 1.00 --format csv > costs.csv    # for a spreadsheet
./showback.py usage-2026-11.csv --prompt-price 0.50 --completion-price 2.00
```

Rules applied by `showback.py`:

- cost of a row = (prompt tokens x prompt price + completion tokens x completion price) / 1,000;
- each user and model row is rounded to the cent (half up), and every total is the sum of the
  rounded rows, so the tables add up;
- usage of a subscription without a cost center (for example one deleted since) is reported as
  `(no cost center)`, not dropped;
- rows without tokens are left out, with a note on standard error.

## Worked example: 1 EUR per 1,000 tokens

Input: [`sample-usage.csv`](sample-usage.csv), a synthetic month for the example groups of stage 05
(`admins`, `team-a`, `team-b`) and both models. The token volumes follow what a coding agent
produces: about 27,000 tokens per request, almost all of them prompt tokens.

```bash
./showback.py sample-usage.csv --price 1.00 --currency EUR
```

Period: 2026-11-01 to 2026-12-01 (end exclusive). Price: 1.00 EUR per 1,000 tokens (prompt and
completion).

Per cost center:

| Cost center | Users | Requests | Prompt tokens | Completion tokens | Total tokens | Cost (EUR) | Share |
|---|---:|---:|---:|---:|---:|---:|---:|
| team-a | 3 | 2,420 | 67,392,900 | 1,079,300 | 68,472,200 | 68,472.20 | 88.0 % |
| team-b | 2 | 275 | 6,397,900 | 121,900 | 6,519,800 | 6,519.80 | 8.4 % |
| admins | 1 | 125 | 2,718,700 | 79,150 | 2,797,850 | 2,797.85 | 3.6 % |
| **Total** | 6 | 2,820 | 76,509,500 | 1,280,350 | 77,789,850 | **77,789.85** | 100.0 % |

Per user and model:

| Cost center | User | Model | Requests | Total tokens | Cost (EUR) |
|---|---|---|---:|---:|---:|
| admins | admin-1 | gemma-4-31b | 85 | 1,953,650 | 1,953.65 |
| admins | admin-1 | gpt-oss-120b | 40 | 844,200 | 844.20 |
| team-a | user-a1 | gemma-4-31b | 1,210 | 35,352,800 | 35,352.80 |
| team-a | user-a1 | gpt-oss-120b | 260 | 7,055,800 | 7,055.80 |
| team-a | user-a2 | gemma-4-31b | 640 | 17,464,500 | 17,464.50 |
| team-a | user-a3 | gpt-oss-120b | 310 | 8,599,100 | 8,599.10 |
| team-b | user-b1 | gemma-4-31b | 150 | 3,666,000 | 3,666.00 |
| team-b | user-b2 | gemma-4-31b | 95 | 2,179,600 | 2,179.60 |
| team-b | user-b2 | gpt-oss-120b | 30 | 674,200 | 674.20 |

Per model:

| Model | Requests | Total tokens | Tokens per request | Cost (EUR) | Share |
|---|---:|---:|---:|---:|---:|
| gemma-4-31b | 2,180 | 60,616,550 | 27,806 | 60,616.55 | 77.9 % |
| gpt-oss-120b | 640 | 17,173,300 | 26,833 | 17,173.30 | 22.1 % |

Prompt tokens are 98.4 % of all tokens.

One row by hand: `user-a1` on `gemma-4-31b` used 34,870,500 prompt and 482,300 completion
tokens. (34,870,500 + 482,300) / 1,000 x 1.00 EUR = 35,352.80 EUR.

What the example shows:

- **A single agent request costs about 28 EUR at this price.** Cline sends the whole conversation,
  the open files and the tool definitions with every request. The price per 1,000 tokens
  therefore needs to be far lower than this example, or the statement will be dominated by a
  few heavy users (here `user-a1` alone is 54.5 % of the month).
- **Prompt tokens drive the cost.** With 98.4 % prompt tokens, a split price changes the result
  much more than the completion price. With 0.50 EUR per 1,000 prompt tokens and 2.00 EUR per
  1,000 completion tokens the same month costs 40,815.45 EUR instead of 77,789.85 EUR.
- **Cost centers follow subscriptions.** Every API key is bound to one subscription when it is
  created (stage 05), so a user's usage lands on the cost center of that subscription. A user
  with keys for two subscriptions appears under both.

## Choosing a price

A price that recovers the platform cost:

```text
price per 1,000 tokens = platform cost of the period / (tokens in the period / 1,000)
```

With the sample month (77,789,850 tokens), every 10,000 EUR of monthly platform cost (GPU nodes,
licences, operations) corresponds to 10,000 / 77,789.85 = 0.13 EUR per 1,000 tokens. The price
falls as usage grows on the same hardware. A split price can reflect that vLLM processes prompt
tokens much faster per token than it generates completion tokens; measure both with the
benchmarks of stage 08 before you set a ratio.

## Checked on the development cluster

On 16 December 2026 `export-usage.sh` ran against the development cluster (OpenShift AI 3.5.2,
Connectivity Link 1.4.4, model `gemma-4-31b-l40s`) for 9 to 17 December:

- The export listed every user, subscription and model with requests and tokens. For every row
  the total matched the Limitador counter `authorized_hits_total` with the same `subscription`
  and `user` labels exactly (for example 10,567,346 prompt plus 147,852 completion tokens =
  10,715,198 on both sides for one test user).
- Usage of two temporary test subscriptions, deleted since, appeared as `(no cost center)`.
- Four requests to a model path in a different format (`publishers/maas-models/models/...`)
  returned HTTP 200 with 0 tokens. `showback.py` left them out.
- Prompt tokens were 98.4 % of all tokens, about 23,000 tokens per request.

A second run on the same day for 9 to 19 December first failed with
`curl: (22) The requested URL returned error: 400`. Loki rejected the sum because 60 new records
had `tokens_prompt="-"` (`SampleExtractionErr`, `strconv.ParseFloat: parsing "-"`). The script
now skips such records (`| unwrap ... | __error__=""`), warns about them, and prints the Loki
error message if a query still fails. After the fix the totals again matched the Limitador
counters exactly for every user, so Limitador had not counted these requests either.

## Limitations

- **Requests without token counts.** Some successful chat completions are logged with `-` as
  token counts and are not counted by Limitador either: they are not charged, and they do not
  count against the token limits. The likely cause is a streamed request without
  `stream_options.include_usage` (to test: send one streamed request without it and expect one
  record with `-`). The export warns with the number of such requests per user and model.
- **No breakdown per API key.** `key_id` and `key_name` are `-` in the usage logs with
  Connectivity Link 1.4.4 (see [the development cluster reference](../../reference/dev-cluster/README.md)).
- **Cost center at export time.** If `tokenMetadata.costCenter` changed during the period, the
  current value applies to the whole period.
- **Retention.** The export sees only what the LokiStack still holds. Export each month before it
  expires, and keep the CSV.
- **Guarded model (stage 09).** The guarded endpoint reports no token usage. All tokens of the
  guarded path (topic checks and model calls) are counted under the technical account of the
  subscription `guardrails-service`, cost center `guardrails`, not under the users who sent the
  requests.
