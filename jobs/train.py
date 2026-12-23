"""A small training job that checkpoints and resumes.

It fits a linear model with SGD on synthetic data, on CPU, using only the standard
library. The model is a stand-in: what this job exercises is the checkpoint/resume
contract a platform needs from any training job.

  - every CKPT_EVERY steps it saves step + weights
  - every step it writes a heartbeat, so lost work can be measured after a kill
  - on start it resumes from the last checkpoint if there is one
  - on SIGTERM it exits WITHOUT saving, so preemption loses real work

Where checkpoints go:
  CKPT_URL set  -> a shared store over HTTP (platform/ckpt_store.py), so the job can
                   resume on a different node. If the store cannot be reached, the job
                   FAILS rather than silently starting again from step 0.
  otherwise     -> files in CKPT_DIR (only resumable on the same node)
"""
import json
import os
import random
import signal
import sys
import time
import urllib.error
import urllib.request

CKPT_DIR = os.environ.get("CKPT_DIR", "/ckpt")
CKPT_URL = os.environ.get("CKPT_URL", "").rstrip("/")
TOTAL_STEPS = int(os.environ.get("TOTAL_STEPS", "400"))
CKPT_EVERY = int(os.environ.get("CKPT_EVERY", "40"))
STEP_SECONDS = float(os.environ.get("STEP_SECONDS", "0.25"))
TRUE_W = [2.0, -3.0, 0.5]


def read_json(name, default):
    if CKPT_URL:
        try:
            with urllib.request.urlopen(f"{CKPT_URL}/{name}", timeout=10) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return default
            raise
    try:
        with open(os.path.join(CKPT_DIR, name)) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def write_json(name, value):
    body = json.dumps(value).encode()
    if CKPT_URL:
        for attempt in range(3):
            try:
                request = urllib.request.Request(f"{CKPT_URL}/{name}", data=body, method="PUT")
                with urllib.request.urlopen(request, timeout=10):
                    return
            except (urllib.error.URLError, OSError):
                if attempt == 2:
                    raise
                time.sleep(1)
    path = os.path.join(CKPT_DIR, name)
    with open(path + ".tmp", "wb") as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(path + ".tmp", path)


def sgd_step(weights, step, lr=0.05):
    rng = random.Random(step)  # the data for a step depends only on the step number
    x = [rng.uniform(-1, 1) for _ in TRUE_W]
    y = sum(t * xi for t, xi in zip(TRUE_W, x))
    err = sum(w * xi for w, xi in zip(weights, x)) - y
    return [w - lr * err * xi for w, xi in zip(weights, x)], err * err


def main():
    if not CKPT_URL:
        os.makedirs(CKPT_DIR, exist_ok=True)
    signal.signal(signal.SIGTERM, lambda *_: (print("SIGTERM: stopping without saving", flush=True), sys.exit(143)))

    ckpt = read_json("checkpoint.json", {"step": 0, "weights": [0.0] * len(TRUE_W)})
    heartbeat = read_json("heartbeat.json", {"step": 0})
    events = read_json("events.json", [])
    events.append({
        "start": time.time(),
        "node": os.environ.get("NODE_NAME", ""),
        "resumed_from_step": ckpt["step"],
        "last_step_before_stop": heartbeat["step"],
        "lost_steps": max(0, heartbeat["step"] - ckpt["step"]),
    })
    write_json("events.json", events)
    print(f"start: resuming from step {ckpt['step']} (last step seen {heartbeat['step']})", flush=True)

    step, weights, loss = ckpt["step"], ckpt["weights"], None
    while step < TOTAL_STEPS:
        weights, loss = sgd_step(weights, step)
        step += 1
        write_json("heartbeat.json", {"step": step})
        if step % CKPT_EVERY == 0 or step == TOTAL_STEPS:
            write_json("checkpoint.json", {"step": step, "weights": weights})
        if step % 20 == 0:
            print(f"step {step}/{TOTAL_STEPS} loss {loss:.6f}", flush=True)
        time.sleep(STEP_SECONDS)

    weight_error = max(abs(w - t) for w, t in zip(weights, TRUE_W))
    print("RESULT " + json.dumps({"steps": step, "weight_error": weight_error, "runs": events}), flush=True)


if __name__ == "__main__":
    main()
