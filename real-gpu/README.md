# Real-GPU session kit

**Status: prepared, never run.** These scripts were written from documentation on 2026-11-17 and only syntax-checked. Expect to fix things in the first 30 minutes. Everything the session produces goes to `real-gpu/results/`.

The session turns the lab into evidence from real hardware: a GPU node built from a bare machine, the same team policy file applied to it, real DCGM metrics, real benchmarks, and a real out-of-memory failure.

## What to rent

| Need | Why |
|---|---|
| A **full virtual machine with sudo**, not a container-style rental | Kubernetes and the GPU Operator can't be installed inside a rented container |
| Ubuntu 22.04 or 24.04 with the NVIDIA driver already installed (`nvidia-smi` works) | The scripts reuse the host driver |
| One GPU with 24 GB (L4, A10G, RTX 4090 or similar) | The FP16 model needs about 15 GB plus cache |
| 8+ vCPU, 32+ GB RAM, 100+ GB disk | Images and two models are about 35 GB of downloads |
| Outbound internet | Docker Hub, GitHub, Hugging Face, NVIDIA registry |

No Hugging Face account is needed: both models are Apache-2.0 and not gated.

## Before you rent (do these at home, they cost nothing)

1. Get the repo onto a place the machine can reach it. Either push it, or plan to copy it: `scp -r hybrid-training-platform <user>@<host>:~/`.
2. Read each script once so nothing in it surprises you.
3. Decide the hard stop. Suggested: **4 hours**. Set a phone timer when the machine starts.
4. If the GPU is not an L4, set `CALC_GPU` to the nearest entry in `gpuplat/capacity.py` (`l4`, `a10g`, `rtx4090`), or add the card.
5. Put the card's real price per hour in `config/gpu-prices.json` under the name `nvidia-smi` prints.

## The session

Run from the repo root on the rented machine. Each script prints a timeline with minutes since the start.

| Step | Script | Budget | What it proves |
|---|---|---|---|
| 1 | `bash real-gpu/01-cluster.sh` | 40 min | A GPU node built from nothing: container toolkit, k3s, NVIDIA GPU Operator, `nvidia-smi` inside a pod |
| 2 | `bash real-gpu/02-serve-and-bench.sh` | 80 min | Real DCGM metrics and the Grafana dashboard; calculator calibrated against vLLM's own memory report; FP16 and AWQ benchmarks at concurrency 1/4/16/32; regression check; idle rule on a real idle GPU and a real busy one; cold start with and without cached weights (`results/cold-start.txt`) |
| 3 | `bash real-gpu/03-oom.sh` | 15 min | A deliberate failure: too little memory for the context. Did the calculator predict it? |
| 4 | `bash real-gpu/04-sharing-and-policy.sh` | 50 min | Time-slicing; the **same** `deploy/kueue/policy.yaml` on a real device plugin (M1 scenario, checkpointing to the same store as the lab); slowdown when two servers share one GPU |
| 5 | `bash real-gpu/99-collect.sh` | 10 min | One archive to copy off |

**Screenshots to take by hand** (the scripts can't): the Grafana dashboard at the end of step 2 (real idle and busy GPU, per team) and at the end of step 4 (queues and quota). Step 2 prints the port-forward command.

Then copy the archive to the laptop, **destroy the machine**, and check billing stopped.

## Stop rules

- **Step 1 not finished after 60 minutes:** stop fighting Kubernetes. Run the fallback below so the session still yields benchmarks and the calibration, and write down what blocked step 1. That is a finding.
- **3 hours in:** skip whatever is left of step 4's sharing test and go to collect.
- **4 hours:** collect and destroy, whatever state it is in.
- Short on time in step 2: `SKIP_PREFIX=1 bash real-gpu/02-serve-and-bench.sh` skips the prefix-caching comparison.

## Fallback: benchmarks without Kubernetes

```bash
docker run -d --name vllm --runtime nvidia --gpus all --ipc=host -p 8000:8000 \
  -v /var/lib/hf-cache:/root/.cache/huggingface vllm/vllm-openai:v0.34.0 \
  --model Qwen/Qwen2.5-7B-Instruct --served-model-name fp16 --max-model-len 8192
docker logs -f vllm      # wait for the KV cache lines and "Application startup complete"
docker exec vllm vllm bench serve --base-url http://localhost:8000 --model fp16 \
  --dataset-name random --random-input-len 512 --random-output-len 128 --ignore-eos \
  --num-prompts 200 --max-concurrency 16 --save-result --result-dir /tmp/bench
```

## Why the steps are in this order

Time-slicing comes last on purpose. Once it is on, the DCGM exporter can no longer say which pod used the GPU, so the idle rule and the per-team cost view stop working per pod. That is a real production trade-off: **sharing a GPU by time-slicing costs you per-team visibility.** Step 4 saves a metrics sample that shows it.

## Not verified (check these first if something fails)

| Item | Risk | Where to look |
|---|---|---|
| `vllm bench serve` flags `--random-input-len`, `--random-output-len`, `--ignore-eos`, `--result-dir`, `--result-filename`, `--base-url` | Written from memory. `--max-concurrency`, `--request-rate`, `--num-prompts`, `--dataset-name`, `--save-result`, `--percentile-metrics` were confirmed. | Step 2 saves `results/02-bench-help.txt` before the first benchmark |
| Result JSON key names read by `gpuplat/bench.py` | From memory. A missing key shows as "missing" in the report and fails the check; it is never guessed. | Open one file in `results/bench/` |
| Image tag `vllm/vllm-openai:v0.34.0` | Tag format assumed. Override with `VLLM_IMAGE=vllm/vllm-openai:latest`. | Docker Hub |
| k3s picking up the NVIDIA runtime, and the GPU Operator working with `driver.enabled=false`, `toolkit.enabled=false` on k3s | Each half is documented; the combination was not run. | Script 1 stops with a hint if k3s did not detect the runtime |
| `--no-enable-prefix-caching` | From memory. The script skips that comparison if the server fails to start. | `vllm serve --help` |
| The "Model loading took" log line | Not confirmed, so calibration does not depend on it. It uses "Available KV cache memory" and "GPU KV cache size", which were confirmed. | `results/vllm-fp16-full.log` |
| The out-of-memory step actually failing at 70% memory | Depends on the card. A mismatch is recorded as a finding. | `results/03-result.txt` |
| Real DCGM label names (`pod`, `namespace`, `modelName`) matching the simulated ones | Expected to match; the simulator copies them. | `results/02-dcgm-sample.json` |

## After the session

1. Copy `results/` into `docs/results/real-gpu/`.
2. Fill the README results table with the real numbers, naming the GPU and the session length.
3. Update `docs/capacity.md` with the calculator's error before and after calibration.
4. Update `docs/transferability.md`: the "does not show hardware operations" line comes out.
