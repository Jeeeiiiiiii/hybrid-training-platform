# Runbook: a model server runs out of GPU memory

**Exercised so far:** nothing on hardware. This is written from vLLM's documentation and the capacity formula in `docs/capacity.md`. The real-GPU session's step 3 (`real-gpu/03-oom.sh`) causes this failure on purpose; update this page with what the logs actually said.

GPU memory on an inference server is weights + KV cache + overhead. The server fails in one of two ways, depending on when memory runs out.

## Symptoms

**At startup: the server refuses to start or crash-loops.**

- The pod restarts; `kubectl logs deploy/<server> --previous` shows an error about KV cache size, for example that the maximum sequence length is larger than the number of tokens the KV cache can hold, or that there is no memory left for cache blocks.
- Or a plain CUDA out-of-memory error while loading weights.

**Under load: it runs, but slowly, or some requests fail.**

- The log warns that requests are being preempted for lack of KV cache space.
- `vllm:kv_cache_usage_perc` stays near 1.
- `vllm:num_requests_waiting` grows while `vllm:num_requests_running` stays flat.
- Time to first token jumps under load.

**On a shared GPU (time-slicing):** a server that worked starts failing when another workload lands on the same GPU. Time-slicing has no memory isolation between slots.

## 1. Find out which case it is (5 minutes)

```bash
kubectl get pods -l app=vllm
kubectl logs deploy/<server> --previous | grep -iE "KV cache|out of memory|max seq len|preempt" | tail -20
nvidia-smi    # on the node: who holds memory, and how much
```

Note the startup lines `Available KV cache memory` and `GPU KV cache size`: they say how much room the cache actually got.

## 2. Check the numbers before changing anything (5 minutes)

```bash
python -m gpuplat.capacity --model <model> --precision <fp16|awq-4bit> --context <max-model-len> \
  --concurrency <expected sequences> --gpu <card> --calibration config/calibration.json
```

If it says the configuration doesn't fit, the fix is a configuration change, not a restart.

## 3. Fix, cheapest first

| Change | Effect | Cost |
|---|---|---|
| Lower `--max-model-len` to what clients really send | Less KV cache per sequence | Longer prompts get rejected |
| Lower `--max-num-seqs` | Fewer sequences in memory at once | Lower peak throughput |
| `--kv-cache-dtype fp8` | Half the KV cache memory | Small quality risk; check on your eval set |
| Raise `--gpu-memory-utilization` | More memory for cache | Only if nothing else uses that GPU |
| Serve a quantised model (AWQ, FP8) | Weights shrink by 2 to 4 times | Quality check needed; a different artefact to manage |
| Two GPUs with tensor parallelism | Twice the memory | Twice the GPU cost |
| On a shared GPU: give each server a fixed share (`--gpu-memory-utilization` values adding up to under 1), or use MIG | Stops one tenant starving another | MIG needs A100/H100-class cards |

Apply the change through the deployment's config (Git), not by editing the live object.

## 4. Check it worked

- The pod is Ready and has not restarted for 10 minutes.
- The startup log shows a KV cache size big enough for the expected concurrency.
- Under normal load, `vllm:kv_cache_usage_perc` stays below about 0.9 and the preemption warnings stop.
- A benchmark at the expected concurrency passes the regression check:
  `python -m gpuplat.bench check --baseline <baseline.json> --current <new.json>`

## Prevent

- Size every new model with the calculator before deploying, and calibrate the calculator on the real card once.
- Alert on `vllm:kv_cache_usage_perc > 0.9` for 10 minutes, and on pod restarts of model servers.
- Don't share a GPU between model servers by time-slicing without fixed memory shares.
