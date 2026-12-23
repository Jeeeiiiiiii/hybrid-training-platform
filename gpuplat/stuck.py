"""Find jobs that Kueue admitted but no node can run.

Kueue admits a job when the team has QUOTA. Quota is a number in a ClusterQueue; it
does not know whether the GPUs behind it still exist. When a GPU node fails, a job can
be admitted (its quota held, so nobody else gets it) while its pod waits forever as
Unschedulable. Kueue's own dashboards show nothing wrong.

This check reports every admitted workload whose pod has been Unschedulable for longer
than a threshold, with the scheduler's reason. Exit code 1 when it finds any, so it can
run as an alert or a cron check.

  python -m gpuplat.stuck --kubeconfig .local/kubeconfig.yaml --threshold 60
"""
import argparse
import datetime as dt
import json
import subprocess
import sys


def _ts(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _condition(obj, kind):
    for cond in obj.get("status", {}).get("conditions", []) or []:
        if cond.get("type") == kind:
            return cond
    return None


def find_stuck(workloads, pods, now, threshold_seconds):
    """Pure. Admitted workloads whose job pod is Unschedulable for at least the threshold."""
    jobs = {}
    for workload in workloads:
        admitted = _condition(workload, "Admitted")
        if not admitted or admitted.get("status") != "True":
            continue
        for ref in workload["metadata"].get("ownerReferences", []):
            if ref.get("kind") == "Job":
                jobs[(workload["metadata"]["namespace"], ref["name"])] = workload["metadata"]["name"]

    findings = []
    for pod in pods:
        meta = pod["metadata"]
        labels = meta.get("labels", {})
        job = labels.get("batch.kubernetes.io/job-name") or labels.get("job-name")
        key = (meta["namespace"], job)
        if key not in jobs or meta.get("deletionTimestamp") or pod["spec"].get("nodeName"):
            continue
        scheduled = _condition(pod, "PodScheduled")
        if not scheduled or scheduled.get("status") != "False" or scheduled.get("reason") != "Unschedulable":
            continue
        waiting = now - _ts(scheduled.get("lastTransitionTime") or meta["creationTimestamp"])
        if waiting >= threshold_seconds:
            findings.append({
                "namespace": meta["namespace"], "job": job, "workload": jobs[key], "pod": meta["name"],
                "unschedulable_seconds": round(waiting), "reason": scheduled.get("message", ""),
            })
    return sorted(findings, key=lambda f: (f["namespace"], f["job"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Admitted by Kueue, but no node can run it.")
    parser.add_argument("--kubeconfig", required=True)
    parser.add_argument("--threshold", type=int, default=300, help="seconds unschedulable before reporting")
    args = parser.parse_args(argv)

    def get(*kind):
        out = subprocess.run(["kubectl", "--kubeconfig", args.kubeconfig, "get", *kind, "-A", "-o", "json"],
                             capture_output=True, text=True, check=True).stdout
        return json.loads(out)["items"]

    findings = find_stuck(get("workloads.kueue.x-k8s.io"), get("pods", "--field-selector=status.phase=Pending"),
                          dt.datetime.now(dt.timezone.utc).timestamp(), args.threshold)
    for finding in findings:
        print(json.dumps(finding))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
