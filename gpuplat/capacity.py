"""Capacity calculator for LLM serving: VRAM, GPU count, concurrency, cost per million tokens.

Memory on the GPU = weights + KV cache + overhead.

  weights   = parameters x bits per parameter / 8
  KV cache  = 2 (key and value) x layers x KV heads x head dimension x bytes per value,
              per token, per sequence. Worst case: every concurrent sequence at full context.
  overhead  = CUDA context, activations, fragmentation. An ASSUMPTION until calibrated.

The formula is public and this file adds nothing to it. What it adds:
  - calibration: correction factors measured on a real GPU (see `calibrate`)
  - cost per million output tokens, which needs a MEASURED throughput. The calculator
    refuses to invent one.

Everything here is UNCALIBRATED until docs/results has a real-GPU run.
"""
import argparse
import json
import math
import pathlib
import sys

GIB = 1024 ** 3

# Architecture numbers are from each model's public config.json. qwen2.5-7b was checked
# against Qwen/Qwen2.5-7B-Instruct on 2026-11-17; the other two are from memory, so check
# them against the config of the exact checkpoint you serve.
MODELS = {
    "llama-3.1-8b": {"params": 8.03e9, "layers": 32, "kv_heads": 8, "head_dim": 128},
    "mistral-7b": {"params": 7.24e9, "layers": 32, "kv_heads": 8, "head_dim": 128},
    "qwen2.5-7b": {"params": 7.61e9, "layers": 28, "kv_heads": 4, "head_dim": 128},
}
# Memory the driver reports as usable, in MiB.
GPUS = {
    "l4": 23034,
    "a10g": 23028,
    "rtx4090": 24564,
    "a100-80gb": 81920,
}
WEIGHT_BITS = {"fp16": 16, "bf16": 16, "fp8": 8, "int8": 8, "awq-4bit": 4, "gptq-4bit": 4}
KV_BYTES = {"fp16": 2, "fp8": 1}
DEFAULT_CALIBRATION = {"weights_factor": 1.0, "kv_factor": 1.0, "overhead_gib": 1.5, "calibrated": False}


def weights_bytes(model, precision, calibration=DEFAULT_CALIBRATION):
    return model["params"] * WEIGHT_BITS[precision] / 8 * calibration["weights_factor"]


def kv_bytes_per_token(model, kv_dtype="fp16", calibration=DEFAULT_CALIBRATION):
    return 2 * model["layers"] * model["kv_heads"] * model["head_dim"] * KV_BYTES[kv_dtype] * calibration["kv_factor"]


def plan(model, precision, context, concurrency, gpu_mib, gpu_memory_utilization=0.90,
         kv_dtype="fp16", calibration=DEFAULT_CALIBRATION, max_gpus=8):
    """Smallest power-of-two GPU count that holds the weights plus worst-case KV cache."""
    weights = weights_bytes(model, precision, calibration)
    per_sequence = kv_bytes_per_token(model, kv_dtype, calibration) * context
    kv_needed = per_sequence * concurrency
    overhead = calibration["overhead_gib"] * GIB
    usable_per_gpu = gpu_mib * 1024 ** 2 * gpu_memory_utilization

    def kv_budget(gpus):
        return gpus * (usable_per_gpu - overhead) - weights

    gpus = None
    count = 1
    while count <= max_gpus:
        if kv_budget(count) >= kv_needed:
            gpus = count
            break
        count *= 2
    budget_one = kv_budget(1)
    return {
        "weights_gib": weights / GIB,
        "kv_gib_per_sequence": per_sequence / GIB,
        "kv_gib_needed": kv_needed / GIB,
        "overhead_gib_per_gpu": overhead / GIB,
        "usable_gib_per_gpu": usable_per_gpu / GIB,
        "total_gib_needed": (weights + kv_needed + overhead) / GIB,
        "fits_on_one_gpu": budget_one >= kv_needed,
        "max_concurrency_one_gpu": max(0, math.floor(budget_one / per_sequence)) if budget_one > 0 else 0,
        "gpus_needed": gpus,  # None: does not fit on max_gpus
        "calibrated": bool(calibration.get("calibrated")),
    }


def cost_per_million_tokens(gpu_hour_price, gpus, measured_tokens_per_second):
    """Needs a measured throughput at the target SLO. There is no formula for this."""
    if not measured_tokens_per_second or measured_tokens_per_second <= 0:
        raise ValueError("cost per million tokens needs a measured tokens/second")
    return gpu_hour_price * gpus / (measured_tokens_per_second * 3600) * 1e6


def calibrate(model, precision, gpu_mib, gpu_memory_utilization,
              measured_kv_gib, measured_kv_tokens, measured_weights_gib=None, kv_dtype="fp16"):
    """Correction factors from one real run.

    vLLM prints two lines at startup on a real GPU:
        Available KV cache memory: <measured_kv_gib> GiB
        GPU KV cache size: <measured_kv_tokens> tokens
    Those two give the real bytes per cached token. If the memory taken by the weights
    is also known (from nvidia-smi before and after loading), pass it too; otherwise the
    formula's weight size is kept and any error lands in the overhead figure.
    """
    predicted_weights = weights_bytes(model, precision) / GIB
    weights = measured_weights_gib if measured_weights_gib else predicted_weights
    usable = gpu_mib * 1024 ** 2 * gpu_memory_utilization / GIB
    measured_per_token = measured_kv_gib * GIB / measured_kv_tokens
    return {
        "weights_factor": weights / predicted_weights,
        "kv_factor": measured_per_token / kv_bytes_per_token(model, kv_dtype),
        "overhead_gib": max(0.0, usable - weights - measured_kv_gib),
        "weights_measured": bool(measured_weights_gib),
        "calibrated": True,
    }


def load_calibration(path):
    if not path:
        return dict(DEFAULT_CALIBRATION)
    return {**DEFAULT_CALIBRATION, **json.loads(pathlib.Path(path).read_text(encoding="utf-8"))}


def main(argv=None):
    parser = argparse.ArgumentParser(description="LLM serving capacity: VRAM, GPUs, concurrency, cost.")
    parser.add_argument("--model", choices=sorted(MODELS), required=True)
    parser.add_argument("--precision", choices=sorted(WEIGHT_BITS), default="fp16")
    parser.add_argument("--kv-dtype", choices=sorted(KV_BYTES), default="fp16")
    parser.add_argument("--context", type=int, default=8192, help="tokens per sequence, prompt plus output")
    parser.add_argument("--concurrency", type=int, default=8, help="sequences in flight at once")
    parser.add_argument("--gpu", choices=sorted(GPUS), required=True)
    parser.add_argument("--gpu-memory-utilization", type=float, default=0.90)
    parser.add_argument("--calibration", help="JSON file written by --calibrate")
    parser.add_argument("--gpu-hour-price", type=float)
    parser.add_argument("--measured-tps", type=float, help="measured output tokens/second at the target SLO")
    parser.add_argument("--calibrate", nargs=2, type=float, metavar=("KV_GIB", "KV_TOKENS"),
                        help="vLLM's 'Available KV cache memory' and 'GPU KV cache size'; writes --calibration-out")
    parser.add_argument("--measured-weights-gib", type=float, help="optional, with --calibrate")
    parser.add_argument("--calibration-out", default="config/calibration.json")
    args = parser.parse_args(argv)
    model, gpu_mib = MODELS[args.model], GPUS[args.gpu]

    if args.calibrate:
        factors = calibrate(model, args.precision, gpu_mib, args.gpu_memory_utilization,
                            args.calibrate[0], args.calibrate[1], args.measured_weights_gib, kv_dtype=args.kv_dtype)
        factors["measured_on"] = {"model": args.model, "precision": args.precision, "gpu": args.gpu}
        pathlib.Path(args.calibration_out).write_text(json.dumps(factors, indent=2), encoding="utf-8")
        print(json.dumps(factors, indent=2))
        return 0

    result = plan(model, args.precision, args.context, args.concurrency, gpu_mib,
                  args.gpu_memory_utilization, args.kv_dtype, load_calibration(args.calibration))
    if args.gpu_hour_price and args.measured_tps and result["gpus_needed"]:
        result["cost_per_million_output_tokens"] = cost_per_million_tokens(
            args.gpu_hour_price, result["gpus_needed"], args.measured_tps)
    if not result["calibrated"]:
        result["warning"] = "UNCALIBRATED: formula only, overhead is an assumption"
    print(json.dumps({k: (round(v, 3) if isinstance(v, float) else v) for k, v in result.items()}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
