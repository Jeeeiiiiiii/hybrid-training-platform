# ADR 0001: Kueue for team queues and quotas

Date: 2026-11-17. Status: accepted for this project.

## Decision

Use Kueue for team quotas, borrowing and preemption. Keep KAI Scheduler as the alternative that was tried and measured.

## What was compared

The same story on the same cluster (kind, simulated GPUs): team A runs one job inside its quota and one on borrowed GPUs; team B then asks for its GPUs back. Kueue 0.20.6 and KAI Scheduler 0.18.8 were both installed. Each result below is from **one run**, so treat the timings as rough.

| | Kueue | KAI Scheduler |
|---|---|---|
| Team B's pod running after submit | 3 s | 2 to 4 s |
| Right job evicted, with priorities set | yes | yes |
| Right job evicted, both jobs at the same priority | **no**: the in-quota job was evicted in the one run without priorities | **yes**: the over-quota job was evicted |
| Evicted job resumed from its checkpoint | yes, 0 to 26 steps lost | yes, 3 to 5 steps lost |
| Message to a waiting job | names the quota shortfall per GPU type | names nodes that lack GPUs |
| Quota per GPU type | yes (ResourceFlavors) | not in the queue spec used here: quota counts GPUs of any type |
| Replaces the Kubernetes scheduler | no, it suspends and resumes Jobs | yes, pods set `schedulerName: kai-scheduler` |
| Results | `docs/results/m1-contention.md` | `docs/results/m1-contention-kai*.md` |

The difference in lost steps is timing (how far the job was past its last checkpoint when evicted), not a scheduler property.

## Why Kueue

- **One queue across clusters.** The hybrid design needs jobs to overflow from on-prem to cloud. Kueue has MultiKueue for that. I found no documented KAI equivalent.
- **Quota per GPU type.** "Team A owns 2 A100s and 2 L4s" is one ClusterQueue. That matches how GPU budgets are actually argued.
- **It leaves the scheduler alone.** Kueue decides when a Job may start. Placement stays with kube-scheduler, so it sits beside what a cluster already runs.
- **Clearer waiting message** for quota problems.

## What Kueue costs

- **It needed a priority rule to evict the right job.** Kueue tracks borrowing per queue, not per job. KAI got this right without help in the run made.
- **No GPU sharing.** Kueue counts whole resources. Fractional GPUs come from the device layer (time-slicing, MIG, HAMi), or from KAI.
- **Placement features are thinner.** Kueue has Topology Aware Scheduling, but gang scheduling and bin-packing of GPUs on a node are stronger in KAI and Volcano because they are schedulers.

## Choose something else when

- **KAI:** GPU sharing and fair use inside one cluster matter most, and there is no multi-cluster need.
- **Volcano:** MPI or other tightly coupled batch jobs that need full gang scheduling.
- **Slurm:** the users are HPC people with existing Slurm scripts, or the hardware is a bare-metal training cluster.

## Not tested

KAI's fractional GPU sharing, multi-node gang jobs, behaviour with hundreds of queued jobs, and Kueue with KAI together (no shipped integration was found).
