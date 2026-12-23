# ADR 0002: vLLM as the inference server

Date: 2026-11-20. Status: accepted for this project. **Not yet measured:** nothing below comes from running these servers side by side. The real-GPU session benchmarks vLLM only.

## Decision

Serve models with vLLM's OpenAI-compatible server. Benchmark with its own `vllm bench serve`, cross-check with GuideLLM.

## Options

| Option | Status (checked 2026-11-17) | Strong at | Weak at |
|---|---|---|---|
| **vLLM** | Active; v0.34.0 on 2026-11-16 | Broad model and quantisation support (AWQ, FP8), OpenAI-compatible API, Prometheus metrics with documented names, prefix caching, a benchmark tool in the same package | Not the absolute fastest on NVIDIA hardware |
| SGLang | Active | Structured output and agent-style workloads that reuse long prefixes | Smaller operational ecosystem |
| TensorRT-LLM | Active, NVIDIA | Highest throughput on NVIDIA GPUs | A compile step per model and GPU type; NVIDIA-only |
| Text Generation Inference (Hugging Face) | **Maintenance mode since December 2025; repository archived March 2026.** Hugging Face points new users to vLLM or SGLang. | Was simple to run | Not an option for new platforms |
| llama.cpp / Ollama | Active | Laptops, CPUs, single users | Not built for many concurrent users on a data-centre GPU |
| Triton Inference Server | Active, NVIDIA | Many model types (vision, classic ML) behind one server | Extra layer for LLM-only serving |

## Why vLLM

- **Its metrics are documented by name.** The platform's alerting, autoscaling and dashboards use `vllm:num_requests_waiting`, `vllm:num_requests_running`, `vllm:kv_cache_usage_perc` and the latency histograms. Those names are in vLLM's metrics docs.
- **It reports its own memory plan at startup** ("Available KV cache memory", "GPU KV cache size"). That is what makes the capacity calculator's calibration possible without a profiler.
- **One rented card can test everything planned:** FP16 against AWQ, prefix caching on and off, two servers sharing one GPU.

## Choose something else when

- **TensorRT-LLM:** a few fixed models on NVIDIA hardware, where extra throughput is worth a build pipeline per model. Measure the gain on your own model before committing.
- **SGLang:** the workload is mostly agents or structured output with heavy prefix reuse.
- **Triton:** the same platform must also serve non-LLM models.
- **Ollama:** a single developer machine.

## At real scale

Run vLLM behind a serving layer instead of bare Deployments: KServe (used in the sibling `model-hosting` project) or llm-d (CNCF Sandbox since March 2026, v1.0.0 in October 2026), which adds KV-cache-aware routing across replicas through the Gateway API Inference Extension. Not built here.
