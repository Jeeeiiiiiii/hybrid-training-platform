#!/usr/bin/env bash
# Step 4 (budget 50 min): time-slice the GPU into 4 slots, run the SAME team policy file
# as the simulated lab, then measure what two model servers sharing one GPU cost each other.
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

log "04 start: enabling time-slicing (4 slots)"
kubectl apply -n gpu-operator -f real-gpu/time-slicing.yaml
kubectl patch clusterpolicies.nvidia.com/cluster-policy --type merge \
  -p '{"spec": {"devicePlugin": {"config": {"name": "time-slicing-config-all", "default": "any"}}}}'
for _ in $(seq 1 60); do
  gpus=$(kubectl get nodes -o jsonpath='{.items[0].status.allocatable.nvidia\.com/gpu}')
  [ "${gpus:-0}" = "4" ] && break
  sleep 10
done
[ "${gpus:-0}" = "4" ] || { echo "node shows $gpus GPU slots, expected 4" >&2; exit 1; }
kubectl get nodes -o json | grep -E '"nvidia.com/gpu(\.replicas|\.product|\.count)?"' | tee "$OUT/04-node-after-timeslicing.txt"

# ---- The team policy, unchanged ------------------------------------------------------
log "installing Kueue $KUEUE_VERSION and the team policy"
kubectl apply --server-side -f "https://github.com/kubernetes-sigs/kueue/releases/download/$KUEUE_VERSION/manifests.yaml"
kubectl -n kueue-system rollout status deploy/kueue-controller-manager --timeout=420s
kubectl apply --server-side --force-conflicts -f deploy/kueue/controller-config.yaml
kubectl -n kueue-system rollout restart deploy/kueue-controller-manager
kubectl -n kueue-system rollout status deploy/kueue-controller-manager --timeout=420s
for _ in $(seq 1 12); do
  kubectl apply -f real-gpu/flavors-real.yaml -f deploy/kueue/policy.yaml && break
  sleep 5
done
sha256sum deploy/kueue/policy.yaml | tee "$OUT/04-policy-sha256.txt"

log "checkpoint store (the scenario's jobs checkpoint to it)"
kubectl apply -f deploy/platform/ckpt-store.yaml
kubectl create configmap ckpt-store-script -n platform --from-file=platform/ckpt_store.py --dry-run=client -o yaml | kubectl apply -f -
kubectl -n platform rollout status deploy/ckpt-store --timeout=300s

log "running the M1 contention scenario on the real device plugin"
GPU_LAB_REAL=1 GPU_LAB_NODE_LABEL="nvidia.com/gpu.present=true" GPU_LAB_RESULT="m1-contention-real-gpu.md" \
  python3 -P scenarios/m1_contention.py | tee "$OUT/04-m1-on-real-gpu.txt" || log "M1 scenario reported failures: see the results file"
cp docs/results/m1-contention-real-gpu.md "$OUT/" 2>/dev/null || true

# ---- Two servers on one GPU ----------------------------------------------------------
log "sharing: one AWQ server alone, then two at once (each limited to 42% of GPU memory)"
deploy_vllm share1 "$MODEL_AWQ" --max-model-len "$CONTEXT" --gpu-memory-utilization 0.42
wait_vllm share1 900 || { save_startup_log share1; echo "share1 did not start" >&2; exit 1; }
bench share1 share-alone 8

deploy_vllm share2 "$MODEL_AWQ" --max-model-len "$CONTEXT" --gpu-memory-utilization 0.42
wait_vllm share2 900 || { save_startup_log share2; echo "share2 did not start" >&2; exit 1; }
nvidia-smi | tee "$OUT/04-nvidia-smi-two-servers.txt"
bench share2 share-together-b 8 &
bench share1 share-together-a 8
wait

# With time-slicing on, DCGM cannot say which pod used the GPU. Keep the evidence.
kubectl get --raw "/api/v1/namespaces/monitoring/services/prometheus:9090/proxy/api/v1/query?query=DCGM_FI_DEV_GPU_UTIL" \
  | tee "$OUT/04-dcgm-sample-with-timeslicing.json"; echo
python3 -m gpuplat.bench check --baseline "$OUT/bench/share-alone-c8.json" --current "$OUT/bench/share-together-a-c8.json" \
  --tolerance 10 | tee "$OUT/04-sharing-slowdown.txt" || true
remove_vllm share1; remove_vllm share2
python3 -m gpuplat.bench report "$OUT/bench" | tee "$OUT/04-bench-report.md"
log "04 done"
