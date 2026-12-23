"""Idle-GPU cost view: GPU-hours allocated versus used, per team, priced.

"Allocated" means a pod held the GPU. "Used" weights each sample by utilisation, so a
GPU held for an hour at 10% counts as 0.1 used GPU-hours. The gap is what a team paid
for and did not use.
"""
import argparse
import json
import pathlib
import sys
import time

from gpuplat import prom


def gpu_hours(series, step_seconds):
    """Pure. {(namespace, model): {"allocated_hours", "used_hours"}} from utilisation series."""
    totals = {}
    for entry in series:
        row = totals.setdefault((entry["namespace"], entry["model"]), {"allocated_hours": 0.0, "used_hours": 0.0})
        for _, util in entry["samples"]:
            row["allocated_hours"] += step_seconds / 3600
            row["used_hours"] += step_seconds / 3600 * min(max(util, 0.0), 100.0) / 100
    return totals


def price(totals, prices):
    """Pure. Add idle hours and cost. `prices` maps GPU model name to price per GPU-hour."""
    rows = []
    for (namespace, model), row in sorted(totals.items()):
        if model not in prices:
            raise KeyError(f"no price for GPU model {model!r}; add it to the price file")
        idle = row["allocated_hours"] - row["used_hours"]
        rows.append({
            "team": namespace, "gpu": model,
            "allocated_hours": row["allocated_hours"], "used_hours": row["used_hours"], "idle_hours": idle,
            "used_percent": 100 * row["used_hours"] / row["allocated_hours"] if row["allocated_hours"] else 0.0,
            "allocated_cost": row["allocated_hours"] * prices[model],
            "idle_cost": idle * prices[model],
        })
    return rows


def to_markdown(rows, currency="USD"):
    lines = [f"| Team | GPU | Allocated GPU-h | Used GPU-h | Used % | Idle GPU-h | Idle cost ({currency}) |",
             "|---|---|---|---|---|---|---|"]
    for row in rows:
        lines.append(f"| {row['team']} | {row['gpu']} | {row['allocated_hours']:.3f} | {row['used_hours']:.3f} | "
                     f"{row['used_percent']:.0f}% | {row['idle_hours']:.3f} | {row['idle_cost']:.4f} |")
    return "\n".join(lines)


def load_prices(path):
    data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    return data["price_per_gpu_hour"], data.get("currency", "USD")


def main(argv=None):
    parser = argparse.ArgumentParser(description="GPU-hours allocated vs used per team, priced.")
    parser.add_argument("--kubeconfig", required=True)
    parser.add_argument("--prometheus")
    parser.add_argument("--hours", type=float, default=24 * 7)
    parser.add_argument("--step", type=int, default=60)
    parser.add_argument("--prices", default="config/gpu-prices.json")
    args = parser.parse_args(argv)

    fetch = prom.http_fetcher(args.prometheus) if args.prometheus else prom.kubectl_fetcher(args.kubeconfig)
    now = time.time()
    series = prom.gpu_util_series(fetch, now - args.hours * 3600, now, args.step)
    prices, currency = load_prices(args.prices)
    print(to_markdown(price(gpu_hours(series, args.step), prices), currency))
    return 0


if __name__ == "__main__":
    sys.exit(main())
