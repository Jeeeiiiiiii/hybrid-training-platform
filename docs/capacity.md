# Capacity calculator

**Status: uncalibrated.** Everything below comes from the formula. No number here has been checked against a real GPU yet. That happens in the real-GPU session, and this page will then show the error.

## The question it answers

"How many GPUs do we need to serve this model to this many users at once?" It should be answered before buying or renting.

## The formula

GPU memory needed = **weights + KV cache + overhead**

| Part | How it is worked out | Example: Llama 3.1 8B, FP16 |
|---|---|---|
| Weights | parameters x bits per parameter / 8 | 8.03 billion x 16 / 8 = 14.96 GiB |
| KV cache per token | 2 (key and value) x layers x KV heads x head dimension x bytes per value | 2 x 32 x 8 x 128 x 2 = 131,072 bytes |
| KV cache per sequence | per token x context length | x 8,192 tokens = 1.0 GiB |
| KV cache total | per sequence x sequences in flight (worst case: all at full context) | 8 at once = 8.0 GiB |
| Overhead | CUDA context, activations, fragmentation | **1.5 GiB, assumed** |

The inference server only uses a share of the card (90% by default here), so a 24 GB L4 offers about 20.2 GiB.

## Example output (formula only)

```
python -m gpuplat.capacity --model llama-3.1-8b --precision fp16 --context 8192 --concurrency 8 --gpu l4
```

| Case | Weights | Fits on one L4? | Full-context sequences on one L4 | GPUs for 8 at once |
|---|---|---|---|---|
| FP16 | 14.96 GiB | no | 3 | 2 |
| AWQ 4-bit | 3.74 GiB | yes | 15 | 1 |

What this shows: at this concurrency the KV cache, not the weights, decides the GPU count. Quantising the weights is what frees room for it.

## What the formula cannot tell you

- **Throughput and latency.** Tokens per second, time to first token and time per output token must be measured. The calculator will not print a cost per million tokens without `--measured-tps`.
- **Real overhead.** The 1.5 GiB is a placeholder.
- **Real usage of context.** Worst case assumes every sequence is at full context. Real traffic is shorter, so real concurrency is higher. Size for the worst case, then measure.
- **Quantised weight size.** 4-bit formats keep some layers at higher precision, so real files are larger than parameters x 4 bits.

## Calibration (to be done on a real GPU)

At startup on a real GPU, vLLM prints two lines:

```
Available KV cache memory: <KV GiB> GiB
GPU KV cache size: <KV tokens> tokens
```

Those give the real bytes per cached token. Feed them in, with the memory the weights took if it was measured (from `nvidia-smi` before and after loading):

```
python -m gpuplat.capacity --model qwen2.5-7b --gpu l4 --calibrate <KV GiB> <KV tokens> --measured-weights-gib <GiB>
```

This writes `config/calibration.json` with a correction factor for weights, one for the KV cache, and the measured overhead. Later runs take `--calibration config/calibration.json`. If the formula turns out to be within a few percent already, this page will say so.

## Model and GPU numbers

Architecture numbers (parameters, layers, KV heads, head dimension) are taken from each model's public `config.json`. Check them against the exact checkpoint served. GPU memory figures are what the driver reports as usable.
