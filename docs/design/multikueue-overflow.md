# Design: overflow from on-prem GPUs to a cloud cluster (MultiKueue)

Status: **design only, not built.** It needs a second cluster (twice the laptop memory) and cloud credentials. This page records how it would work, what it would cost, and how it would be tested. Details marked [verify] were not checked against the current Kueue docs.

## The problem

On-prem GPUs are bought for the average load. At quarter-end every team wants them at once, and jobs queue for days. Renting cloud GPUs for the peak is cheaper than buying for it, but only if:

- jobs go to the cloud **only when on-prem is full**,
- each team's cloud spend has a **limit**,
- a job doesn't need to be rewritten to run in either place.

## How it would work

Kueue's MultiKueue: one **manager** cluster holds the queues; one or more **worker** clusters run the jobs.

```
team submits Job ──> manager cluster
                       ClusterQueue team-a  (admission check: multikueue)
                         │ dispatches a copy of the Job to a worker that can admit it
            ┌────────────┴─────────────┐
     worker: on-prem              worker: cloud
     (this repo's policy)         (quota = the team's cloud budget in GPUs)
            └──── status copied back to the manager; the team watches one place
```

Pieces, all Kueue objects (the CRDs ship in the release manifest used here: `multikueueclusters`, `multikueueconfigs`, `admissionchecks`):

- On the manager: an `AdmissionCheck` using the MultiKueue controller, a `MultiKueueConfig` listing the worker clusters, one `MultiKueueCluster` per worker with a kubeconfig Secret.
- On each worker: the same `deploy/kueue/policy.yaml` team policy. The cloud worker's quotas are the **budget**: "team A may use 4 cloud GPUs at once" is a `nominalQuota` of 4.
- On-prem first: dispatch to the on-prem worker and fall back to the cloud only when it can't admit. Kueue's dispatcher settings decide whether a job is offered to all workers at once or one at a time [verify the dispatcher options in the current release].

## What has to be true for this to work

| Need | Why | How |
|---|---|---|
| Checkpoints and data reachable from both clusters | A job that starts on-prem and is requeued to the cloud must resume | Object storage both sides can read (the checkpoint store here stands in for it) |
| The same container images in both places | The job is copied as-is | A registry both clusters pull from |
| Data transfer cost known | Moving a 500 GB dataset to the cloud for a 2-hour job can cost more than the GPUs | Keep large datasets in the cloud region, or exclude data-heavy jobs from overflow with a separate queue |
| Spend limited per team | Overflow without a limit is an open cheque | Cloud worker quotas, plus a billing alert outside Kubernetes |

## How it would be tested (when two clusters are available)

1. Fill the on-prem worker with team A's jobs; submit one more. Expect it to run on the cloud worker; measure dispatch time.
2. Exhaust team A's cloud quota; submit another. Expect it to wait, with a message naming the budget.
3. Kill the cloud worker's connection. Expect the manager to report it and stop dispatching there.
4. Requeue a job from on-prem to the cloud mid-run. Expect it to resume from its checkpoint.

## Why it isn't built

- Two kind clusters need about twice the memory this laptop has free.
- A real cloud worker needs credentials and money; a second kind cluster pretending to be "cloud" would show the mechanism but none of the hard parts (data transfer, cost, latency).
- The parts most likely to go wrong in production (data locality and spend) are not things a lab can measure.
