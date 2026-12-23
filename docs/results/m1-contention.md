# M1 contention scenario: borrow, reclaim, preempt, resume

Run at 2026-11-17 05:38 UTC on a kind cluster. **GPUs are simulated** (fake-gpu-operator): the nodes only advertise `nvidia.com/gpu`. The scheduling decisions, their timings and the checkpoint/resume behaviour are real. Nothing here says anything about GPU performance.

**Result: 13/13 checks passed.**

## Numbers

| Measure | Value |
|---|---|
| Team B queue wait to get its own GPUs back (submit to admitted) | 1 s |
| Team B pod running after submit | 3 s |
| Borrower: preempted to running again | 38 s (includes about 30 s of team B's job) |
| Borrower: step reached before preemption | 160 |
| Borrower: step resumed from | 160 |
| Work lost | 0 steps (0.0 s of training), checkpoint every 40 steps |

## Checks

| # | Check | Result | Detail |
|---|---|---|---|
| 1 | the `large` pool advertises 4 GPUs | PASS | 4 on ['gpu-worker'] |
| 2 | a1 (2 GPUs) admitted inside team A's own quota | PASS | used=2 borrowed=0 |
| 3 | a2 (2 GPUs, opportunistic priority) admitted on GPUs borrowed from idle team B | PASS | used=4 borrowed=2 |
| 4 | a3 (opportunistic, pool is full) waits in the queue instead of failing | PASS | couldn't assign flavors to pod set main: flavor small doesn't match node affinity, insufficient unused quota for nvidia.com/gpu in flavor large, 1 more needed |
| 5 | b1 (team B's own 2 GPUs) admitted after reclaiming them | PASS | queue wait 1s, pod running 3s after submit |
| 6 | a2 (the borrower) was preempted | PASS | Preempted to accommodate a workload (UID: 5c572931-6b7a-4062-aaf2-942231d4d7f5, JobUID: c0cff5e7-3f04-49d1-b391-653aad5791e9) due to reclamation within the coho |
| 7 | a1 (inside quota) was left alone | PASS |  |
| 8 | no a2 pod is running while team B holds its GPUs | PASS |  |
| 9 | a2 admitted again after team B finished | PASS | 38s from preemption to running again (team B's job ran for about 30s of that) |
| 10 | a2 resumed from a checkpoint, not from step 0 | PASS | resumed from step 160, had reached step 160 |
| 11 | work lost to preemption is under one checkpoint interval (40 steps) | PASS | 0 steps lost |
| 12 | a2 finished all steps and the model converged | PASS | steps=480 weight error=0.00094 |
| 13 | a1 ran once, start to finish, with no restart | PASS |  |

## What the queue told the waiting job

```
couldn't assign flavors to pod set main: flavor small doesn't match node affinity, insufficient unused quota for nvidia.com/gpu in flavor large, 1 more needed
```
