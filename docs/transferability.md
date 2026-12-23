# Lab and production: what carries over

The GPUs here are simulated. A scheduler never touches a GPU: it counts a resource called `nvidia.com/gpu` and decides who gets it. So quota, borrowing and preemption can be tested without one. **Nothing here has run on a real GPU yet.**

## What is the same in production, and what is different

| What I did | Same in production | Different in production | Evidence |
|---|---|---|---|
| Team quotas, borrowing and reclaim with Kueue | The same `ClusterQueue`, cohort and preemption settings. `deploy/kueue/policy.yaml` is one file applied to every cluster; only a small per-cluster file says which nodes back each GPU pool. | Node pool labels name real pools. Quota numbers come from a capacity plan and are argued over by real teams. More teams, usually a hierarchy of cohorts. | `docs/results/m1-contention.md`, 13/13 |
| Priority classes for borrowed work | The same problem appears: Kueue tracks borrowing per queue, not per job, so without priorities it can preempt the wrong job. | Priority needs a rule about who may use which class, or everyone picks the highest. | First M1 run failed 7/13 for this reason; fixed with `standard` and `opportunistic` classes |
| Checkpoint and resume after preemption | The contract is the same for any training job: save every N steps to storage every node can reach, resume on start, expect to be killed. Lost work is at most one checkpoint interval. If the store is unreachable the job fails instead of silently starting over. | Checkpoints are gigabytes and go to S3, GCS or a parallel file system, so saving costs time and the interval is a trade-off. Real frameworks have their own checkpoint APIs. The lab's store is a 100-line HTTP server and the model is tiny. | `jobs/train.py`, `platform/ckpt_store.py`, 5 tests; 0, 25 and 26 steps lost in three M1 runs (those ran on a node-local volume, before the store existed) |
| GPU node failure: quarantine, drain, move, resume | **Built, not run yet.** The steps are what a GPU health system (NVIDIA NVSentinel, or a node problem detector) does: cordon and taint, drain workload pods only. The Job setting that makes it survivable (a pod failure policy ignoring evictions) is the same in production. | Real failures start with Xid errors and DCGM health checks; the lab skips detection and starts at the quarantine. | `scenarios/m3_node_failure.py`, `docs/runbooks/gpu-node-lost.md` |
| "Admitted but can't run" check | **Built, unit-tested, scenario not run yet.** Kueue's quota doesn't shrink when a node dies, so admitted jobs can hang; this is true on any Kueue cluster. | At scale this runs as an alert, not a script. | `gpuplat/stuck.py`, 6 tests |
| Autoscaling a model server on vLLM metrics | **Built, not run yet.** The KEDA ScaledObject and Prometheus query are the ones a real vLLM deployment would use (same metric names). | The server is a mock: its speed and start-up time are settings. Real cold start is model loading, to be measured in the real-GPU session. | `scenarios/m4_autoscale.py`, `deploy/serving/` |
| Dashboard | **Built, not deployed yet.** Standard DCGM and Kueue metrics only, so it imports unchanged into a real Grafana. | Hours assume the lab's 5 s scrape interval. | `deploy/monitoring/dashboards/gpu-platform.json` |
| Runbooks | Written the way an on-call engineer uses them: symptom, check, act, verify, prevent. Each says which steps were exercised in the lab. | Not tried by anyone else under pressure. | `docs/runbooks/` |
| Reading why a job is waiting | The same Workload conditions and messages are what an on-call engineer reads. | Users need this surfaced in a dashboard or CLI, not `kubectl`. | Message recorded in the results file |
| Simulated GPU nodes | The device plugin interface, node labels and DCGM metric names are the real ones, so jobs and dashboards written here point at real names. | No driver, no CUDA, no real memory limit, no hardware faults. Utilisation is a number I set. | `deploy/fake-gpu/` |
| The same scenario under a second scheduler (KAI) | Comparing tools by running the same test on both, then writing down the decision, is how tool choices are made on a platform team. | A real evaluation runs for weeks with real workloads; this was one run each. | `docs/adr/0001-kueue-for-queues-and-quotas.md` |
| Idle-GPU rule: flag, then reclaim | The query uses the standard DCGM metric, so it runs unchanged on real GPUs. The design points carry over: watch a full window before judging, flag before reclaiming, make reclaim reversible, log every action. | The utilisation was a number I set. Real idleness is harder: a GPU can hold memory at 0% use while a user thinks, and a job can be waiting on data. Thresholds and windows need tuning with real users, and exemptions. | `gpuplat/idle.py`, 7 tests, scenario 9/9 |
| Cost view: GPU-hours allocated vs. used per team | The arithmetic and the metric are the same. | Prices here are examples. Real cost needs the purchase or rental rate, and somebody has to act on the report. | `gpuplat/cost.py`, 5 tests |
| Capacity calculator | The formula (weights + KV cache + overhead) is the standard way to size LLM serving. | **Uncalibrated.** The overhead is an assumption until measured, and throughput cannot be calculated at all, only measured. | `gpuplat/capacity.py`, 8 tests, `docs/capacity.md` |
| Scripts that build the platform from nothing | The habit transfers: one command to deploy, one to prove it works, pinned versions. | Production uses GitOps and change review instead of a laptop script. | `scripts/deploy.ps1`, `scenarios/` |

## What this project does not show

- **Hardware operations on the laptop phase.** Drivers, the GPU Operator, DCGM on a real card, time-slicing and out-of-memory behaviour come only from the real-GPU session. It has not run yet.
- **Scale.** Three simulated GPU nodes. No multi-node training, no InfiniBand, no hundreds of jobs in the queue.
- **Multi-cluster.** Overflow to the cloud is a design document, not a build.
- **Real users.** Nobody is competing for these GPUs. Quota numbers here are examples.
- **Time.** No months of operation, upgrades or incidents.
