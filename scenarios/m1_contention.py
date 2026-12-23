"""M1 contention scenario: borrow, reclaim, preempt, resume from checkpoint.

Story
  1. Team A runs a job inside its own quota (a1, standard priority) and a second one
     on GPUs borrowed from team B, who is idle (a2, opportunistic priority).
  2. Team A asks for one more spare GPU when the pool is full (a3, opportunistic).
     It must queue, not fail.
  3. Team B submits a job that needs its own GPUs back (b1). Kueue preempts a2.
  4. b1 finishes. a2 is admitted again and resumes from its last checkpoint.

Run:  python -P scenarios/m1_contention.py
Writes docs/results/m1-contention.md. GPUs are SIMULATED (fake-gpu-operator); the
scheduling decisions and the timings of those decisions are real.
"""
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
KUBECONFIG = pathlib.Path(os.environ.get("GPU_LAB_KUBECONFIG", ROOT / ".local" / "kubeconfig.yaml"))
RESULT = ROOT / "docs" / "results" / os.environ.get("GPU_LAB_RESULT", "m1-contention.md")
REAL = os.environ.get("GPU_LAB_REAL") == "1"
IMAGE = "python:3.12-slim"
# The Kueue flavor (GPU pool) the jobs use, and the node label that selects its nodes.
# Both can be overridden so the same scenario runs on a real-GPU cluster.
POOL = os.environ.get("GPU_LAB_FLAVOR", "large")
POOL_LABEL = dict([os.environ.get("GPU_LAB_NODE_LABEL", "run.ai/simulated-gpu-node-pool=a100-sim").split("=", 1)])
A_STEPS, B_STEPS, CKPT_EVERY, STEP_SECONDS = 480, 120, 40, 0.25
# Checkpoints go to the shared store (deploy/platform/ckpt-store.yaml), one folder per run,
# so a resumed job can land on any node of its pool.
STORE = os.environ.get("GPU_LAB_CKPT_URL", "http://ckpt-store.platform:8080")
RUN_ID = dt.datetime.now(dt.timezone.utc).strftime("m1-%Y%m%d-%H%M%S")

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


def ts(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def wait_for(what, fn, timeout=240, interval=2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    raise TimeoutError(f"timed out waiting for {what}")


def job_manifest(ns, name, gpus, steps, priority="standard"):
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": name, "namespace": ns, "labels": {"kueue.x-k8s.io/queue-name": "gpu", "kueue.x-k8s.io/priority-class": priority}},
        "spec": {
            "backoffLimit": 0,
            "template": {
                "metadata": {"annotations": {"run.ai/simulated-gpu-utilization": "70-95"}},
                "spec": {
                    "restartPolicy": "Never",
                    "terminationGracePeriodSeconds": 5,
                    "nodeSelector": POOL_LABEL,
                    "containers": [{
                        "name": "train", "image": IMAGE, "imagePullPolicy": "IfNotPresent",
                        "command": ["python", "-u", "/app/train.py"],
                        "env": [{"name": "TOTAL_STEPS", "value": str(steps)},
                                {"name": "CKPT_EVERY", "value": str(CKPT_EVERY)},
                                {"name": "STEP_SECONDS", "value": str(STEP_SECONDS)},
                                {"name": "CKPT_URL", "value": f"{STORE}/{RUN_ID}/{ns}/{name}"},
                                {"name": "NODE_NAME", "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}}}],
                        "resources": {"requests": {"cpu": "100m", "memory": "64Mi"},
                                      "limits": {"nvidia.com/gpu": str(gpus)}},
                        "volumeMounts": [{"name": "app", "mountPath": "/app"}],
                    }],
                    "volumes": [{"name": "app", "configMap": {"name": "train-script"}}],
                },
            },
        },
    }


def apply(obj):
    kubectl("apply", "-f", "-", stdin=json.dumps(obj))


def workload(ns, job):
    for item in get("workloads.kueue.x-k8s.io", "-n", ns)["items"]:
        if any(ref.get("name") == job for ref in item["metadata"].get("ownerReferences", [])):
            return item
    return None


def condition(obj, kind):
    for cond in (obj or {}).get("status", {}).get("conditions", []):
        if cond["type"] == kind:
            return cond
    return None


def is_true(obj, kind):
    cond = condition(obj, kind)
    return cond if cond and cond["status"] == "True" else None


def running_pod(ns, job):
    for pod in get("pods", "-n", ns, "-l", f"job-name={job}")["items"]:
        state = (pod["status"].get("containerStatuses") or [{}])[0].get("state", {})
        if "running" in state and not pod["metadata"].get("deletionTimestamp"):
            return pod
    return None


def gpu_usage(cluster_queue):
    """(used, borrowed) simulated A100s for a ClusterQueue, from its status."""
    status = get("clusterqueues.kueue.x-k8s.io", cluster_queue).get("status", {})
    for flavor in status.get("flavorsUsage", []) + status.get("flavorsReservation", []):
        if flavor["name"] == POOL:
            for res in flavor["resources"]:
                if res["name"] == "nvidia.com/gpu":
                    return int(res.get("total", 0)), int(res.get("borrowed", 0))
    return 0, 0


def job_result(ns, job):
    for line in kubectl("logs", "-n", ns, f"job/{job}", "--tail=5").splitlines():
        if line.startswith("RESULT "):
            return json.loads(line[len("RESULT "):])
    return None


def succeeded(ns, job):
    return get("job", job, "-n", ns)["status"].get("succeeded") == 1


def cleanup():
    for ns in ("team-a", "team-b"):
        kubectl("delete", "jobs", "--all", "-n", ns, "--wait=true", "--timeout=90s", check=False)


def main():
    started = dt.datetime.now(dt.timezone.utc)
    cleanup()
    for ns in ("team-a", "team-b"):
        manifest = kubectl("create", "configmap", "train-script", "-n", ns,
                           f"--from-file=train.py={ROOT / 'jobs' / 'train.py'}", "--dry-run=client", "-o", "json")
        kubectl("apply", "-f", "-", stdin=manifest)

    # 0. The pool
    nodes = get("nodes", "-l", ",".join(f"{k}={v}" for k, v in POOL_LABEL.items()))["items"]
    pool_gpus = sum(int(n["status"]["allocatable"].get("nvidia.com/gpu", 0)) for n in nodes)
    check(f"the `{POOL}` pool advertises 4 GPUs", pool_gpus == 4, f"{pool_gpus} on {[n['metadata']['name'] for n in nodes]}")

    # 1. Team A inside quota, then borrowing
    apply(job_manifest("team-a", "a1", 2, A_STEPS))
    wait_for("a1 admitted", lambda: is_true(workload("team-a", "a1"), "Admitted"))
    used, borrowed = wait_for("usage update", lambda: (lambda u: u if u[0] == 2 else None)(gpu_usage("team-a")), timeout=30)
    check("a1 (2 GPUs) admitted inside team A's own quota", used == 2 and borrowed == 0, f"used={used} borrowed={borrowed}")

    apply(job_manifest("team-a", "a2", 2, A_STEPS, priority="opportunistic"))
    wait_for("a2 admitted", lambda: is_true(workload("team-a", "a2"), "Admitted"))
    used, borrowed = wait_for("usage update", lambda: (lambda u: u if u[0] == 4 else None)(gpu_usage("team-a")), timeout=30)
    check("a2 (2 GPUs, opportunistic priority) admitted on GPUs borrowed from idle team B", used == 4 and borrowed == 2, f"used={used} borrowed={borrowed}")

    # 2. Over the pool: must queue, not fail
    apply(job_manifest("team-a", "a3", 1, B_STEPS, priority="opportunistic"))
    time.sleep(12)
    wl3 = workload("team-a", "a3")
    reserved = condition(wl3, "QuotaReserved") or {}
    job3 = get("job", "a3", "-n", "team-a")
    queued = job3["spec"].get("suspend") is True and not job3["status"].get("failed") and reserved.get("status") == "False"
    check("a3 (opportunistic, pool is full) waits in the queue instead of failing", queued, reserved.get("message", "")[:160])
    pending_message = reserved.get("message", "")
    kubectl("delete", "job", "a3", "-n", "team-a", "--wait=true")

    # let a2 make progress past at least two checkpoints
    wait_for("a2 running", lambda: running_pod("team-a", "a2"))
    time.sleep(2 * CKPT_EVERY * STEP_SECONDS + 8)

    # 3. Team B reclaims
    apply(job_manifest("team-b", "b1", 2, B_STEPS))
    b_submitted = time.time()
    b_admitted = wait_for("b1 admitted", lambda: is_true(workload("team-b", "b1"), "Admitted"))
    b_wl = workload("team-b", "b1")
    b_queue_wait = ts(b_admitted["lastTransitionTime"]) - ts(b_wl["metadata"]["creationTimestamp"])
    b_pod = wait_for("b1 running", lambda: running_pod("team-b", "b1"))
    b_running_after = time.time() - b_submitted
    check("b1 (team B's own 2 GPUs) admitted after reclaiming them", True,
          f"queue wait {b_queue_wait:.0f}s, pod running {b_running_after:.0f}s after submit")

    a2_wl = workload("team-a", "a2")
    evicted = condition(a2_wl, "Evicted") or {}
    preempted = condition(a2_wl, "Preempted") or {}
    a2_was_preempted = evicted.get("reason") == "Preempted" or preempted.get("status") == "True"
    preempt_time = ts((preempted or evicted).get("lastTransitionTime", b_admitted["lastTransitionTime"]))
    check("a2 (the borrower) was preempted", a2_was_preempted,
          (preempted.get("message") or evicted.get("message") or "")[:160])
    a1_wl = workload("team-a", "a1")
    check("a1 (inside quota) was left alone", is_true(a1_wl, "Admitted") and not condition(a1_wl, "Evicted")
          and running_pod("team-a", "a1") is not None)
    check("no a2 pod is running while team B holds its GPUs", running_pod("team-a", "a2") is None)

    # 4. b1 finishes, a2 comes back and resumes
    wait_for("b1 finished", lambda: succeeded("team-b", "b1"), timeout=180)
    readmitted = wait_for("a2 admitted again", lambda: is_true(workload("team-a", "a2"), "Admitted"), timeout=120)
    wait_for("a2 running again", lambda: running_pod("team-a", "a2"), timeout=120)
    resume_time = time.time()
    preempt_to_resume = resume_time - preempt_time
    check("a2 admitted again after team B finished", True,
          f"{preempt_to_resume:.0f}s from preemption to running again (team B's job ran for about {B_STEPS * STEP_SECONDS:.0f}s of that)")

    wait_for("a2 finished", lambda: succeeded("team-a", "a2"), timeout=300)
    wait_for("a1 finished", lambda: succeeded("team-a", "a1"), timeout=300)
    a2 = job_result("team-a", "a2")
    a1 = job_result("team-a", "a1")
    resume = a2["runs"][-1] if a2 else {}
    check("a2 resumed from a checkpoint, not from step 0",
          bool(a2) and len(a2["runs"]) == 2 and resume["resumed_from_step"] > 0,
          f"resumed from step {resume.get('resumed_from_step')}, had reached step {resume.get('last_step_before_stop')}; "
          f"nodes {[run.get('node') for run in (a2 or {}).get('runs', [])]}")
    check(f"work lost to preemption is under one checkpoint interval ({CKPT_EVERY} steps)",
          bool(a2) and 0 <= resume["lost_steps"] < CKPT_EVERY, f"{resume.get('lost_steps')} steps lost")
    check("a2 finished all steps and the model converged", bool(a2) and a2["steps"] == A_STEPS and a2["weight_error"] < 0.05,
          f"steps={a2 and a2['steps']} weight error={a2 and round(a2['weight_error'], 5)}")
    check("a1 ran once, start to finish, with no restart", bool(a1) and len(a1["runs"]) == 1 and a1["steps"] == A_STEPS)

    passed = sum(1 for _, ok, _ in checks if ok)
    lost = resume.get("lost_steps")
    lines = [
        "# M1 contention scenario: borrow, reclaim, preempt, resume",
        "",
        (f"Run at {started:%Y-%m-%d %H:%M} UTC on a **real GPU node** (one GPU, time-sliced into 4 slots). The jobs "
         "hold GPU slots but train on CPU, so this shows the scheduling policy on a real device plugin, not GPU speed."
         if REAL else
         f"Run at {started:%Y-%m-%d %H:%M} UTC on a kind cluster. **GPUs are simulated** (fake-gpu-operator): "
         "the nodes only advertise `nvidia.com/gpu`. The scheduling decisions, their timings and the "
         "checkpoint/resume behaviour are real. Nothing here says anything about GPU performance."),
        "",
        f"**Result: {passed}/{len(checks)} checks passed.**",
        "",
        "## Numbers",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Team B queue wait to get its own GPUs back (submit to admitted) | {b_queue_wait:.0f} s |",
        f"| Team B pod running after submit | {b_running_after:.0f} s |",
        f"| Borrower: preempted to running again | {preempt_to_resume:.0f} s (includes about {B_STEPS * STEP_SECONDS:.0f} s of team B's job) |",
        f"| Borrower: step reached before preemption | {resume.get('last_step_before_stop')} |",
        f"| Borrower: step resumed from | {resume.get('resumed_from_step')} |",
        f"| Work lost | {lost} steps ({(lost or 0) * STEP_SECONDS:.1f} s of training), checkpoint every {CKPT_EVERY} steps |",
        "",
        "## Checks",
        "",
        "| # | Check | Result | Detail |",
        "|---|---|---|---|",
    ]
    for index, (name, ok, detail) in enumerate(checks, 1):
        lines.append(f"| {index} | {name} | {'PASS' if ok else 'FAIL'} | {detail.replace('|', '/')} |")
    lines += ["", "## What the queue told the waiting job", "", "```", pending_message or "(no message recorded)", "```", ""]
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n{passed}/{len(checks)} checks passed -> {RESULT.relative_to(ROOT)}")
    cleanup()
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
