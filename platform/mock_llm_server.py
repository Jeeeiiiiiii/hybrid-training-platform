"""A stand-in for one vLLM replica, for testing autoscaling without a GPU. Standard library only.

It behaves the way that matters for scaling decisions:
  - it can run SLOTS requests at once; the rest wait in a queue
  - a request takes max_tokens / TOKENS_PER_SECOND seconds once it runs
  - it is not ready until STARTUP_SECONDS have passed (a real server loads its weights)
  - /metrics exposes vllm:num_requests_waiting and vllm:num_requests_running, the gauge
    names real vLLM uses, with the same model_name label

It does not generate text and its speed is a setting, not a measurement.

  POST /v1/completions  {"max_tokens": N}  -> {"queue_seconds": q, "total_seconds": t, ...}
  GET  /health          200 once started, 503 before
  GET  /metrics         Prometheus text format
"""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = os.environ.get("MODEL_NAME", "mock-7b")
SLOTS = int(os.environ.get("SLOTS", "4"))
TOKENS_PER_SECOND = float(os.environ.get("TOKENS_PER_SECOND", "40"))
STARTUP_SECONDS = float(os.environ.get("STARTUP_SECONDS", "20"))


class Engine:
    def __init__(self, slots, tokens_per_second, startup_seconds):
        self.slots = threading.Semaphore(slots)
        self.tokens_per_second = tokens_per_second
        self.ready_at = time.time() + startup_seconds
        self.lock = threading.Lock()
        self.waiting = 0
        self.running = 0
        self.finished = 0

    def ready(self):
        return time.time() >= self.ready_at

    def complete(self, max_tokens):
        arrived = time.time()
        with self.lock:
            self.waiting += 1
        self.slots.acquire()
        with self.lock:
            self.waiting -= 1
            self.running += 1
        started = time.time()
        try:
            time.sleep(max_tokens / self.tokens_per_second)
        finally:
            with self.lock:
                self.running -= 1
                self.finished += 1
            self.slots.release()
        return {"model": MODEL, "usage": {"completion_tokens": max_tokens},
                "queue_seconds": round(started - arrived, 3), "total_seconds": round(time.time() - arrived, 3),
                "pod": os.environ.get("POD_NAME", "")}

    def metrics(self):
        with self.lock:
            waiting, running, finished = self.waiting, self.running, self.finished
        label = f'{{model_name="{MODEL}"}}'
        return (
            "# HELP vllm:num_requests_waiting Number of requests waiting to be processed.\n"
            "# TYPE vllm:num_requests_waiting gauge\n"
            f"vllm:num_requests_waiting{label} {waiting}\n"
            "# HELP vllm:num_requests_running Number of requests in model execution batches.\n"
            "# TYPE vllm:num_requests_running gauge\n"
            f"vllm:num_requests_running{label} {running}\n"
            "# HELP mock:requests_finished_total Requests completed by this replica.\n"
            "# TYPE mock:requests_finished_total counter\n"
            f"mock:requests_finished_total{label} {finished}\n"
        )


def make_handler(engine):
    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code, body, content_type="application/json"):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            if self.path == "/health":
                return self._reply(200 if engine.ready() else 503, "{}")
            if self.path == "/metrics":
                return self._reply(200, engine.metrics(), "text/plain; version=0.0.4")
            return self._reply(404, "{}")

        def do_POST(self):  # noqa: N802
            if self.path != "/v1/completions":
                return self._reply(404, "{}")
            if not engine.ready():
                return self._reply(503, '{"error": "loading"}')
            length = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(length) or b"{}")
            result = engine.complete(int(request.get("max_tokens", 64)))
            return self._reply(200, json.dumps(result))

        def log_message(self, *_):
            pass

    return Handler


def serve(port=8000):
    engine = Engine(SLOTS, TOKENS_PER_SECOND, STARTUP_SECONDS)
    print(f"mock LLM server on :{port}: {SLOTS} slots, {TOKENS_PER_SECOND} tok/s per request, "
          f"ready in {STARTUP_SECONDS}s", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), make_handler(engine)).serve_forever()


if __name__ == "__main__":
    serve(int(os.environ.get("PORT", "8000")))
