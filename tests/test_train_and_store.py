"""The checkpoint contract, run for real: the training job against the checkpoint store."""
import json
import os
import pathlib
import subprocess
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture()
def store(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "platform"))
    import ckpt_store
    monkeypatch.setattr(ckpt_store, "DATA", tmp_path.resolve())
    server = ThreadingHTTPServer(("127.0.0.1", 0), ckpt_store.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    sys.path.remove(str(ROOT / "platform"))


def put(url, value):
    request = urllib.request.Request(url, data=json.dumps(value).encode(), method="PUT")
    urllib.request.urlopen(request, timeout=5).close()


def run_job(url, steps, extra_env=None):
    env = {**os.environ, "CKPT_URL": url, "TOTAL_STEPS": str(steps), "CKPT_EVERY": "4", "STEP_SECONDS": "0",
           **(extra_env or {})}
    out = subprocess.run([sys.executable, str(ROOT / "jobs" / "train.py")], env=env,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    line = [l for l in out.stdout.splitlines() if l.startswith("RESULT ")][0]
    return json.loads(line[len("RESULT "):])


def test_store_round_trip_and_404(store):
    put(f"{store}/run1/a.json", {"x": 1})
    with urllib.request.urlopen(f"{store}/run1/a.json", timeout=5) as response:
        assert json.load(response) == {"x": 1}
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(f"{store}/run1/missing.json", timeout=5)
    assert error.value.code == 404


def test_store_refuses_paths_outside_its_directory(store):
    request = urllib.request.Request(f"{store}/../escape.json", data=b"{}", method="PUT")
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(request, timeout=5)
    assert error.value.code == 400


def test_job_runs_to_the_end_from_nothing(store):
    result = run_job(f"{store}/fresh", 10)
    assert result["steps"] == 10 and len(result["runs"]) == 1
    assert result["runs"][0]["resumed_from_step"] == 0


def test_job_resumes_from_the_checkpoint_and_counts_lost_steps(store):
    # as if a first run had checkpointed at step 8 and been killed at step 11
    run_job(f"{store}/resume", 8)
    put(f"{store}/resume/heartbeat.json", {"step": 11})
    result = run_job(f"{store}/resume", 20, {"NODE_NAME": "other-node"})
    assert result["steps"] == 20 and len(result["runs"]) == 2
    assert result["runs"][1] == {**result["runs"][1], "resumed_from_step": 8, "last_step_before_stop": 11,
                                 "lost_steps": 3, "node": "other-node"}


def test_job_fails_instead_of_restarting_when_the_store_is_down():
    env = {**os.environ, "CKPT_URL": "http://127.0.0.1:9/none", "TOTAL_STEPS": "5", "STEP_SECONDS": "0"}
    out = subprocess.run([sys.executable, str(ROOT / "jobs" / "train.py")], env=env,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode != 0 and "RESULT" not in out.stdout
