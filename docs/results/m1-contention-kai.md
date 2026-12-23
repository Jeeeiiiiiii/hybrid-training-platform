# M1 contention scenario under KAI Scheduler

Run at 2026-11-17 04:58 UTC on a kind cluster, KAI Scheduler v0.18.8. Priorities: a1 non-preemptible (`build`), a2 preemptible (`train`). **GPUs are simulated** (fake-gpu-operator). Scheduling decisions and checkpoint/resume are real.

**Result: 10/10 checks passed.**

## Numbers

| Measure | Value |
|---|---|
| Team B pod running after submit | 2 s |
| Job evicted to give team B its GPUs | a2 |
| Evicted job: running again after | 36 s (includes about 30 s of team B's job) |
| Evicted job: step reached / step resumed from | 163 / 160 |
| Work lost | 3 steps, checkpoint every 40 steps |

## Checks

| # | Check | Result | Detail |
|---|---|---|---|
| 1 | a1 (2 GPUs, build) running inside team A's quota | PASS |  |
| 2 | a2 (2 GPUs, train) running over quota on GPUs team B is not using | PASS |  |
| 3 | a3 (pool is full) waits instead of failing | PASS | no nodes with enough resources were found: 1 node(s) didn't match Pod's node affinity/selector. 
2 node(s) didn't have enough resources: GPUs. |
| 4 | b1 (team B's own 2 GPUs) running after reclaiming them | PASS | pod running 2s after submit |
| 5 | the evicted job was a2 (the one over quota), and a1 was left alone | PASS | evicted: a2 |
| 6 | a2 running again after team B finished | PASS | 36s from team B running to a2 running again (team B's job ran about 30s) |
| 7 | a2 resumed from a checkpoint, not from step 0 | PASS | resumed from step 160, had reached step 163 |
| 8 | work lost is under one checkpoint interval (40 steps) | PASS | 3 steps lost |
| 9 | both team A jobs finished all steps | PASS |  |
| 10 | the other team A job ran once with no restart | PASS |  |

## What the scheduler said

Waiting job:

```
no nodes with enough resources were found: 1 node(s) didn't match Pod's node affinity/selector. 
2 node(s) didn't have enough resources: GPUs.
```

Evicted job:

```
(no message recorded)
```
