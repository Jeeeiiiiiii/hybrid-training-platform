"""M3 node failure: a GPU node is lost, its training job moves and resumes, then the node is repaired.

Story
  1. Team A runs two 1-GPU jobs on the same node X of the `large` pool:
       survivor  has a pod failure policy: eviction is not counted as a job failure
       fragile   has none, and backoffLimit 0 (a common default in job templates)
  2. Node X's GPU fails. The scenario plays the part of the GPU health system (what
     NVIDIA's NVSentinel or a node problem detector does): quarantine the node (cordon
     and taint) and drain the training pods off it.
  3. survivor gets a new pod on node Y and resumes from its last checkpoint, which is in
     the shared store, not on node X. fragile is marked Failed: one eviction killed it.
  4. Team B submits a 2-GPU job. Kueue admits it, because team B has quota, but only one
     GPU is left on a healthy node. The pod waits as Unschedulable while Kueue reports
     nothing wrong. gpuplat/stuck.py finds it.
  5. Node X is repaired (uncordoned, taint removed). Team B's job runs.

Run:  python -P scenarios/m3_node_failure.py
GPUs are SIMULATED; the scheduling, eviction, job and checkpoint behaviour is real.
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
from gpuplat import stuck  # noqa: E402

KUBECONFIG = pathlib.Path(os.environ.get("GPU_LAB_KUBECONFIG", ROOT / ".local" / "kubeconfig.yaml"))
RESULT = ROOT / "docs" / "results" / "m3-node-failure.md"
IMAGE = "python:3.12-slim"
POOL_LABEL = {"run.ai/simulated-gpu-node-pool": "a100-sim"}
STORE = "http://ckpt-store.platform:8080"
RUN_ID = dt.datetime.now(dt.timezone.utc).strftime("m3-%Y%m%d-%H%M%S")
FAIL_TAINT = "gpu-lab/gpu-health=failed:NoSchedule"
STEPS, B_STEPS, CKPT_EVERY, STEP_SECONDS = 480, 80, 40, 0.25
STUCK_THRESHOLD = 20

checks = []
failed_node = None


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


def wait_for(what, fn, timeout=240, interval=1):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    raise TimeoutError(f"timed out waiting for {what}")


def job(ns, name, gpus, steps, protected, node=None):
    selector = dict(POOL_LABEL, **({"kubernetes.io/hostname": node} if node else {}))
    spec = {
        "backoffLimit": 0,
        "template": {
            "metadata": {"annotations": {"run.ai/simulated-gpu-utilization": "70-95"}},
            "spec": {
                "restartPolicy": "Never", "terminationGracePeriodSeconds": 5, "nodeSelector": selector,
                "containers": [{
                    "name": "train", "image": IMAGE, "imagePullPolicy": "IfNotPresent",
                    "command": ["python", "-u", "/app/train.py"],
                    "env": [{"name": "TOTAL_STEPS", "value": str(steps)},
                            {"name": "CKPT_EVERY", "value": str(CKPT_EVERY)},
                            {"name": "STEP_SECONDS", "value": str(STEP_SECONDS)},
                            {"name": "CKPT_URL", "value": f"{STORE}/{RUN_ID}/{ns}/{name}"},
                            {"name": "NODE_NAME", "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}}}],
                    "resources": {"requests": {"cpu": "100m", "memory": "64Mi"}, "limits": {"nvidia.com/gpu": str(gpus)}},
                    "volumeMounts": [{"name": "app", "mountPath": "/app"}],
                }],
                "volumes": [{"name": "app", "configMap": {"name": "train-script"}}],
            },
        },
    }
    if protected:
        # An eviction (node drain, preemption) is not the job's fault: replace the pod,
        # don't count it against backoffLimit.
        spec["podFailurePolicy"] = {"rules": [{"action": "Ignore", "onPodConditions": [{"type": "DisruptionTarget"}]}]}
    return {"apiVersion": "batch/v1", "kind": "Job",
            "metadata": {"name": name, "namespace": ns,
                         "labels": {"kueue.x-k8s.io/queue-name": "gpu", "kueue.x-k8s.io/priority-class": "standard"}},
            "spec": spec}


def apply(obj):
    kubectl("apply", "-f", "-", stdin=json.dumps(obj))


def pods(ns, name):
    return get("pods", "-n", ns, "-l", f"batch.kubernetes.io/job-name={name}")["items"]


def running_pod(ns, name, not_uid=None):
    for pod in pods(ns, name):
        state = (pod["status"].get("containerStatuses") or [{}])[0].get("state", {})
        if "running" in state and not pod["metadata"].get("deletionTimestamp") and pod["metadata"]["uid"] != not_uid:
            return pod
    return None


def condition(obj, kind):
    for cond in (obj or {}).get("status", {}).get("conditions", []) or []:
        if cond["type"] == kind:
            return cond
    return None


def workload(ns, name):
    for item in get("workloads.kueue.x-k8s.io", "-n", ns)["items"]:
        if any(ref.get("name") == name for ref in item["metadata"].get("ownerReferences", [])):
            return item
    return None


def job_result(ns, name):
    for line in kubectl("logs", "-n", ns, f"job/{name}", "--tail=5", check=False).splitlines():
        if line.startswith("RESULT "):
            return json.loads(line[len("RESULT "):])
    return None


def repair(node):
    kubectl("uncordon", node, check=False)
    kubectl("taint", "node", node, FAIL_TAINT.replace(":NoSchedule", ":NoSchedule-"), check=False)


def cleanup():
    for ns in ("team-a", "team-b"):
        kubectl("delete", "jobs", "--all", "-n", ns, "--wait=true", "--timeout=90s", check=False)


def main():
    global failed_node
    started = dt.datetime.now(dt.timezone.utc)
    cleanup()
    for ns in ("team-a", "team-b"):
        manifest = kubectl("create", "configmap", "train-script", "-n", ns,
                           f"--from-file=train.py={ROOT / 'jobs' / 'train.py'}", "--dry-run=client", "-o", "json")
        kubectl("apply", "-f", "-", stdin=manifest)

    pool = [n["metadata"]["name"] for n in get("nodes", "-l", ",".join(f"{k}={v}" for k, v in POOL_LABEL.items()))["items"]]
    check("the large pool has two nodes, so a job has somewhere to go", len(pool) == 2, str(pool))

    # 1. Two jobs on the same node
    apply(job("team-a", "survivor", 1, STEPS, protected=True))
    first = wait_for("survivor running", lambda: running_pod("team-a", "survivor"))
    failed_node = first["spec"]["nodeName"]
    apply(job("team-a", "fragile", 1, STEPS, protected=False, node=failed_node))
    fragile_pod = wait_for("fragile running", lambda: running_pod("team-a", "fragile"))
    check("survivor and fragile both run on the same node", fragile_pod["spec"]["nodeName"] == failed_node, failed_node)
    time.sleep(2 * CKPT_EVERY * STEP_SECONDS + 5)  # past two checkpoints

    # 2. The GPU health system quarantines and drains the node
    t_fail = time.time()
    kubectl("taint", "node", failed_node, FAIL_TAINT, "--overwrite")
    kubectl("drain", failed_node, "--pod-selector=batch.kubernetes.io/job-name", "--ignore-daemonsets",
            "--delete-emptydir-data", "--grace-period=5", "--timeout=120s")
    t_drained = time.time()
    check("node quarantined (cordoned and tainted) and its training pods drained", True,
          f"{failed_node}, drain took {t_drained - t_fail:.0f}s")

    # 3. survivor moves and resumes; fragile fails
    moved = wait_for("survivor running on another node",
                     lambda: running_pod("team-a", "survivor", not_uid=first["metadata"]["uid"]), timeout=180)
    t_moved = time.time()
    check("survivor got a new pod on the other node of the pool",
          moved["spec"]["nodeName"] != failed_node and moved["spec"]["nodeName"] in pool,
          f"{failed_node} -> {moved['spec']['nodeName']}, running {t_moved - t_fail:.0f}s after the failure")
    old = [p for p in pods("team-a", "survivor") if p["metadata"]["uid"] == first["metadata"]["uid"]]
    disruption = condition(old[0], "DisruptionTarget") if old else None
    check("the evicted pod was marked as a disruption, not a crash", bool(disruption) or not old,
          f"{(disruption or {}).get('reason', 'pod already removed')}")
    survivor_job = get("job", "survivor", "-n", "team-a")
    check("survivor's Job did not fail", not condition(survivor_job, "Failed")
          and not survivor_job["status"].get("failed"))
    sw = workload("team-a", "survivor")
    check("Kueue kept survivor admitted: no requeue, no new wait for quota",
          (condition(sw, "Admitted") or {}).get("status") == "True" and not condition(sw, "Evicted"))
    fragile_failed = wait_for("fragile failed", lambda: condition(get("job", "fragile", "-n", "team-a"), "Failed"), timeout=60)
    check("deliberate failure: fragile (no pod failure policy, backoffLimit 0) is Failed after one eviction",
          fragile_failed["status"] == "True", f"{fragile_failed.get('reason')}: {fragile_failed.get('message', '')[:100]}")

    # 4. Quota is not capacity
    apply(job("team-b", "b-wait", 2, B_STEPS, protected=True))
    t_b = time.time()
    wait_for("b-wait admitted", lambda: (condition(workload("team-b", "b-wait"), "Admitted") or {}).get("status") == "True",
             timeout=60)
    check("Kueue admitted team B's 2-GPU job: team B has the quota", True)
    time.sleep(STUCK_THRESHOLD + 5)
    findings = stuck.find_stuck(get("workloads.kueue.x-k8s.io", "-A")["items"],
                                get("pods", "-A", "--field-selector=status.phase=Pending")["items"],
                                time.time(), STUCK_THRESHOLD)
    names = [(f["namespace"], f["job"]) for f in findings]
    reason = findings[0]["reason"] if findings else ""
    check("but no node can run it, and gpuplat/stuck.py reports exactly that job",
          names == [("team-b", "b-wait")], f"{names}; scheduler: {reason[:150]}")

    # 5. Repair
    t_repair = time.time()
    repair(failed_node)
    b_pod = wait_for("b-wait running", lambda: running_pod("team-b", "b-wait"), timeout=120)
    t_b_running = time.time()
    check("after the repair team B's job runs on the repaired node", b_pod["spec"]["nodeName"] == failed_node,
          f"running {t_b_running - t_repair:.0f}s after the repair, {t_b_running - t_b:.0f}s after submit")

    wait_for("survivor finished", lambda: get("job", "survivor", "-n", "team-a")["status"].get("succeeded") == 1, timeout=300)
    wait_for("b-wait finished", lambda: get("job", "b-wait", "-n", "team-b")["status"].get("succeeded") == 1, timeout=180)
    result = job_result("team-a", "survivor")
    runs = (result or {}).get("runs", [])
    resume = runs[-1] if runs else {}
    check("survivor resumed from its checkpoint, on a different node",
          len(runs) == 2 and resume.get("resumed_from_step", 0) > 0 and runs[0].get("node") != runs[1].get("node"),
          f"step {resume.get('last_step_before_stop')} on {runs[0].get('node') if runs else '?'} -> "
          f"resumed at {resume.get('resumed_from_step')} on {resume.get('node')}")
    check(f"work lost is under one checkpoint interval ({CKPT_EVERY} steps)",
          0 <= resume.get("lost_steps", -1) < CKPT_EVERY, f"{resume.get('lost_steps')} steps")
    check("survivor finished all steps and the model converged",
          bool(result) and result["steps"] == STEPS and result["weight_error"] < 0.05,
          f"steps={result and result['steps']} weight error={result and round(result['weight_error'], 5)}")

    passed = sum(1 for _, ok, _ in checks if ok)
    lines = [
        "# M3 node failure: drain, move, resume, repair",
        "",
        f"Run at {started:%Y-%m-%d %H:%M} UTC on a kind cluster. **GPUs are simulated**; the failure is simulated the "
        "way a GPU health system reacts to one (quarantine the node, drain its training pods). Scheduling, eviction, "
        "Job handling and checkpoint/resume are real.",
        "",
        f"**Result: {passed}/{len(checks)} checks passed.**",
        "",
        "## Numbers",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Failure to the job running again on another node | {t_moved - t_fail:.0f} s |",
        f"| Step reached before the failure / resumed from | {resume.get('last_step_before_stop')} / {resume.get('resumed_from_step')} |",
        f"| Work lost | {resume.get('lost_steps')} steps ({(resume.get('lost_steps') or 0) * STEP_SECONDS:.1f} s), checkpoint every {CKPT_EVERY} |",
        f"| Job without a pod failure policy | Failed after one eviction |",
        f"| Team B's admitted job stuck before repair | {t_repair - t_b:.0f} s (only ended because the node was repaired) |",
        f"| Repair to team B's job running | {t_b_running - t_repair:.0f} s |",
        "",
        "## Checks",
        "",
        "| # | Check | Result | Detail |",
        "|---|---|---|---|",
    ]
    for index, (name, ok, detail) in enumerate(checks, 1):
        lines.append(f"| {index} | {name} | {'PASS' if ok else 'FAIL'} | {detail.replace('|', '/')} |")
    lines += ["", "## What the stuck-job check reported", "", "```json"]
    lines += [json.dumps(f) for f in findings] + ["```", "",
              "Runbook: [docs/runbooks/gpu-node-lost.md](../runbooks/gpu-node-lost.md)", ""]
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n{passed}/{len(checks)} checks passed -> {RESULT.relative_to(ROOT)}")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        if failed_node:
            repair(failed_node)  # never leave a lab node cordoned
        cleanup()
    sys.exit(code)
