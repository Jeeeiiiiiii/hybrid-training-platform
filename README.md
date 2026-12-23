# Hybrid Training Platform: the on-prem GPU side

**Problem:** a company buys expensive GPUs, then teams fight over them or leave them reserved and idle. This repo turns a pool of GPUs into a shared platform with team quotas, borrowing and preemption, and measures what that costs the jobs that get preempted.

**Status:**

| Part | State |
|---|---|
| M1 team quotas, borrowing, preemption | Done, 13/13 on simulated GPUs |
| M2 idle-GPU rule, cost view, capacity calculator | Done as tested logic, 9/9 |
| M3 GPU node failure, stuck-job check, runbooks | Built; **scenario not run yet** |
| M4 autoscaling a model server (KEDA) | Built; **scenario not run yet** |
| Grafana dashboard | Built; **not deployed yet** |
| Real-GPU session | Prepared ([real-gpu/README.md](real-gpu/README.md)), not run. **No hardware numbers in this repo yet.** |

## Read this first: what is simulated

The cluster in this phase has **no GPU**. [fake-gpu-operator](https://github.com/run-ai/fake-gpu-operator) makes kind nodes advertise `nvidia.com/gpu`. Scheduling decisions, their timings and checkpoint/resume are real. Nothing here measures GPU performance. See [docs/transferability.md](docs/transferability.md) for what carries over to production and what doesn't.

## How it fits together

```mermaid
flowchart LR
  subgraph teams[Teams]
    A[team-a Jobs]
    B[team-b Jobs]
  end
  subgraph cluster[Kubernetes cluster]
    K[Kueue<br/>quotas, borrowing, preemption<br/>deploy/kueue/policy.yaml]
    S[kube-scheduler]
    subgraph large[GPU pool: large, 2 nodes]
      N1[node]
      N2[node]
    end
    subgraph small[GPU pool: small]
      N3[node]
    end
    C[(checkpoint store<br/>platform/ckpt_store.py)]
    D[DCGM exporter<br/>per GPU node]
    P[Prometheus]
    G[Grafana dashboard]
    M[model servers<br/>vLLM, or the mock]
    KE[KEDA]
  end
  T[gpuplat tools<br/>idle rule, cost view,<br/>stuck-job check, calculator,<br/>benchmark check]
  A & B --> K --> S --> large & small
  large & small -. checkpoints .-> C
  D --> P --> G
  K -. metrics .-> P
  M -. vllm metrics .-> P --> KE -- scales --> M
  P --> T
  T -- flag / reclaim --> K
```

## Results so far (lab, simulated GPUs)

Scenario: team A runs one job inside its quota and one on GPUs borrowed from idle team B. Team B then asks for its GPUs back.

| Measure | Value |
|---|---|
| Team B wait to get its own GPUs back | 1 s |
| Borrower preempted, in-quota job untouched | yes |
| Borrower's work lost | 0, 25 and 26 steps in three runs, always under the 40-step checkpoint interval |
| Borrower finished after resuming | 480/480 steps, same final model |
| Checks | 13/13, [docs/results/m1-contention.md](docs/results/m1-contention.md) |

**The deliberate failure that taught something:** the first run passed only 7/13. Kueue preempted team A's in-quota job instead of the borrower, because it tracks borrowing per queue, not per job. Two priority classes (`standard`, `opportunistic`) fixed it. The policy is in [deploy/kueue/policy.yaml](deploy/kueue/policy.yaml).

**Scheduler comparison:** the same scenario also ran under KAI Scheduler (10/10). KAI evicted the right job without a priority rule; Kueue was kept for per-GPU-type quota and multi-cluster queues. See [ADR 0001](docs/adr/0001-kueue-for-queues-and-quotas.md).

## Tools

| Tool | What it does | Checked by |
|---|---|---|
| `gpuplat/idle.py` | Finds pods holding GPUs below a utilisation threshold for a whole window. Flags them, or reclaims by deactivating the Kueue workload (reversible). Logs every action. | 7 unit tests; scenario 9/9, [docs/results/m2-idle-and-cost.md](docs/results/m2-idle-and-cost.md) |
| `gpuplat/cost.py` | GPU-hours allocated vs. used per team, priced. | 5 unit tests; same scenario |
| `gpuplat/stuck.py` | Finds jobs Kueue admitted (quota held) that no node can run, e.g. after a GPU node fails. Exit code 1 when it finds any, for alerting. | 6 unit tests; M3 scenario (not run yet) |
| `gpuplat/bench.py` | Turns `vllm bench serve` results into a table and fails a run that regressed against a baseline. | 6 unit tests; never run on real results |
| `gpuplat/capacity.py` | VRAM, GPU count and concurrency for an LLM; cost per million tokens from a measured throughput. | 8 unit tests; **uncalibrated**, see [docs/capacity.md](docs/capacity.md) |
| `platform/ckpt_store.py` | Minimal shared checkpoint store, so a job can resume on another node | 5 tests with the real training job |
| `platform/mock_llm_server.py`, `platform/loadgen.py` | Stand-in model server with vLLM's queue metrics, and a load generator, for autoscaling without a GPU | 3 unit tests |

The GPU tools read the standard DCGM metric (`DCGM_FI_DEV_GPU_UTIL`), so they run unchanged against a real DCGM exporter. Their output on simulated GPUs is not a result.

## Runbooks and decisions

- Runbooks: [GPU node lost](docs/runbooks/gpu-node-lost.md), [model server out of GPU memory](docs/runbooks/vram-oom.md), [job waits and never starts](docs/runbooks/quota-starvation.md)
- Decisions: [0001 Kueue for queues and quotas](docs/adr/0001-kueue-for-queues-and-quotas.md), [0002 vLLM for inference](docs/adr/0002-vllm-for-inference.md), [0003 how to share a GPU](docs/adr/0003-gpu-sharing.md)
- Design only: [overflow to a cloud cluster with MultiKueue](docs/design/multikueue-overflow.md)

## Run it

Needs Docker (about 3 GB free for this profile), kind, kubectl, Helm, Python 3.12. Windows PowerShell:

```powershell
.\scripts\cluster.ps1 up      # 4-node kind cluster
.\scripts\deploy.ps1          # simulated GPUs, Kueue, team queues, checkpoint store, Prometheus, Grafana (first run 10+ minutes)
python -P scenarios\m1_contention.py      # about 4 minutes
python -P scenarios\m2_idle_and_cost.py   # about 4 minutes
python -P scenarios\m3_node_failure.py    # about 4 minutes
.\scripts\deploy-autoscaling.ps1          # KEDA and the mock model server
python -P scenarios\m4_autoscale.py       # about 12 minutes, two runs
python -m pytest -q                       # 40 unit tests, no cluster needed
# Grafana: kubectl --kubeconfig .local\kubeconfig.yaml -n monitoring port-forward svc/grafana 3000:3000
# optional, KAI comparison: install KAI (see Versions), then
python -P scenarios\m1_contention_kai.py
.\scripts\cluster.ps1 stop    # or: down
```

## Layout

| Path | What |
|---|---|
| `deploy/kind/` | cluster definition: control plane, two nodes in the `large` pool, one in `small` |
| `deploy/fake-gpu/` | simulated GPU pools: 2 x 2 "A100", 1 x 4 "L4" |
| `deploy/kueue/policy.yaml` | the team policy: quotas, borrowing, preemption, priorities. Same file on every cluster |
| `deploy/kueue/flavors-sim.yaml` | which nodes back each GPU pool on the simulated cluster |
| `deploy/kueue/controller-config.yaml` | Kueue controller settings (adds quota and usage metrics) |
| `deploy/platform/` | checkpoint store |
| `deploy/monitoring/` | Prometheus (DCGM, Kueue, vLLM), Grafana and the dashboard JSON |
| `deploy/serving/` | mock model server and the KEDA ScaledObject |
| `gpuplat/` | idle rule, cost view, stuck-job check, capacity calculator, benchmark regression check |
| `platform/` | checkpoint store, mock model server, load generator |
| `jobs/train.py` | small CPU training job that checkpoints and resumes |
| `scenarios/` | end-to-end stories with pass/fail checks |
| `real-gpu/` | scripts and checklist for the rented-GPU session (prepared, not yet run) |
| `config/gpu-prices.json` | example prices per GPU-hour (replace with your own) |
| `docs/results/` | scenario output |
| `docs/runbooks/`, `docs/adr/`, `docs/design/` | operations, decisions, designs not built |
| `docs/transferability.md` | lab versus production, and what this does not show |

## Versions

| Component | Version |
|---|---|
| kind | 0.33.0 (node image Kubernetes 1.37.0) |
| fake-gpu-operator | 0.2.1 |
| Kueue | 0.20.6 (API `kueue.x-k8s.io/v1beta2`) |
| KEDA | 2.21.1 (tested upstream on Kubernetes 1.34 to 1.36; this lab runs 1.37) |
| Prometheus | 3.5.0 |
| Grafana | 13.2.6 |
| KAI Scheduler (comparison only) | 0.18.8, `helm upgrade -i kai-scheduler oci://ghcr.io/kai-scheduler/kai-scheduler/kai-scheduler -n kai-scheduler --create-namespace --version v0.18.8` |
| Job and mock images | python:3.12-slim |

## Gotchas

- fake-gpu-operator's README doesn't mention kind. It works: label the nodes, make the `gpu-operator` namespace privileged, install the chart.
- Its images pull slowly. The first Helm install timed out at 8 minutes while still pulling; the deploy script allows 20.
- A ClusterQueue must cover every resource a job requests. Jobs here request CPU and memory as well as GPUs, so the queue lists all three.
- Kueue's usage numbers in ClusterQueue status lag admission by a moment. The scenario waits for them.
- A job pinned to one GPU type with a node selector is only matched to that flavor. The pending message says so ("flavor small doesn't match node affinity").
- Kueue and KAI run side by side without conflict: Kueue only manages Jobs that carry its queue label, KAI only pods that name it as scheduler.
- Under KAI a Job needs a `backoffLimit` above 0, because an evicted pod is replaced by the Job controller.
- After the cluster restarts, nodes show 0 GPUs for about a minute until the fake device plugin re-registers.
- A pod's GPU is idle only if it was watched for the whole window. Without that rule every new pod is flagged at once.
- Reclaiming a Kueue job by deleting its pod does nothing useful: the Job recreates it. Deactivate the Workload instead (`spec.active: false`).
- Checkpoints go to the shared store, never the node's disk; a job can only resume on another node if its checkpoint is reachable from there. The job fails rather than silently restarting from step 0 if the store is down.
- Kueue's metrics endpoint is HTTPS with authentication. Prometheus needs its service account bound to the `kueue-metrics-reader` ClusterRole that Kueue's manifest ships.
- Editing files that contain Windows paths through a shell heredoc can turn `\f` into a form feed. One broke the deploy script; use an editor or a script file.

## Credits

fake-gpu-operator (Run:ai / NVIDIA, MIT), Kueue (Kubernetes SIG Scheduling, Apache-2.0), KAI Scheduler (NVIDIA, Apache-2.0), KEDA (CNCF, Apache-2.0), Prometheus (Apache-2.0), Grafana (Grafana Labs, AGPL-3.0), vLLM (Apache-2.0). Models for the real-GPU session: Qwen2.5-7B-Instruct and its AWQ build (Alibaba Cloud, Apache-2.0).
