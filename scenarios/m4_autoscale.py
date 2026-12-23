"""M4 autoscaling: scale a model server on a vLLM metric, with two different signals.

Story
  The same load spike (24 clients sending requests back to back for 150 s) hits a model
  server that starts with one replica. Each replica runs 4 requests at once and needs
  20 s to become ready. KEDA scales it on a Prometheus query. Two runs:

    waiting  scale on vllm:num_requests_waiting (the queue), target 4 per replica
    demand   scale on running + waiting (requests in flight), target 4 per replica

  The queue-only signal undercounts: adding replicas drains the queue, so the signal
  shrinks while the load hasn't. This run measures what that costs.

Run:  python -P scenarios/m4_autoscale.py   (after scripts/deploy-autoscaling.ps1)
The server is a MOCK (platform/mock_llm_server.py): its speed and start-up time are
settings. The scaling behaviour, timings and queueing are real; GPU numbers are not.
"""
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parents[1]
KUBECONFIG = pathlib.Path(os.environ.get("GPU_LAB_KUBECONFIG", ROOT / ".local" / "kubeconfig.yaml"))
RESULT = ROOT / "docs" / "results" / "m4-autoscale.md"
NS = "serving"
CONCURRENCY, DURATION, BUCKET = 24, 150, 30
STARTUP_SECONDS, SLOTS, MAX_REPLICAS = 20, 4, 4
SIGNALS = {
    "waiting": 'sum(vllm:num_requests_waiting{namespace="serving"}) or vector(0)',
    "demand": '(sum(vllm:num_requests_running{namespace="serving"}) + sum(vllm:num_requests_waiting{namespace="serving"})) or vector(0)',
}

checks = []


def kubectl(*args, stdin=None, check=True):
    proc = subprocess.run(["kubectl", "--kubeconfig", str(KUBECONFIG), *args], input=stdin, capture_output=True, text=True)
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


def prom(query):
    raw = "/api/v1/namespaces/monitoring/services/prometheus:9090/proxy/api/v1/query?" + urllib.parse.urlencode({"query": query})
    result = json.loads(kubectl("get", "--raw", raw))["data"]["result"]
    return float(result[0]["value"][1]) if result else 0.0


def scaled_object(query):
    import re
    text = (ROOT / "deploy" / "serving" / "scaledobject.yaml").read_text(encoding="utf-8")
    return re.sub(r"(?m)^(\s+query: ).*$", lambda m: m.group(1) + query, text)


def loadgen_job(name):
    return {
        "apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name, "namespace": NS},
        "spec": {"backoffLimit": 0, "template": {"spec": {
            "restartPolicy": "Never",
            "containers": [{
                "name": "load", "image": "python:3.12-slim", "imagePullPolicy": "IfNotPresent",
                "command": ["python", "-u", "/app/loadgen.py"],
                "env": [{"name": "TARGET", "value": f"http://mock-llm.{NS}:8000"},
                        {"name": "CONCURRENCY", "value": str(CONCURRENCY)},
                        {"name": "DURATION", "value": str(DURATION)},
                        {"name": "BUCKET_SECONDS", "value": str(BUCKET)}],
                "volumeMounts": [{"name": "app", "mountPath": "/app"}],
            }],
            "volumes": [{"name": "app", "configMap": {"name": "mock-llm-script"}}],
        }}},
    }


def replicas():
    status = get("deploy", "mock-llm", "-n", NS)
    return status["spec"].get("replicas", 0), status["status"].get("readyReplicas", 0)


def reset():
    kubectl("delete", "scaledobject", "mock-llm", "-n", NS, "--ignore-not-found", "--wait=true")
    kubectl("delete", "job", "-l", "app=loadgen", "-n", NS, "--ignore-not-found", "--wait=true")
    kubectl("delete", "jobs", "--all", "-n", NS, "--wait=true", check=False)
    kubectl("scale", "deploy/mock-llm", "-n", NS, "--replicas=1")
    wait_for("one ready replica", lambda: replicas() == (1, 1), timeout=180)
    wait_for("no requests in flight", lambda: prom(SIGNALS["demand"]) == 0, timeout=120)


def run(signal):
    print(f"\n=== signal: {signal} ===", flush=True)
    reset()
    kubectl("apply", "-f", "-", stdin=scaled_object(SIGNALS[signal]))
    wait_for("KEDA's HPA", lambda: kubectl("get", "hpa", "keda-hpa-mock-llm", "-n", NS, check=False).strip(), timeout=60)
    name = f"load-{signal}"
    kubectl("apply", "-f", "-", stdin=json.dumps(loadgen_job(name)))
    wait_for("load running", lambda: any((p["status"].get("phase") == "Running")
                                         for p in get("pods", "-n", NS, "-l", f"job-name={name}")["items"]))
    t0 = time.time()
    samples = []
    while time.time() < t0 + DURATION + 150:
        spec, ready = replicas()
        samples.append((time.time() - t0, spec, ready, prom(SIGNALS[signal]), prom(SIGNALS["demand"])))
        if time.time() > t0 + DURATION + 20 and spec == 1 and ready == 1:
            break
        time.sleep(2)
    wait_for("load finished", lambda: get("job", name, "-n", NS)["status"].get("succeeded") == 1, timeout=120)
    line = [l for l in kubectl("logs", "-n", NS, f"job/{name}").splitlines() if l.startswith("LOADGEN ")][0]
    load = json.loads(line[len("LOADGEN "):])

    during = [s for s in samples if s[0] <= DURATION]
    first_scale = next((s[0] for s in samples if s[1] > 1), None)
    first_ready = next((s[0] for s in samples if s[2] > 1), None)
    scale_downs = sum(1 for a, b in zip(during, during[1:]) if b[1] < a[1])
    last_minute = [s for s in during if s[0] >= DURATION - 60]
    back_to_one = next((s[0] - DURATION for s in samples if s[0] > DURATION and s[1] == 1), None)
    buckets = [b for b in load["buckets"] if b["from_s"] + BUCKET <= DURATION]
    return {
        "signal": signal, "first_scale_s": first_scale, "first_extra_ready_s": first_ready,
        "max_replicas": max(s[1] for s in samples),
        "replicas_last_minute": sorted({s[1] for s in last_minute}),
        "scale_downs_during_load": scale_downs,
        "back_to_one_after_load_s": back_to_one,
        "requests": sum(b["requests"] for b in load["buckets"]),
        "errors": sum(b["errors"] for b in load["buckets"]),
        "first_bucket": buckets[0] if buckets else {}, "last_bucket": buckets[-1] if buckets else {},
        "timeline": [(round(t), spec, ready, round(sig, 1), round(dem, 1)) for t, spec, ready, sig, dem in samples[::5]],
    }


def main():
    started = dt.datetime.now(dt.timezone.utc)
    results = {signal: run(signal) for signal in ("waiting", "demand")}
    reset()
    w, d = results["waiting"], results["demand"]

    check("demand signal: scale-up decided within 30 s of the spike", d["first_scale_s"] is not None and d["first_scale_s"] <= 30,
          f"{d['first_scale_s']:.0f} s" if d["first_scale_s"] is not None else "never")
    check(f"demand signal: new replicas only serve after their {STARTUP_SECONDS} s start-up (cold start is visible)",
          d["first_extra_ready_s"] is not None and d["first_extra_ready_s"] - (d["first_scale_s"] or 0) >= STARTUP_SECONDS - 2,
          f"decided {d['first_scale_s']:.0f} s, first extra replica ready {d['first_extra_ready_s']:.0f} s"
          if d["first_extra_ready_s"] is not None and d["first_scale_s"] is not None else "")
    check(f"demand signal: reached the {MAX_REPLICAS}-replica cap and held it, no scale-down while the load lasted",
          d["max_replicas"] == MAX_REPLICAS and d["scale_downs_during_load"] == 0 and d["replicas_last_minute"] == [MAX_REPLICAS],
          f"max {d['max_replicas']}, scale-downs {d['scale_downs_during_load']}, last minute {d['replicas_last_minute']}")
    fq, lq = d["first_bucket"].get("p95_queue_s"), d["last_bucket"].get("p95_queue_s")
    check("demand signal: p95 queue time fell by more than half once replicas were up",
          fq is not None and lq is not None and lq < fq / 2, f"{fq:.1f} s -> {lq:.1f} s" if fq is not None and lq is not None else "")
    check("demand signal: back to one replica after the spike", d["back_to_one_after_load_s"] is not None,
          f"{d['back_to_one_after_load_s']:.0f} s after the load stopped" if d["back_to_one_after_load_s"] is not None else "not within 150 s")
    check("no failed requests in either run", w["errors"] == 0 and d["errors"] == 0, f"waiting {w['errors']}, demand {d['errors']}")
    wl, dl = w["last_bucket"].get("p95_queue_s"), d["last_bucket"].get("p95_queue_s")
    check("the queue-only signal left more queueing at the end of the spike than the demand signal",
          wl is not None and dl is not None and wl > dl,
          f"p95 queue in the last {BUCKET} s: waiting signal {wl:.1f} s, demand signal {dl:.1f} s; "
          f"replicas in the last minute: {w['replicas_last_minute']} vs {d['replicas_last_minute']}" if wl is not None and dl is not None else "")

    passed = sum(1 for _, ok, _ in checks if ok)

    def row(label, key, fmt="{}"):
        values = [results[s].get(key) for s in ("waiting", "demand")]
        return f"| {label} | " + " | ".join("-" if v is None else fmt.format(v) for v in values) + " |"

    lines = [
        "# M4 autoscaling: queue-only signal vs requests in flight",
        "",
        f"Run at {started:%Y-%m-%d %H:%M} UTC on a kind cluster, KEDA 2.21.1. The model server is a **mock**: "
        f"{SLOTS} requests at once per replica, 1.6 s per request, {STARTUP_SECONDS} s to start. Load: {CONCURRENCY} clients "
        f"back to back for {DURATION} s. The scaling decisions and timings are real; nothing here measures a GPU. "
        "Cold start on a real GPU is model loading, which the real-GPU session measures.",
        "",
        f"**Result: {passed}/{len(checks)} checks passed.**",
        "",
        "## Side by side",
        "",
        "| Measure | Waiting requests only | Running + waiting |",
        "|---|---|---|",
        row("Scale-up decided after the spike (s)", "first_scale_s", "{:.0f}"),
        row("First extra replica serving (s)", "first_extra_ready_s", "{:.0f}"),
        row("Most replicas", "max_replicas"),
        row("Replicas in the last minute of load", "replicas_last_minute"),
        row("Scale-downs while the load lasted", "scale_downs_during_load"),
        f"| p95 queue time, first {BUCKET} s (s) | {w['first_bucket'].get('p95_queue_s', '-')} | {d['first_bucket'].get('p95_queue_s', '-')} |",
        f"| p95 queue time, last {BUCKET} s of load (s) | {w['last_bucket'].get('p95_queue_s', '-')} | {d['last_bucket'].get('p95_queue_s', '-')} |",
        row("Requests served", "requests"),
        row("Back to one replica after the load (s)", "back_to_one_after_load_s", "{:.0f}"),
        "",
        "## Checks",
        "",
        "| # | Check | Result | Detail |",
        "|---|---|---|---|",
    ]
    for index, (name, ok, detail) in enumerate(checks, 1):
        lines.append(f"| {index} | {name} | {'PASS' if ok else 'FAIL'} | {detail.replace('|', '/')} |")
    for signal in ("waiting", "demand"):
        lines += ["", f"## Timeline, {signal} signal (every 10 s: seconds, replicas wanted, replicas ready, signal, in flight)",
                  "", "```"] + [str(t) for t in results[signal]["timeline"]] + ["```"]
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n{passed}/{len(checks)} checks passed -> {RESULT.relative_to(ROOT)}")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
