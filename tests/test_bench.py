import json

from gpuplat.bench import compare, load_run, main, to_markdown

BASE = {"max_concurrency": 8, "completed": 200, "output_throughput": 1000.0, "request_throughput": 8.0,
        "mean_ttft_ms": 100.0, "p99_ttft_ms": 300.0, "mean_tpot_ms": 20.0, "p99_tpot_ms": 40.0}


def test_same_numbers_pass():
    assert compare(BASE, dict(BASE), 10) == []


def test_small_change_inside_tolerance_passes():
    assert compare(BASE, {**BASE, "output_throughput": 950.0, "p99_ttft_ms": 320.0}, 10) == []


def test_throughput_drop_is_a_regression():
    problems = compare(BASE, {**BASE, "output_throughput": 850.0}, 10)
    assert [(p["metric"], p["change_percent"]) for p in problems] == [("output_throughput", -15.0)]


def test_latency_rise_is_a_regression_and_a_fall_is_not():
    assert [p["metric"] for p in compare(BASE, {**BASE, "p99_ttft_ms": 400.0}, 10)] == ["p99_ttft_ms"]
    assert compare(BASE, {**BASE, "p99_ttft_ms": 100.0, "output_throughput": 2000.0}, 10) == []


def test_missing_metric_fails_instead_of_passing():
    current = {k: v for k, v in BASE.items() if k != "p99_tpot_ms"}
    problems = compare(BASE, current, 10)
    assert problems == [{"metric": "p99_tpot_ms", "reason": "missing", "baseline": 40.0, "current": None}]


def test_cli_check_exit_code_and_report(tmp_path, capsys):
    (tmp_path / "fp16-c8.json").write_text(json.dumps(BASE))
    (tmp_path / "new-c8.json").write_text(json.dumps({**BASE, "output_throughput": 500.0}))
    assert main(["check", "--baseline", str(tmp_path / "fp16-c8.json"), "--current", str(tmp_path / "fp16-c8.json")]) == 0
    assert main(["check", "--baseline", str(tmp_path / "fp16-c8.json"), "--current", str(tmp_path / "new-c8.json")]) == 1
    assert load_run(tmp_path / "fp16-c8.json")["output_throughput"] == 1000.0
    assert "fp16-c8.json" in to_markdown([load_run(tmp_path / "fp16-c8.json")])
    assert main(["report", str(tmp_path)]) == 0
    assert "Output tok/s" in capsys.readouterr().out
