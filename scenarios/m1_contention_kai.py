"""The M1 contention story again, under KAI Scheduler instead of Kueue.

Same jobs, same training script, same pool. Purpose: evidence for the scheduler ADR.

  python -P scenarios/m1_contention_kai.py                 # a1 non-preemptible, a2 preemptible
  python -P scenarios/m1_contention_kai.py --same-priority # both preemptible: which one does KAI evict?

Writes docs/results/m1-contention-kai[-same-priority].md. GPUs are SIMULATED.
"""
import datetime as dt
import json
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
KUBECONFIG = ROOT / ".local" / "kubeconfig.yaml"
SAME = "--same-priority" in sys.argv
RESULT = ROOT / "docs" / "results" / ("m1-contention-kai-same-priority.md" if SAME else "m1-contention-kai.md")
IMAGE = "python:3.12-slim"
POOL = "a100-sim"
STORE = "http://ckpt-store.platform:8080"
RUN_ID = dt.datetime.now(dt.timezone.utc).strftime("kai-%Y%m%d-%H%M%S")
NS_A, NS_B = "kai-team-a", "kai-team-b"
A_STEPS, B_STEPS, CKPT_EVERY, STEP_SECONDS = 480, 120, 40, 0.25
# KAI's built-in classes: below 100 is preemptible, 100 and above is not (and cannot go over quota).
PREEMPTIBLE, NON_PREEMPTIBLE = "train", "build"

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


def job_manifest(ns, name, queue, gpus, steps, priority):
    labels = {"kai.scheduler/queue": queue}
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": name, "namespace": ns, "labels": labels},
        "spec": {
            "backoffLimit": 10,  # an evicted pod may be recorded as failed; the Job must make a new one
            "template": {
                "metadata": {"labels": labels, "annotations": {"run.ai/simulated-gpu-utilization": "70-95"}},
                "spec": {
                    "schedulerName": "kai-scheduler",
                    "priorityClassName": priority,
                    "restartPolicy": "Never",
                    "terminationGracePeriodSeconds": 5,
                    "nodeSelector": {"run.ai/simulated-gpu-node-pool": POOL},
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


def pods(ns, job):
    return get("pods", "-n", ns, "-l", f"job-name={job}")["items"]


def running_pod(ns, job):
    for pod in pods(ns, job):
        state = (pod["status"].get("containerStatuses") or [{}])[0].get("state", {})
        if "running" in state and not pod["metadata"].get("deletionTimestamp"):
            return pod
    return None


def pending_pod(ns, job):
    for pod in pods(ns, job):
        if pod["status"].get("phase") == "Pending" and not pod["spec"].get("nodeName"):
            return pod
    return None


def job_result(ns, job):
    for line in kubectl("logs", "-n", ns, f"job/{job}", "--tail=5", check=False).splitlines():
        if line.startswith("RESULT "):
            return json.loads(line[len("RESULT "):])
    return None


def succeeded(ns, job):
    return get("job", job, "-n", ns)["status"].get("succeeded") == 1


def events_for(ns, pod_name):
    items = get("events", "-n", ns, "--field-selector", f"involvedObject.name={pod_name}")["items"]
    return [f"{e.get('reason')}: {e.get('message')}" for e in items]


def cleanup():
    for ns in (NS_A, NS_B):
        kubectl("delete", "jobs", "--all", "-n", ns, "--wait=true", "--timeout=90s", check=False)


def main():
    started = dt.datetime.now(dt.timezone.utc)
    kubectl("apply", "-f", str(ROOT / "deploy" / "kai" / "queues.yaml"))
    cleanup()
    for ns in (NS_A, NS_B):
        manifest = kubectl("create", "configmap", "train-script", "-n", ns,
                           f"--from-file=train.py={ROOT / 'jobs' / 'train.py'}", "--dry-run=client", "-o", "json")
        kubectl("apply", "-f", "-", stdin=manifest)
    a1_priority = PREEMPTIBLE if SAME else NON_PREEMPTIBLE

    apply(job_manifest(NS_A, "a1", "team-a", 2, A_STEPS, a1_priority))
    a1_pod = wait_for("a1 running", lambda: running_pod(NS_A, "a1"))
    check(f"a1 (2 GPUs, {a1_priority}) running inside team A's quota", True)

    apply(job_manifest(NS_A, "a2", "team-a", 2, A_STEPS, PREEMPTIBLE))
    a2_pod = wait_for("a2 running", lambda: running_pod(NS_A, "a2"))
    check(f"a2 (2 GPUs, {PREEMPTIBLE}) running over quota on GPUs team B is not using", True)

    apply(job_manifest(NS_A, "a3", "team-a", 1, B_STEPS, PREEMPTIBLE))
    time.sleep(12)
    a3_pod = pending_pod(NS_A, "a3")
    job3 = get("job", "a3", "-n", NS_A)
    pending_message = ""
    if a3_pod:
        cond = [c for c in a3_pod["status"].get("conditions", []) if c["type"] == "PodScheduled"]
        pending_message = (cond[0].get("message") if cond else "") or "; ".join(events_for(NS_A, a3_pod["metadata"]["name"]))
    check("a3 (pool is full) waits instead of failing", bool(a3_pod) and not job3["status"].get("failed"), pending_message[:160])
    kubectl("delete", "job", "a3", "-n", NS_A, "--wait=true")

    time.sleep(2 * CKPT_EVERY * STEP_SECONDS + 8)

    apply(job_manifest(NS_B, "b1", "team-b", 2, B_STEPS, PREEMPTIBLE))
    b_submitted = time.time()
    wait_for("b1 running", lambda: running_pod(NS_B, "b1"), timeout=180)
    b_running_after = time.time() - b_submitted
    preempt_time = time.time()
    check("b1 (team B's own 2 GPUs) running after reclaiming them", True, f"pod running {b_running_after:.0f}s after submit")

    a1_now, a2_now = running_pod(NS_A, "a1"), running_pod(NS_A, "a2")
    a1_kept = bool(a1_now) and a1_now["metadata"]["uid"] == a1_pod["metadata"]["uid"]
    a2_kept = bool(a2_now) and a2_now["metadata"]["uid"] == a2_pod["metadata"]["uid"]
    victim = "a2" if (a1_kept and not a2_kept) else "a1" if (a2_kept and not a1_kept) else "both" if not (a1_kept or a2_kept) else "none"
    check("the evicted job was a2 (the one over quota), and a1 was left alone", victim == "a2", f"evicted: {victim}")
    evict_events = events_for(NS_A, (a2_pod if victim != "a1" else a1_pod)["metadata"]["name"])
    evict_message = next((e for e in evict_events if "vict" in e.lower() or "reclaim" in e.lower() or "preempt" in e.lower()), "")

    wait_for("b1 finished", lambda: succeeded(NS_B, "b1"), timeout=180)
    victim_job = "a1" if victim == "a1" else "a2"
    wait_for(f"{victim_job} running again", lambda: running_pod(NS_A, victim_job), timeout=180)
    preempt_to_resume = time.time() - preempt_time
    check(f"{victim_job} running again after team B finished", True,
          f"{preempt_to_resume:.0f}s from team B running to {victim_job} running again (team B's job ran about {B_STEPS * STEP_SECONDS:.0f}s)")

    wait_for("a2 finished", lambda: succeeded(NS_A, "a2"), timeout=300)
    wait_for("a1 finished", lambda: succeeded(NS_A, "a1"), timeout=300)
    results = {"a1": job_result(NS_A, "a1"), "a2": job_result(NS_A, "a2")}
    resumed = results[victim_job]
    resume = resumed["runs"][-1] if resumed else {}
    other = results["a1" if victim_job == "a2" else "a2"]
    check(f"{victim_job} resumed from a checkpoint, not from step 0",
          bool(resumed) and len(resumed["runs"]) == 2 and resume["resumed_from_step"] > 0,
          f"resumed from step {resume.get('resumed_from_step')}, had reached step {resume.get('last_step_before_stop')}")
    check(f"work lost is under one checkpoint interval ({CKPT_EVERY} steps)",
          bool(resumed) and 0 <= resume["lost_steps"] < CKPT_EVERY, f"{resume.get('lost_steps')} steps lost")
    check("both team A jobs finished all steps", all(r and r["steps"] == A_STEPS for r in results.values()))
    check("the other team A job ran once with no restart", bool(other) and len(other["runs"]) == 1)

    passed = sum(1 for _, ok, _ in checks if ok)
    lost = resume.get("lost_steps")
    mode = "both team A jobs preemptible (`train`)" if SAME else "a1 non-preemptible (`build`), a2 preemptible (`train`)"
    lines = [
        "# M1 contention scenario under KAI Scheduler",
        "",
        f"Run at {started:%Y-%m-%d %H:%M} UTC on a kind cluster, KAI Scheduler v0.18.8. Priorities: {mode}. "
        "**GPUs are simulated** (fake-gpu-operator). Scheduling decisions and checkpoint/resume are real.",
        "",
        f"**Result: {passed}/{len(checks)} checks passed.**",
        "",
        "## Numbers",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Team B pod running after submit | {b_running_after:.0f} s |",
        f"| Job evicted to give team B its GPUs | {victim} |",
        f"| Evicted job: running again after | {preempt_to_resume:.0f} s (includes about {B_STEPS * STEP_SECONDS:.0f} s of team B's job) |",
        f"| Evicted job: step reached / step resumed from | {resume.get('last_step_before_stop')} / {resume.get('resumed_from_step')} |",
        f"| Work lost | {lost} steps, checkpoint every {CKPT_EVERY} steps |",
        "",
        "## Checks",
        "",
        "| # | Check | Result | Detail |",
        "|---|---|---|---|",
    ]
    for index, (name, ok, detail) in enumerate(checks, 1):
        lines.append(f"| {index} | {name} | {'PASS' if ok else 'FAIL'} | {detail.replace('|', '/')} |")
    lines += ["", "## What the scheduler said", "", "Waiting job:", "", "```", pending_message or "(no message recorded)", "```",
              "", "Evicted job:", "", "```", evict_message or "(no message recorded)", "```", ""]
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n{passed}/{len(checks)} checks passed -> {RESULT.relative_to(ROOT)}")
    cleanup()
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
