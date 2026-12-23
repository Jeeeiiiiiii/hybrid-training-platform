# Runbook: a GPU node is lost

**Exercised in the lab:** quarantine, drain, job moving and resuming, the stuck-job check, repair (`scenarios/m3_node_failure.py`, simulated GPUs). **Not exercised:** real hardware symptoms. The symptom list below comes from NVIDIA documentation and was not seen on real hardware in this project.

## Symptoms

Any of these, on one node:

- Training jobs on that node crash with CUDA errors, or hang.
- `nvidia-smi` on the node errors, hangs, or shows fewer GPUs than expected.
- The kernel log has NVIDIA Xid errors: `sudo dmesg | grep -i xid`. Xid 79 ("GPU has fallen off the bus") and Xid 48 (double-bit ECC error) mean the hardware needs attention. Some Xids (13, 31, 43) are usually caused by the application, not the GPU. Check NVIDIA's Xid catalog before acting.
- The node's allocatable `nvidia.com/gpu` drops (the device plugin marks GPUs unhealthy):
  `kubectl get node <node> -o jsonpath='{.status.allocatable.nvidia\.com/gpu}'`
- DCGM health checks fail: `dcgmi health -c` on the node, or the `DCGM_FI_DEV_XID_ERRORS` metric is non-zero.
- `python -m gpuplat.stuck --kubeconfig <kc> --threshold 300` reports admitted jobs whose pods can't be scheduled.

## 1. Stop new work landing on the node (2 minutes)

```bash
kubectl cordon <node>
kubectl taint node <node> gpu-lab/gpu-health=failed:NoSchedule --overwrite
```

A GPU health system (NVIDIA NVSentinel, or a node problem detector with a remediation controller) does this step automatically. If one is installed, check it already did before repeating it.

## 2. Move the training jobs off it (5 minutes)

Drain only the workload pods. The node's CPU may be fine, and system pods on it don't need to move:

```bash
kubectl drain <node> --pod-selector=batch.kubernetes.io/job-name \
  --ignore-daemonsets --delete-emptydir-data --grace-period=30 --timeout=10m
```

What should happen:

- Jobs with a pod failure policy that ignores `DisruptionTarget` get a new pod on another node and resume from their last checkpoint.
- Jobs **without** that policy and with `backoffLimit: 0` are marked **Failed** by the drain. Tell their owners to resubmit, and fix the template (see "Prevent").
- Kueue keeps the moved jobs admitted. There is no new wait for quota.

Check:

```bash
kubectl get pods -A -l batch.kubernetes.io/job-name -o wide | grep -v Completed
kubectl get jobs -A | grep -v Complete
```

## 3. Check the capacity gap (5 minutes)

Kueue admits work against **quota**, which doesn't shrink when a node dies. While the node is out, jobs can be admitted that no node can run: their quota is held, and their pods wait as `Unschedulable`.

```bash
python -m gpuplat.stuck --kubeconfig <kc> --threshold 120
```

If it reports jobs and the repair will take longer than a few hours, choose one:

- **Tell the affected teams** and leave the jobs queued (repair under a few hours).
- **Lower the quota** of the pool's ClusterQueues to match what is left (`nominalQuota` in `deploy/kueue/policy.yaml`, through review). Admitted jobs keep running; new ones wait for quota and show a clear message instead of hanging.
- **Mark the whole flavor unavailable** (only if every node in the pool is lost): add a taint to the ResourceFlavor (`spec.nodeTaints`) so Kueue stops assigning work to it, and jobs that can use another GPU type are admitted there.

## 4. Repair, then return the node (varies)

1. Collect evidence before rebooting: `dmesg` Xid lines, `nvidia-smi -q`, `dcgmi diag -r 2` if the node is still responsive.
2. Reset the GPU, reboot the node, or replace the hardware (vendor ticket).
3. Check: `nvidia-smi` shows all GPUs, `dcgmi diag -r 1` passes, allocatable `nvidia.com/gpu` is back to the full count.
4. Return it:

```bash
kubectl taint node <node> gpu-lab/gpu-health=failed:NoSchedule-
kubectl uncordon <node>
```

5. Run the stuck check again. It should report nothing within a minute.
6. Undo any quota change from step 3.

## Prevent

- **Every training Job template gets a pod failure policy** that ignores evictions:

  ```yaml
  podFailurePolicy:
    rules:
      - action: Ignore
        onPodConditions:
          - type: DisruptionTarget
  ```

- **Checkpoints go to shared storage**, never to the node's disk. A job can only resume on another node if its checkpoint is reachable from there.
- **Run the stuck check as an alert**, not only during incidents.
- Keep at least one node of headroom per GPU pool if losing a node must not block teams.

## Lab evidence

[docs/results/m3-node-failure.md](../results/m3-node-failure.md): time from failure to the job running elsewhere, steps lost, the job that failed without the policy, and the stuck job found during the outage.
