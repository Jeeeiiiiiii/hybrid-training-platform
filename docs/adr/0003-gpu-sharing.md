# ADR 0003: how to share one GPU between workloads

Date: 2026-11-20. Status: accepted for the real-GPU session; the production recommendation is below. **Not yet measured:** the session measures time-slicing only. Nothing else here was run.

## The problem

A model server for one team rarely needs a whole 24 to 80 GB GPU. Giving each its own GPU wastes money; packing several onto one GPU risks one tenant slowing or crashing another.

## Options

| Option | Memory isolation | Fault isolation | Per-pod GPU metrics | Hardware | Notes |
|---|---|---|---|---|---|
| **Time-slicing** (NVIDIA device plugin) | **None** | **None** | **Lost**: DCGM can't attribute use to containers | Any NVIDIA GPU | Ships with the GPU Operator; one ConfigMap. Requesting two slices does not give twice the compute. |
| MIG (Multi-Instance GPU) | Yes, hardware partitions | Yes | Yes, per instance | Data-centre cards such as A30, A100, H100 | Fixed partition sizes; repartitioning needs the GPU drained |
| MPS (Multi-Process Service) | Limits can be set | Weak: a fault can affect all clients | Partial | Any recent NVIDIA GPU | Better throughput than time-slicing for small kernels |
| HAMi | Yes, enforced in software | No | Yes | Any NVIDIA GPU (and some other vendors) | CNCF Incubating, v2.11.0 (2026-11-04). Not tested here. |
| KAI Scheduler GPU fractions | Scheduling-level | No | Depends on the layer below | Any | Pairs with one of the mechanisms above; tested here only for queues (ADR 0001) |

## Decision for the real-GPU session

**Time-slicing**, with a fixed memory share per vLLM server (`--gpu-memory-utilization 0.42` each, two servers). It is the only option that works on a rented 24 GB card without extra software, and the point of the session is to **measure what it costs**: the slowdown each server sees when the other is busy, and the per-pod metrics it takes away.

Time-slicing is turned on **last** in the session for that reason. Once it is on, the idle rule and the per-team cost view can no longer tell which pod used the GPU.

## Recommendation for production

- **Cards with MIG:** use MIG for anything multi-tenant. Hardware isolation is what makes per-team quotas and per-team cost honest.
- **Cards without MIG:** HAMi if memory isolation is required; time-slicing only inside one team, where a noisy neighbour is the team's own problem.
- **Never** time-slice between teams that are charged separately: the cost view can't split the bill.

## What would change this

- A measured time-slicing slowdown small enough for the latency targets (session step 4) makes it acceptable for internal, single-team inference.
- A HAMi test on the rented card showing working memory limits and per-pod metrics would make it the default for cards without MIG.
