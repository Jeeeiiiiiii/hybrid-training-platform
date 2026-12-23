import json
import pathlib
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "platform"))
import loadgen  # noqa: E402
import mock_llm_server as mock  # noqa: E402


@pytest.fixture()
def server():
    def start(slots=1, tps=100.0, startup=0.0):
        engine = mock.Engine(slots, tps, startup)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), mock.make_handler(engine))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        started.append(httpd)
        return f"http://127.0.0.1:{httpd.server_address[1]}", engine
    started = []
    yield start
    for httpd in started:
        httpd.shutdown()


def post(url, tokens):
    request = urllib.request.Request(f"{url}/v1/completions", data=json.dumps({"max_tokens": tokens}).encode())
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def test_not_ready_until_startup_has_passed(server):
    url, _ = server(startup=0.6)
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(f"{url}/health", timeout=5)
    assert error.value.code == 503
    time.sleep(0.7)
    assert urllib.request.urlopen(f"{url}/health", timeout=5).status == 200


def test_requests_beyond_the_slots_wait_and_the_gauge_shows_it(server):
    url, engine = server(slots=1, tps=10.0)  # each 3-token request takes 0.3 s
    results = []
    threads = [threading.Thread(target=lambda: results.append(post(url, 3))) for _ in range(3)]
    for thread in threads:
        thread.start()
    time.sleep(0.1)
    text = urllib.request.urlopen(f"{url}/metrics", timeout=5).read().decode()
    assert 'vllm:num_requests_waiting{model_name="mock-7b"} 2' in text
    assert 'vllm:num_requests_running{model_name="mock-7b"} 1' in text
    for thread in threads:
        thread.join()
    queues = sorted(r["queue_seconds"] for r in results)
    assert queues[0] < 0.1 and queues[2] > 0.5  # the last one waited for two others
    assert engine.waiting == 0 and engine.running == 0 and engine.finished == 3


def test_percentile_and_buckets():
    assert loadgen.percentile([], 95) is None
    assert loadgen.percentile([1, 2, 3, 4], 50) == 2
    assert loadgen.percentile(list(range(1, 101)), 95) == 95
    records = [(0.0, 1.0, 0.5, True), (1.0, 3.0, 2.0, True), (16.0, 0.2, 0.0, True), (17.0, 9.0, None, False)]
    buckets = loadgen.summarise(records, 0.0, 15)
    assert [(b["from_s"], b["requests"], b["errors"]) for b in buckets] == [(0, 2, 0), (15, 2, 1)]
    assert buckets[0]["p95_latency_s"] == 3.0 and buckets[1]["p95_queue_s"] == 0.0
