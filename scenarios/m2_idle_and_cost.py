"""M2 logic check: the idle-GPU rule and the cost view, end to end.

Story
  1. Team A runs a busy training job. Team B opens a "notebook" that holds a GPU and does nothing.
  2. Too early, the rule finds nothing: a pod is not idle until it was watched for a full window.
  3. After the window the rule finds the notebook and only the notebook.
  4. flag annotates it. reclaim deactivates its Kueue workload: the GPU returns to the pool,
     the Job still exists and can be reactivated. Every action is logged.
  5. The cost view shows team B paid for GPU time it did not use.

Run:  python -P scenarios/m2_idle_and_cost.py
This checks LOGIC ONLY. Utilisation here is a number set by an annotation on simulated
GPUs, so the hours and costs in the output are not results to quote.
"""
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gpuplat import cost, idle, prom  # noqa: E402

KUBECONFIG = pathlib.Path(os.environ.get("GPU_LAB_KUBECONFIG", ROOT / ".local" / "kubeconfig.yaml"))
RESULT = ROOT / "docs" / "results" / "m2-idle-and-cost.md"
LOG = ROOT / ".local" / "idle-actions.jsonl"
IMAGE = "python:3.12-slim"
# The Kueue flavor (GPU pool) the jobs use, and the node label that selects its nodes.
# Both can be overridden so the same scenario runs on a real-GPU cluster.
POOL = os.environ.get("GPU_LAB_FLAVOR", "large")
POOL_LABEL = dict([os.environ.get("GPU_LAB_NODE_LABEL", "run.ai/simulated-gpu-node-pool=a100-sim").split("=", 1)])
WINDOW, STEP, THRESHOLD = 120, 5, 5.0

checks = []


def kubectl(*args, stdin=None, check=True):
    proc = subprocess.run(["kubectl", "--kubeconfig", str(KUBECONFIG), *args],
                          input=stdin, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)}: {proc.stderr.strip()}")
    return proc.stdout


def get(*args):
    return json.loads(kubectl("get", *args, "-o", "json"))


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""), flush=True)


def wait_for(what, fn, timeout=240, interval=2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    raise TimeoutError(f"timed out waiting for {what}")


def job(ns, name, gpus, command, utilisation, env=None):
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": name, "namespace": ns,
                     "labels": {"kueue.x-k8s.io/queue-name": "gpu", "kueue.x-k8s.io/priority-class": "standard"}},
        "spec": {"backoffLimit": 0, "template": {
            "metadata": {"annotations": {"run.ai/simulated-gpu-utilization": utilisation}},
            "spec": {
                "restartPolicy": "Never", "terminationGracePeriodSeconds": 5,
                "nodeSelector": POOL_LABEL,
                "containers": [{
                    "name": "main", "image": IMAGE, "imagePullPolicy": "IfNotPresent", "command": command,
                    "env": [{"name": k, "value": v} for k, v in (env or {}).items()],
                    "resources": {"requests": {"cpu": "100m", "memory": "64Mi"}, "limits": {"nvidia.com/gpu": str(gpus)}},
                    "volumeMounts": [{"name": "ckpt", "mountPath": "/ckpt"}, {"name": "app", "mountPath": "/app"}],
                }],
                "volumes": [{"name": "ckpt", "emptyDir": {}}, {"name": "app", "configMap": {"name": "train-script"}}],
            }}},
    }


def running_pod(ns, name):
    for pod in get("pods", "-n", ns, "-l", f"job-name={name}")["items"]:
        state = (pod["status"].get("containerStatuses") or [{}])[0].get("state", {})
        if "running" in state and not pod["metadata"].get("deletionTimestamp"):
            return pod
    return None


def team_gpus_in_use(cluster_queue):
    status = get("clusterqueues.kueue.x-k8s.io", cluster_queue).get("status", {})
    for flavor in status.get("flavorsUsage", []):
        if flavor["name"] == POOL:
            for res in flavor["resources"]:
                if res["name"] == "nvidia.com/gpu":
                    return int(res.get("total", 0))
    return 0


def findings_now(fetch):
    now = time.time()
    series = prom.gpu_util_series(fetch, now - WINDOW, now, STEP)
    return idle.find_idle(series, now, WINDOW, THRESHOLD, STEP), series


def cleanup():
    for ns in ("team-a", "team-b"):
        kubectl("delete", "jobs", "--all", "-n", ns, "--wait=true", "--timeout=90s", check=False)


def main():
    started = dt.datetime.now(dt.timezone.utc)
    cleanup()
    LOG.unlink(missing_ok=True)
    for ns in ("team-a", "team-b"):
        manifest = kubectl("create", "configmap", "train-script", "-n", ns,
                           f"--from-file=train.py={ROOT / 'jobs' / 'train.py'}", "--dry-run=client", "-o", "json")
        kubectl("apply", "-f", "-", stdin=manifest)
    fetch = prom.kubectl_fetcher(KUBECONFIG)
    cluster = idle.Cluster(KUBECONFIG)

    kubectl("apply", "-f", "-", stdin=json.dumps(job(
        "team-a", "train-busy", 2, ["python", "-u", "/app/train.py"], "70-95",
        {"TOTAL_STEPS": "1600", "STEP_SECONDS": "0.25"})))
    kubectl("apply", "-f", "-", stdin=json.dumps(job("team-b", "notebook", 1, ["sleep", "3600"], "0-2")))
    wait_for("busy job running", lambda: running_pod("team-a", "train-busy"))
    notebook_pod = wait_for("notebook running", lambda: running_pod("team-b", "notebook"))["metadata"]["name"]
    t0 = time.time()
    check("busy job (team A, 2 GPUs) and idle notebook (team B, 1 GPU) are running", True)

    time.sleep(30)
    early, _ = findings_now(fetch)
    check("after 30 s nothing is flagged: a pod is not idle until watched for a full window", early == [],
          f"{len(early)} findings")

    time.sleep(max(0, WINDOW + 15 - (time.time() - t0)))
    found, _ = wait_for("idle finding", lambda: (lambda r: r if r[0] else None)(findings_now(fetch)), timeout=90, interval=5)
    names = [(f["namespace"], f["pod"]) for f in found]
    check("after the window the rule finds the notebook and only the notebook", names == [("team-b", notebook_pod)],
          f"found {names}, peak {found[0]['peak_util_percent']:.0f}% over {WINDOW}s (threshold {THRESHOLD:.0f}%)")

    idle.apply_rule(found, cluster, "flag", LOG)
    annotations = get("pod", notebook_pod, "-n", "team-b")["metadata"].get("annotations", {})
    check("flag: the notebook pod is annotated, and still running", idle.FLAG_ANNOTATION in annotations
          and running_pod("team-b", "notebook") is not None, f"{idle.FLAG_ANNOTATION}={annotations.get(idle.FLAG_ANNOTATION)}")

    before = team_gpus_in_use("team-b")
    records = idle.apply_rule(found, cluster, "reclaim", LOG)
    wait_for("notebook pod gone", lambda: not get("pods", "-n", "team-b", "-l", "job-name=notebook")["items"], timeout=90)
    after = wait_for("quota released", lambda: (team_gpus_in_use("team-b") == 0) or None, timeout=60) and 0
    check("reclaim: the notebook's GPU is back in the pool", before == 1 and after == 0,
          f"team B GPUs in use {before} -> {after}; {records[0]['outcome']}")
    notebook_job = get("job", "notebook", "-n", "team-b")
    check("reclaim is reversible: the Job still exists, suspended, not deleted or failed",
          notebook_job["spec"].get("suspend") is True and not notebook_job["status"].get("failed"))
    check("the busy job was not touched", running_pod("team-a", "train-busy") is not None
          and idle.FLAG_ANNOTATION not in running_pod("team-a", "train-busy")["metadata"].get("annotations", {}))
    logged = [json.loads(line) for line in LOG.read_text(encoding="utf-8").splitlines()]
    check("both actions are in the log", [r["action"] for r in logged] == ["flag", "reclaim"]
          and all(r["pod"] == notebook_pod for r in logged))

    now = time.time()
    series = prom.gpu_util_series(fetch, t0, now, STEP)
    prices, currency = cost.load_prices(ROOT / "config" / "gpu-prices.json")
    rows = cost.price(cost.gpu_hours(series, STEP), prices)
    by_team = {row["team"]: row for row in rows}
    a, b = by_team.get("team-a"), by_team.get("team-b")
    check("cost view: team B's GPU time is almost all idle, team A's is mostly used",
          bool(a and b) and b["used_percent"] < THRESHOLD and a["used_percent"] > 60 and b["idle_cost"] > 0,
          f"team A used {a['used_percent']:.0f}%, team B used {b['used_percent']:.0f}%" if a and b else str(rows))

    passed = sum(1 for _, ok, _ in checks if ok)
    lines = [
        "# M2 logic check: idle-GPU rule and cost view",
        "",
        f"Run at {started:%Y-%m-%d %H:%M} UTC on a kind cluster with **simulated GPUs**. Utilisation is a number set "
        "by an annotation, and the prices are examples. This run proves the rule, the actions and the arithmetic "
        "work end to end. **The hours and costs below are not results to quote.** Real numbers come from the "
        "real-GPU session.",
        "",
        f"**Result: {passed}/{len(checks)} checks passed.** Rule: below {THRESHOLD:.0f}% for {WINDOW} s "
        "(shortened for the test; a realistic window is 30 minutes or more).",
        "",
        "## Checks",
        "",
        "| # | Check | Result | Detail |",
        "|---|---|---|---|",
    ]
    for index, (name, ok, detail) in enumerate(checks, 1):
        lines.append(f"| {index} | {name} | {'PASS' if ok else 'FAIL'} | {detail.replace('|', '/')} |")
    lines += ["", f"## Cost view output (illustration only, example prices, {(now - t0) / 60:.0f} minutes of data)", "",
              cost.to_markdown(rows, currency), "", "## Action log", "", "```json"]
    lines += [json.dumps(r) for r in logged] + ["```", ""]
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n{passed}/{len(checks)} checks passed -> {RESULT.relative_to(ROOT)}")
    cleanup()
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
