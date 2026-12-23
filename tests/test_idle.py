from gpuplat.idle import apply_rule, find_idle

NOW, WINDOW, STEP = 10_000.0, 600, 15


def series(namespace, pod, utils, gpu="g0", start=None):
    """One GPU's samples ending at NOW, one every STEP seconds."""
    first = NOW - STEP * (len(utils) - 1) if start is None else start
    return {"namespace": namespace, "pod": pod, "gpu": gpu, "model": "NVIDIA-L4", "node": "n1",
            "samples": [(first + i * STEP, u) for i, u in enumerate(utils)]}


def full(value):
    return [value] * (WINDOW // STEP + 1)


def idle_pods(entries, threshold=5):
    return [(f["namespace"], f["pod"]) for f in find_idle(entries, NOW, WINDOW, threshold, STEP)]


def test_idle_pod_is_found_and_busy_pod_is_not():
    entries = [series("team-a", "notebook", full(1)), series("team-a", "train", full(85))]
    assert idle_pods(entries) == [("team-a", "notebook")]


def test_pod_that_just_started_is_not_idle():
    entries = [series("team-a", "new", [0] * 5)]  # only 75 seconds of history
    assert idle_pods(entries) == []


def test_one_burst_in_the_window_keeps_the_pod():
    utils = full(0)
    utils[10] = 60
    assert idle_pods([series("team-a", "bursty", utils)]) == []


def test_burst_before_the_window_does_not_count():
    utils = [90] * 20 + full(0)
    assert idle_pods([series("team-a", "was-busy", utils)]) == [("team-a", "was-busy")]


def test_pod_with_two_gpus_is_idle_only_if_both_are():
    entries = [series("team-b", "two", full(0), gpu="g0"), series("team-b", "two", full(70), gpu="g1")]
    assert idle_pods(entries) == []
    entries[1] = series("team-b", "two", full(2), gpu="g1")
    found = find_idle(entries, NOW, WINDOW, 5, STEP)
    assert [(f["pod"], f["gpus"]) for f in found] == [("two", 2)]


def test_threshold_is_exclusive():
    assert idle_pods([series("team-a", "edge", full(5))], threshold=5) == []


class FakeCluster:
    def __init__(self):
        self.calls = []

    def flag(self, finding):
        self.calls.append(("flag", finding["pod"]))
        return "flagged"

    def reclaim(self, finding):
        self.calls.append(("reclaim", finding["pod"]))
        return "deactivated workload w"


def test_report_touches_nothing_and_reclaim_flags_first(tmp_path):
    findings = find_idle([series("team-a", "notebook", full(0))], NOW, WINDOW, 5, STEP)
    cluster = FakeCluster()
    assert apply_rule(findings, cluster, "report", tmp_path / "log.jsonl")[0]["outcome"] == "reported only"
    assert cluster.calls == []

    records = apply_rule(findings, cluster, "reclaim", tmp_path / "log.jsonl")
    assert cluster.calls == [("flag", "notebook"), ("reclaim", "notebook")]
    assert records[0]["outcome"] == "deactivated workload w"
    assert len((tmp_path / "log.jsonl").read_text().splitlines()) == 2  # every action is logged
