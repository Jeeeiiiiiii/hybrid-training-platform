"""Closed-loop load generator for an OpenAI-style completions endpoint. Standard library only.

CONCURRENCY workers each send a request, wait for the answer, and send the next, for
DURATION seconds. At the end it prints one JSON line with latency percentiles per
time bucket, so a scenario can compare "before scale-up" with "after scale-up".

  TARGET=http://mock-llm.serving:8000 CONCURRENCY=24 DURATION=120 python loadgen.py
"""
import json
import math
import os
import threading
import time
import urllib.request

TARGET = os.environ.get("TARGET", "http://localhost:8000").rstrip("/")
CONCURRENCY = int(os.environ.get("CONCURRENCY", "8"))
DURATION = float(os.environ.get("DURATION", "60"))
MAX_TOKENS = int(os.environ.get("MAX_TOKENS", "64"))
BUCKET_SECONDS = float(os.environ.get("BUCKET_SECONDS", "15"))


def percentile(values, p):
    """Nearest-rank percentile; None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, min(len(ordered), math.ceil(p / 100 * len(ordered))))
    return ordered[rank - 1]


def summarise(records, start, bucket_seconds):
    """records: [(sent_at, latency_s, queue_s or None, ok)] -> per-bucket stats."""
    buckets = {}
    for sent, latency, queue, ok in records:
        index = int((sent - start) // bucket_seconds)
        buckets.setdefault(index, []).append((latency, queue, ok))
    out = []
    for index in sorted(buckets):
        rows = buckets[index]
        good = [r for r in rows if r[2]]
        out.append({
            "from_s": index * bucket_seconds, "requests": len(rows), "errors": len(rows) - len(good),
            "p50_latency_s": percentile([r[0] for r in good], 50),
            "p95_latency_s": percentile([r[0] for r in good], 95),
            "p95_queue_s": percentile([r[1] for r in good if r[1] is not None], 95),
        })
    return out


def main():
    records, lock = [], threading.Lock()
    start = time.time()
    stop_at = start + DURATION
    body = json.dumps({"model": "any", "prompt": "hello", "max_tokens": MAX_TOKENS}).encode()

    def worker():
        while time.time() < stop_at:
            sent = time.time()
            queue, ok = None, False
            try:
                request = urllib.request.Request(f"{TARGET}/v1/completions", data=body,
                                                 headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=120) as response:
                    queue = json.load(response).get("queue_seconds")
                    ok = True
            except Exception:  # noqa: BLE001 - every failure counts as an error, whatever it is
                time.sleep(0.5)
            with lock:
                records.append((sent, time.time() - sent, queue, ok))

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(CONCURRENCY)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    print("LOADGEN " + json.dumps({"concurrency": CONCURRENCY, "duration_s": DURATION, "start": start,
                                   "buckets": summarise(records, start, BUCKET_SECONDS)}), flush=True)


if __name__ == "__main__":
    main()
