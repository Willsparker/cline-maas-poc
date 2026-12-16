#!/usr/bin/env python3
"""Benchmark report for Eval Hub GuideLLM jobs, with vLLM percentiles from cluster monitoring.

Read-only: lists the jobs of an Eval Hub tenant (HTTP GET) and queries the cluster
monitoring (Thanos Querier) for the measured window of each completed job. Prints one
markdown table and optionally saves the raw job list and the table data as JSON.

Eval Hub in OpenShift AI 3.5 stores only mean values per job. The P50 and P99 values come
from the vLLM histograms of the model replicas. vLLM measures from the moment a request
reaches a replica, so these values exclude the gateway and the endpoint picker. vLLM counts
reasoning tokens, so its TTFT and inter-token latency are valid with thinking on or off.

Needs: oc (logged in), a user who may call the Eval Hub API in the tenant namespace and read
the cluster monitoring (cluster-monitoring-view). Uses only `oc whoami -t` and `oc get route`.

Example:
  python3 scripts/benchmarks/evalhub-report.py --save-jobs evalhub-jobs.json
"""

import argparse
import datetime as dt
import json
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def oc(*args):
    return subprocess.check_output(["oc", *args], text=True).strip()


def route_host(namespace, name):
    return oc("get", "route", name, "-n", namespace, "-o", "jsonpath={.spec.host}")


def get_json(url, token, ctx, headers=None, attempts=4):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", **(headers or {})})
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=30) as resp:
                return json.load(resp)
        except (urllib.error.URLError, TimeoutError) as err:
            # Retry network errors; HTTP errors (401, 403, 404) are not retried.
            if isinstance(err, urllib.error.HTTPError) or attempt == attempts:
                raise
            time.sleep(5 * attempt)


def list_jobs(eh, tenant, token, ctx):
    url, jobs = f"{eh}/api/v1/evaluations/jobs?limit=100", []
    while url:
        page = get_json(url, token, ctx, {"X-Tenant": tenant})
        jobs.extend(page.get("items", []))
        nxt = (page.get("next") or {}).get("href")
        url = urllib.parse.urljoin(eh, nxt) if nxt else None
    return jobs


def parse_time(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def measured_window(job, offset):
    """End time and length (seconds) of the measured part of a GuideLLM job.

    The job reports completed_at a few seconds after GuideLLM stops. The measured part is
    max_seconds minus warmup (GuideLLM counts the warm-up inside max_seconds).
    """
    status = (job.get("status") or {}).get("benchmarks") or [{}]
    completed = status[0].get("completed_at")
    params = (job.get("benchmarks") or [{}])[0].get("parameters", {})
    if not completed:
        return None, None
    length = float(params.get("max_seconds", 120)) - float(params.get("warmup", 0) or 0)
    end = parse_time(completed) - dt.timedelta(seconds=offset)
    return end, max(int(length), 30)


def thanos_value(thanos, token, ctx, query, at):
    url = f"{thanos}/api/v1/query?" + urllib.parse.urlencode({"query": query, "time": f"{at.timestamp():.0f}"})
    result = get_json(url, token, ctx)["data"]["result"]
    if not result:
        return None
    value = float(result[0]["value"][1])
    return None if value != value else value  # NaN when there were no requests


def fmt(value, scale=1.0, digits=0):
    return "n/a" if value is None else f"{value * scale:.{digits}f}"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--tenant", default="maas-benchmarks", help="Eval Hub namespace (tenant)")
    ap.add_argument("--model-namespace", default="maas-models")
    ap.add_argument("--model", default="gemma-4-31b-l40s", help="vLLM model_name label")
    ap.add_argument("--offset", type=float, default=5, help="seconds between GuideLLM end and completed_at")
    ap.add_argument("--cacert", help="CA file for the Eval Hub and Thanos routes (default: system trust)")
    ap.add_argument("--save-jobs", help="write the raw Eval Hub job list to this file")
    ap.add_argument("--save-json", help="write the table data to this file")
    args = ap.parse_args()

    ctx = ssl.create_default_context(cafile=args.cacert)
    token = oc("whoami", "-t")
    eh = "https://" + route_host(args.tenant, "evalhub")
    thanos = "https://" + route_host("openshift-monitoring", "thanos-querier")

    jobs = list_jobs(eh, args.tenant, token, ctx)
    if args.save_jobs:
        with open(args.save_jobs, "w") as f:
            json.dump(jobs, f, indent=1)

    sel = f'namespace="{args.model_namespace}",model_name="{args.model}"'
    rows = []
    for job in sorted(jobs, key=lambda j: (j.get("resource") or {}).get("created_at", "")):
        if (job.get("status") or {}).get("state") != "completed":
            continue
        end, length = measured_window(job, args.offset)
        if end is None:
            continue
        rng = f"[{length}s]"
        metrics = ((job.get("results") or {}).get("benchmarks") or [{}])[0].get("metrics", {})
        params = (job.get("benchmarks") or [{}])[0].get("parameters", {})
        row = {
            "name": job.get("name"),
            "tags": ",".join(job.get("tags") or []),
            "concurrency": params.get("rate"),
            "end": end.isoformat(),
            "window_s": length,
            "requests_per_second": metrics.get("requests_per_second"),
            "output_tokens_per_second": metrics.get("output_tokens_per_second"),
        }
        for key, hist in (("ttft", "time_to_first_token_seconds"),
                          ("itl", "inter_token_latency_seconds"),
                          ("latency", "e2e_request_latency_seconds")):
            for q in ("0.5", "0.99"):
                row[f"{key}_p{q[2:]}"] = thanos_value(
                    thanos, token, ctx,
                    f"histogram_quantile({q}, sum by (le) (increase(vllm:{hist}_bucket{{{sel}}}{rng})))", end)
        row["prefix_hit_rate"] = thanos_value(
            thanos, token, ctx,
            f"sum(increase(vllm:prefix_cache_hits_total{{{sel}}}{rng})) / "
            f"sum(increase(vllm:prefix_cache_queries_total{{{sel}}}{rng}))", end)
        rows.append(row)

    if args.save_json:
        with open(args.save_json, "w") as f:
            json.dump(rows, f, indent=1)

    print("| Job | Concurrency | Req/s | Out tok/s | TTFT P50 / P99 (ms) | ITL P50 / P99 (ms) "
          "| Latency P50 / P99 (s) | Prefix cache hits | End of window (UTC) |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {r['name']} | {r['concurrency']} | {fmt(r['requests_per_second'], digits=2)} "
              f"| {fmt(r['output_tokens_per_second'])} "
              f"| {fmt(r['ttft_p5'], 1000)} / {fmt(r['ttft_p99'], 1000)} "
              f"| {fmt(r['itl_p5'], 1000)} / {fmt(r['itl_p99'], 1000)} "
              f"| {fmt(r['latency_p5'], digits=1)} / {fmt(r['latency_p99'], digits=1)} "
              f"| {fmt(r['prefix_hit_rate'], 100)}% | {r['end'][11:19]} |")
    if not rows:
        print("No completed jobs found.", file=sys.stderr)


if __name__ == "__main__":
    main()
