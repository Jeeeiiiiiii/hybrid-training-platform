"""The idle-GPU rule: a pod that holds GPUs but does not use them gets flagged, then reclaimed.

Rule: every GPU the pod holds stayed below THRESHOLD percent utilisation for the whole
WINDOW, and the pod held it for (nearly) the whole window. A pod that just started is
never idle: it has not been watched for long enough.

Actions, in order of severity:
  flag     annotate the pod (visible to its owner, nothing stops)
  reclaim  if a Kueue Workload owns the pod, deactivate it: the Job is suspended, its
           GPUs go back to the pool, and the owner can reactivate it. Otherwise delete the pod.
Every action is appended to a JSON-lines log.
"""
import argparse
import datetime as dt
import json
import pathlib
import subprocess
import sys
import time

from gpuplat import prom

FLAG_ANNOTATION = "gpu-platform/idle-since"


def find_idle(series, now, window_seconds, threshold, step_seconds, min_coverage=0.9):
    """Pure rule. Returns one finding per idle pod, sorted by namespace and pod."""
    by_pod = {}
    for entry in series:
        by_pod.setdefault((entry["namespace"], entry["pod"]), []).append(entry)

    findings = []
    expected = window_seconds / step_seconds
    for (namespace, pod), gpus in by_pod.items():
        peaks = []
        for gpu in gpus:
            recent = [util for t, util in gpu["samples"] if now - window_seconds <= t <= now]
            if len(recent) < min_coverage * expected:
                peaks = None  # not watched for the whole window yet
                break
            peaks.append(max(recent))
        if peaks and max(peaks) < threshold:
            findings.append({
                "namespace": namespace, "pod": pod, "gpus": len(gpus), "model": gpus[0]["model"],
                "peak_util_percent": max(peaks), "window_seconds": window_seconds, "threshold_percent": threshold,
            })
    return sorted(findings, key=lambda f: (f["namespace"], f["pod"]))


class Cluster:
    def __init__(self, kubeconfig):
        self.kubeconfig = str(kubeconfig)

    def kubectl(self, *args):
        return subprocess.run(["kubectl", "--kubeconfig", self.kubeconfig, *args],
                              capture_output=True, text=True, check=True).stdout

    def flag(self, finding):
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.kubectl("annotate", "pod", finding["pod"], "-n", finding["namespace"],
                     f"{FLAG_ANNOTATION}={stamp}", "--overwrite")
        return "flagged"

    def owning_workload(self, finding):
        pod = json.loads(self.kubectl("get", "pod", finding["pod"], "-n", finding["namespace"], "-o", "json"))
        jobs = [ref["name"] for ref in pod["metadata"].get("ownerReferences", []) if ref["kind"] == "Job"]
        if not jobs:
            return None
        workloads = json.loads(self.kubectl("get", "workloads.kueue.x-k8s.io", "-n", finding["namespace"], "-o", "json"))
        for workload in workloads["items"]:
            if any(ref.get("name") == jobs[0] for ref in workload["metadata"].get("ownerReferences", [])):
                return workload["metadata"]["name"]
        return None

    def reclaim(self, finding):
        workload = self.owning_workload(finding)
        if workload:
            self.kubectl("patch", "workloads.kueue.x-k8s.io", workload, "-n", finding["namespace"],
                         "--type=merge", "-p", '{"spec":{"active":false}}')
            return f"deactivated workload {workload}"
        self.kubectl("delete", "pod", finding["pod"], "-n", finding["namespace"], "--wait=false")
        return "deleted pod"


def apply_rule(findings, cluster, action, log_path):
    """Act on findings and append each action to the log. Returns the log records."""
    records = []
    for finding in findings:
        outcome = "reported only"
        if action in ("flag", "reclaim"):
            outcome = cluster.flag(finding)
        if action == "reclaim":
            outcome = cluster.reclaim(finding)
        records.append({"time": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                        "action": action, "outcome": outcome, **finding})
    if records and log_path:
        path = pathlib.Path(log_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record) + "\n")
    return records


def main(argv=None):
    parser = argparse.ArgumentParser(description="Find pods holding idle GPUs.")
    parser.add_argument("--kubeconfig", required=True)
    parser.add_argument("--prometheus", help="http URL; default is the in-cluster service through the API proxy")
    parser.add_argument("--threshold", type=float, default=5.0, help="percent utilisation")
    parser.add_argument("--window", type=int, default=1800, help="seconds")
    parser.add_argument("--step", type=int, default=15, help="seconds between samples")
    parser.add_argument("--action", choices=["report", "flag", "reclaim"], default="report")
    parser.add_argument("--log", default=".local/idle-actions.jsonl")
    args = parser.parse_args(argv)

    fetch = prom.http_fetcher(args.prometheus) if args.prometheus else prom.kubectl_fetcher(args.kubeconfig)
    now = time.time()
    series = prom.gpu_util_series(fetch, now - args.window, now, args.step)
    findings = find_idle(series, now, args.window, args.threshold, args.step)
    for record in apply_rule(findings, Cluster(args.kubeconfig), args.action, args.log):
        print(json.dumps(record))
    return 0


if __name__ == "__main__":
    sys.exit(main())
