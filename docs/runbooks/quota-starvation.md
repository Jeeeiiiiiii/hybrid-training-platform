# Runbook: a team's job waits and never starts

**Exercised in the lab:** the "waiting for quota" message (M1), a pool-type mismatch message (M1), the admitted-but-unschedulable case and its check (M3). **Not exercised:** fair sharing, a misconfigured LocalQueue, a stopped ClusterQueue. Those steps come from Kueue's documentation.

Quick answer, with the reason, the owner and whether waiting helps (unit-tested, not yet run on the cluster):

```bash
python -m gpuplat.why <job> -n <ns> --kubeconfig <kc>
```

By hand: a job that "doesn't start" is in one of two places. Find which first.

```bash
kubectl get job <job> -n <ns> -o jsonpath='{.spec.suspend}'
```

- `true`: **Kueue hasn't admitted it.** It's waiting for quota. Go to A.
- `false` or empty, and the pod is `Pending`: **admitted, but no node can run it.** Go to B.
- No Workload exists for it at all (`kubectl get workloads -n <ns>` shows nothing for the job): go to C.

## A. Waiting for quota

```bash
kubectl get workloads -n <ns>
kubectl describe workload <workload> -n <ns>     # read the QuotaReserved condition message
```

Kueue's message usually names the reason. The common ones:

| Message contains | Meaning | Action |
|---|---|---|
| `insufficient unused quota for nvidia.com/gpu in flavor <x>, N more needed` | The team's quota is used, and the cohort has nothing to lend | Wait; or the team stops one of its own jobs; or the platform team reviews the quota |
| `flavor <x> doesn't match node affinity` | The job asks for a GPU type (node selector) that this flavor isn't | Fix the job's node selector, or drop it to let Kueue choose |
| `resource <r> unavailable in ClusterQueue` | The job requests a resource the queue doesn't cover (for example ephemeral storage) | Remove the request, or add the resource to the ClusterQueue through review |
| Nothing obvious, and the job keeps being admitted then evicted | It's `opportunistic` and keeps being preempted when owners reclaim | Expected for borrowed work. If it never finishes, the team needs more quota of its own, or the job must checkpoint more often |

Where the job is in line:

```bash
kubectl get --raw "/apis/visibility.kueue.x-k8s.io/v1beta2/namespaces/<ns>/localqueues/<queue>/pendingworkloads"
```

Is the team always last? If one team regularly takes the whole cohort, enable Kueue's fair sharing for the cohort. That is a policy change: discuss it with the teams first.

## B. Admitted, but no node can run it

Kueue had quota for it, but the GPUs behind the quota aren't there: a node is down, cordoned, or full of pods Kueue doesn't manage.

```bash
python -m gpuplat.stuck --kubeconfig <kc> --threshold 60
kubectl describe pod <pod> -n <ns>               # the scheduler's reason in Events
kubectl get nodes -o custom-columns=NAME:.metadata.name,GPU:.status.allocatable.nvidia\\.com/gpu,UNSCHED:.spec.unschedulable
```

- A node is cordoned or tainted: follow [gpu-node-lost.md](gpu-node-lost.md).
- Pods outside Kueue are holding GPUs (no `kueue.x-k8s.io/queue-name` label): find them and move them under a queue. Kueue's quota only means something if every GPU workload goes through it.
- Fragmentation: the job wants 2 GPUs on one node, and free GPUs are spread across nodes. Short term, wait or move a small job. Long term, look at Topology Aware Scheduling, or KAI for bin-packing.

## C. No Workload was created

- The job has no `kueue.x-k8s.io/queue-name` label. In this setup Kueue ignores such jobs, so it isn't waiting for quota: it runs outside the team's quota, and if its pod is `Pending`, go to B. Add the label so the quota counts it.
- It names a queue that doesn't exist in its namespace: `kubectl get localqueues -n <ns>`.
- The ClusterQueue behind the LocalQueue is inactive or stopped: `kubectl get clusterqueue <cq> -o yaml` and check the `Active` condition and `stopPolicy`.

## Prevent

- Alert on admission wait: `histogram_quantile(0.9, sum by (le, cluster_queue) (rate(kueue_admission_wait_time_seconds_bucket[1h])))` above the team's agreed limit.
- Run the stuck check as an alert.
- Review quotas monthly against the dashboard's "used vs owned" panel.
