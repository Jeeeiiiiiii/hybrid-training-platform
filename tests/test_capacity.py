import pytest

from gpuplat.capacity import (DEFAULT_CALIBRATION, GIB, GPUS, MODELS, calibrate, cost_per_million_tokens,
                              kv_bytes_per_token, plan, weights_bytes)

LLAMA = MODELS["llama-3.1-8b"]


def test_weights_follow_bits_per_parameter():
    assert weights_bytes(LLAMA, "fp16") / GIB == pytest.approx(14.96, abs=0.01)
    assert weights_bytes(LLAMA, "awq-4bit") == pytest.approx(weights_bytes(LLAMA, "fp16") / 4)


def test_kv_cache_per_token():
    # 2 x 32 layers x 8 KV heads x 128 dims x 2 bytes = 131072 bytes per token
    assert kv_bytes_per_token(LLAMA) == 131072
    assert kv_bytes_per_token(LLAMA, "fp8") == 65536


def test_fp16_8b_fits_on_a_24gb_card_with_little_room():
    result = plan(LLAMA, "fp16", context=8192, concurrency=1, gpu_mib=GPUS["l4"])
    assert result["fits_on_one_gpu"] and result["gpus_needed"] == 1
    assert result["kv_gib_per_sequence"] == pytest.approx(1.0)
    assert 1 <= result["max_concurrency_one_gpu"] <= 5
    assert not result["calibrated"]


def test_too_much_concurrency_needs_more_gpus_or_quantisation():
    fp16 = plan(LLAMA, "fp16", context=8192, concurrency=16, gpu_mib=GPUS["l4"])
    assert not fp16["fits_on_one_gpu"] and fp16["gpus_needed"] == 2
    quantised = plan(LLAMA, "awq-4bit", context=8192, concurrency=14, gpu_mib=GPUS["l4"])
    assert quantised["fits_on_one_gpu"]


def test_does_not_fit_at_all_is_reported_not_hidden():
    result = plan(LLAMA, "fp16", context=131072, concurrency=64, gpu_mib=GPUS["l4"], max_gpus=8)
    assert result["gpus_needed"] is None


def test_cost_needs_a_measured_throughput():
    assert cost_per_million_tokens(0.5, 1, 1000) == pytest.approx(0.1389, abs=1e-4)
    with pytest.raises(ValueError):
        cost_per_million_tokens(0.5, 1, None)


def test_calibration_reproduces_the_measurement():
    # as if vLLM had printed: Available KV cache memory: 4.4 GiB / GPU KV cache size: 32000 tokens
    factors = calibrate(LLAMA, "fp16", GPUS["l4"], 0.90, measured_kv_gib=4.4, measured_kv_tokens=32000,
                        measured_weights_gib=15.4)
    assert factors["calibrated"] and factors["weights_factor"] == pytest.approx(15.4 / 14.957, abs=1e-3)
    result = plan(LLAMA, "fp16", 8000, 4, GPUS["l4"], calibration={**DEFAULT_CALIBRATION, **factors})
    assert result["weights_gib"] == pytest.approx(15.4)
    assert result["max_concurrency_one_gpu"] == 4  # 32000 cached tokens / 8000 per sequence
    assert result["calibrated"]


def test_calibration_without_a_weights_measurement_keeps_the_formula():
    factors = calibrate(LLAMA, "fp16", GPUS["l4"], 0.90, measured_kv_gib=4.0, measured_kv_tokens=32768)
    assert factors["weights_factor"] == 1.0 and not factors["weights_measured"]
    assert factors["kv_factor"] == pytest.approx(1.0)  # 4 GiB / 32768 tokens is exactly the formula
