"""Benchmark report and regression check for LLM serving.

Reads the JSON files written by `vllm bench serve --save-result`. It does not generate
load: the benchmark tool does that. This turns its output into a table, and fails a
run that got worse than a stored baseline by more than a tolerance.

  python -m gpuplat.bench report results/bench/
  python -m gpuplat.bench check --baseline base.json --current new.json --tolerance 10

The key names below are the ones vLLM's benchmark is expected to write. They were not
checked against a real result file yet; a missing key is reported, never guessed.
"""
import argparse
import json
import pathlib
import sys

HIGHER_IS_BETTER = ["output_throughput", "request_throughput"]
LOWER_IS_BETTER = ["mean_ttft_ms", "p99_ttft_ms", "mean_tpot_ms", "p99_tpot_ms"]
METRICS = HIGHER_IS_BETTER + LOWER_IS_BETTER
COLUMNS = [("max_concurrency", "Concurrency"), ("completed", "Done"), ("output_throughput", "Output tok/s"),
           ("request_throughput", "Req/s"), ("mean_ttft_ms", "TTFT mean ms"), ("p99_ttft_ms", "TTFT p99 ms"),
           ("mean_tpot_ms", "TPOT mean ms"), ("p99_tpot_ms", "TPOT p99 ms")]


def load_run(path):
    path = pathlib.Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    run = {"file": path.name}
    for key, _ in COLUMNS:
        run[key] = data.get(key)
    return run


def compare(baseline, current, tolerance_percent):
    """Pure. Returns a list of regressions; empty means the run is acceptable.

    A metric missing from either side is a failure: an unchecked metric must not pass.
    """
    problems = []
    for metric in METRICS:
        old, new = baseline.get(metric), current.get(metric)
        if old is None or new is None:
            problems.append({"metric": metric, "reason": "missing", "baseline": old, "current": new})
            continue
        if old == 0:
            continue
        change = (new - old) / old * 100
        worse = -change if metric in HIGHER_IS_BETTER else change
        if worse > tolerance_percent:
            problems.append({"metric": metric, "reason": "regressed", "baseline": old, "current": new,
                             "change_percent": round(change, 1)})
    return problems


def fmt(value):
    if value is None:
        return "missing"
    return f"{value:.1f}" if isinstance(value, float) else str(value)


def to_markdown(runs):
    lines = ["| Run | " + " | ".join(title for _, title in COLUMNS) + " |",
             "|---|" + "---|" * len(COLUMNS)]
    for run in runs:
        lines.append(f"| {run['file']} | " + " | ".join(fmt(run[key]) for key, _ in COLUMNS) + " |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Benchmark report and regression check.")
    sub = parser.add_subparsers(dest="command", required=True)
    report = sub.add_parser("report")
    report.add_argument("directory")
    check = sub.add_parser("check")
    check.add_argument("--baseline", required=True)
    check.add_argument("--current", required=True)
    check.add_argument("--tolerance", type=float, default=10.0, help="percent")
    args = parser.parse_args(argv)

    if args.command == "report":
        runs = [load_run(p) for p in sorted(pathlib.Path(args.directory).glob("*.json"))]
        runs.sort(key=lambda r: (r["file"].rsplit("-c", 1)[0], r["max_concurrency"] or 0))
        print(to_markdown(runs))
        return 0

    problems = compare(load_run(args.baseline), load_run(args.current), args.tolerance)
    for problem in problems:
        print(json.dumps(problem))
    print(f"{'FAIL' if problems else 'PASS'}: {len(problems)} problem(s) at {args.tolerance:.0f}% tolerance")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
