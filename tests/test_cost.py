import pytest

from gpuplat.cost import gpu_hours, price, to_markdown

STEP = 60


def series(namespace, model, utils):
    return {"namespace": namespace, "pod": "p", "gpu": "g", "model": model, "node": "n",
            "samples": [(i * STEP, u) for i, u in enumerate(utils)]}


def test_one_gpu_for_an_hour_at_half_use():
    totals = gpu_hours([series("team-a", "NVIDIA-L4", [50] * 60)], STEP)
    row = totals[("team-a", "NVIDIA-L4")]
    assert row["allocated_hours"] == pytest.approx(1.0)
    assert row["used_hours"] == pytest.approx(0.5)


def test_two_gpus_add_up_and_teams_stay_separate():
    entries = [series("team-a", "NVIDIA-L4", [100] * 60), series("team-a", "NVIDIA-L4", [0] * 60),
               series("team-b", "NVIDIA-L4", [100] * 30)]
    totals = gpu_hours(entries, STEP)
    assert totals[("team-a", "NVIDIA-L4")]["allocated_hours"] == pytest.approx(2.0)
    assert totals[("team-a", "NVIDIA-L4")]["used_hours"] == pytest.approx(1.0)
    assert totals[("team-b", "NVIDIA-L4")]["allocated_hours"] == pytest.approx(0.5)


def test_idle_cost_is_idle_hours_times_price():
    rows = price(gpu_hours([series("team-a", "NVIDIA-L4", [10] * 120)], STEP), {"NVIDIA-L4": 0.5})
    assert rows[0]["idle_hours"] == pytest.approx(1.8)
    assert rows[0]["idle_cost"] == pytest.approx(0.9)
    assert rows[0]["used_percent"] == pytest.approx(10)
    assert "team-a" in to_markdown(rows)


def test_missing_price_is_an_error_not_a_zero():
    with pytest.raises(KeyError):
        price(gpu_hours([series("team-a", "NVIDIA-H100", [10])], STEP), {"NVIDIA-L4": 0.5})


def test_bad_utilisation_values_are_clamped():
    totals = gpu_hours([series("team-a", "NVIDIA-L4", [150, -5])], STEP)
    assert totals[("team-a", "NVIDIA-L4")]["used_hours"] == pytest.approx(STEP / 3600)
