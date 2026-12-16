#!/usr/bin/env python3
"""Example showback: map exported MaaS token usage to costs per cost center, user and model.

Input: the CSV written by export-usage.sh (one row per cost center, subscription, user and
model). Runs offline, needs no cluster access and only the Python standard library.

Pricing: a price per 1,000 tokens. By default prompt and completion tokens cost the same; set
--prompt-price and --completion-price to price them differently.

Rounding: the cost of each user and model row is rounded to the cent (half up). All totals are
sums of these rounded rows, so the tables always add up.

Examples:
  ./showback.py usage-2026-11.csv --price 1.00 --currency EUR
  ./showback.py usage-2026-11.csv --prompt-price 0.50 --completion-price 2.00 --format csv
"""

import argparse
import csv
import sys
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

UNASSIGNED = "(no cost center)"
CENT = Decimal("0.01")


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("usage_csv", help="CSV from export-usage.sh ('-' for standard input)")
    p.add_argument("--price", type=Decimal, help="price per 1,000 tokens, prompt and completion")
    p.add_argument("--prompt-price", type=Decimal, help="price per 1,000 prompt tokens")
    p.add_argument("--completion-price", type=Decimal, help="price per 1,000 completion tokens")
    p.add_argument("--currency", default="EUR", help="currency label (default: EUR)")
    p.add_argument("--format", choices=("markdown", "csv"), default="markdown",
                   help="markdown: summary tables; csv: one costed row per user and model")
    a = p.parse_args()
    a.prompt_price = a.prompt_price if a.prompt_price is not None else a.price
    a.completion_price = a.completion_price if a.completion_price is not None else a.price
    if a.prompt_price is None or a.completion_price is None:
        p.error("set --price, or both --prompt-price and --completion-price")
    a.prompt_price = show_cents(a.prompt_price)
    a.completion_price = show_cents(a.completion_price)
    return a


def show_cents(price):
    """Print 1 as 1.00; keep prices with more than two decimals as given."""
    return price.quantize(CENT) if price == price.quantize(CENT) else price


def read_usage(path):
    f = sys.stdin if path == "-" else open(path, newline="")
    with f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["cost_center"] = r["cost_center"] or UNASSIGNED
        for k in ("requests", "prompt_tokens", "completion_tokens"):
            r[k] = int(r[k])
        r["total_tokens"] = r["prompt_tokens"] + r["completion_tokens"]
    return rows


def add_costs(rows, prompt_price, completion_price):
    for r in rows:
        cost = (r["prompt_tokens"] * prompt_price + r["completion_tokens"] * completion_price) / 1000
        r["cost"] = cost.quantize(CENT, rounding=ROUND_HALF_UP)


def group(rows, *keys):
    out = defaultdict(lambda: {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0,
                               "total_tokens": 0, "cost": Decimal(0)})
    for r in rows:
        g = out[tuple(r[k] for k in keys)]
        for k in ("requests", "prompt_tokens", "completion_tokens", "total_tokens", "cost"):
            g[k] += r[k]
    return out


def n(v):
    return f"{v:,}"


def money(v):
    return f"{v:,.2f}"


def share(part, whole):
    return f"{(part / whole * 100):.1f} %" if whole else "0.0 %"


def table(header, rows):
    lines = ["| " + " | ".join(header) + " |",
             "|" + "|".join("---" if i < header_text_cols(header) else "---:" for i in range(len(header))) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def header_text_cols(header):
    # Left-align the leading text columns, right-align the numbers.
    return sum(1 for h in header if h in ("Cost center", "User", "Model", "Subscription"))


def markdown(rows, a):
    cur = a.currency
    total = group(rows)[()]
    periods = sorted({(r.get("period_start", ""), r.get("period_end", "")) for r in rows})
    out = []
    if len(periods) == 1 and periods[0][0]:
        out.append(f"Period: {periods[0][0]} to {periods[0][1]} (end exclusive)  ")
    if a.prompt_price == a.completion_price:
        out.append(f"Price: {a.prompt_price} {cur} per 1,000 tokens (prompt and completion)\n")
    else:
        out.append(f"Price: {a.prompt_price} {cur} per 1,000 prompt tokens, "
                   f"{a.completion_price} {cur} per 1,000 completion tokens\n")

    out.append("Per cost center:\n")
    by_cc = group(rows, "cost_center")
    out.append(table(
        ["Cost center", "Users", "Requests", "Prompt tokens", "Completion tokens", "Total tokens", f"Cost ({cur})", "Share"],
        [[cc, str(len({r["user"] for r in rows if r["cost_center"] == cc})), n(g["requests"]),
          n(g["prompt_tokens"]), n(g["completion_tokens"]), n(g["total_tokens"]), money(g["cost"]),
          share(g["cost"], total["cost"])]
         for (cc,), g in sorted(by_cc.items(), key=lambda kv: -kv[1]["cost"])]
        + [["**Total**", str(len({r["user"] for r in rows})), n(total["requests"]), n(total["prompt_tokens"]),
            n(total["completion_tokens"]), n(total["total_tokens"]), f"**{money(total['cost'])}**", "100.0 %"]]))

    out.append("\nPer user and model:\n")
    out.append(table(
        ["Cost center", "User", "Model", "Requests", "Total tokens", f"Cost ({cur})"],
        [[r["cost_center"], r["user"], r["model"], n(r["requests"]), n(r["total_tokens"]), money(r["cost"])]
         for r in sorted(rows, key=lambda r: (r["cost_center"], r["user"], r["model"]))]))

    out.append("\nPer model:\n")
    by_model = group(rows, "model")
    out.append(table(
        ["Model", "Requests", "Total tokens", "Tokens per request", f"Cost ({cur})", "Share"],
        [[m, n(g["requests"]), n(g["total_tokens"]),
          n(round(g["total_tokens"] / g["requests"])) if g["requests"] else "0",
          money(g["cost"]), share(g["cost"], total["cost"])]
         for (m,), g in sorted(by_model.items(), key=lambda kv: -kv[1]["cost"])]))

    prompt_share = share(total["prompt_tokens"], total["total_tokens"])
    out.append(f"\nPrompt tokens are {prompt_share} of all tokens.")
    return "\n".join(out) + "\n"


def to_csv(rows, a):
    w = csv.writer(sys.stdout, lineterminator="\n")
    w.writerow(["period_start", "period_end", "cost_center", "subscription", "user", "model", "requests",
                "prompt_tokens", "completion_tokens", "total_tokens", "prompt_price_per_1k",
                "completion_price_per_1k", "currency", "cost"])
    for r in sorted(rows, key=lambda r: (r["cost_center"], r["user"], r["model"])):
        w.writerow([r.get("period_start", ""), r.get("period_end", ""), r["cost_center"], r["subscription"],
                    r["user"], r["model"], r["requests"], r["prompt_tokens"], r["completion_tokens"],
                    r["total_tokens"], a.prompt_price, a.completion_price, a.currency, r["cost"]])


def main():
    a = parse_args()
    rows = read_usage(a.usage_csv)
    skipped = [r for r in rows if r["total_tokens"] == 0]
    rows = [r for r in rows if r["total_tokens"] > 0]
    if skipped:
        print(f"Left out {len(skipped)} row(s) without tokens ({sum(r['requests'] for r in skipped)} requests).",
              file=sys.stderr)
    add_costs(rows, a.prompt_price, a.completion_price)
    if a.format == "csv":
        to_csv(rows, a)
    else:
        sys.stdout.write(markdown(rows, a))


if __name__ == "__main__":
    main()
