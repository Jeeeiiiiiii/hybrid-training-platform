#!/usr/bin/env bash
# Step 2 (budget 80 min): monitoring, serve the FP16 model, calibrate the calculator,
# benchmark FP16 and AWQ, regression check, idle rule on real DCGM metrics.
# Time-slicing must still be OFF here: with it on, DCGM cannot attribute metrics to pods.
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

log "02 start: Prometheus + real DCGM metrics"
kubectl apply -f deploy/monitoring/prometheus.yaml
kubectl -n monitoring rollout status deploy/prometheus --timeout=300s
kubectl get secret grafana-admin -n monitoring >/dev/null 2>&1 || \
  kubectl create secret generic grafana-admin -n monitoring --from-literal=password="$(head -c 18 /dev/urandom | base64 | tr -dc A-Za-z0-9)"
kubectl create configmap grafana-dashboards -n monitoring --from-file=deploy/monitoring/dashboards/ --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f deploy/monitoring/grafana.yaml
kubectl -n monitoring rollout status deploy/grafana --timeout=300s
log "Grafana up. From the laptop: ssh -L 3000:localhost:3000 <host>, then on the VM: kubectl -n monitoring port-forward svc/grafana 3000:3000"
prom() { kubectl get --raw "/api/v1/namespaces/monitoring/services/prometheus:9090/proxy/api/v1/query?query=$1"; }

# ---- FP16: load, record memory, calibrate -------------------------------------------
before=$(gpu_memory_used_mib)
log "serving $MODEL_FP16 (FP16). First start downloads about 15 GB."
deploy_vllm fp16 "$MODEL_FP16" --max-model-len "$CONTEXT" --gpu-memory-utilization 0.90
wait_vllm fp16 2400 || { save_startup_log fp16; echo "FP16 server did not become ready" >&2; exit 1; }
save_startup_log fp16
nvidia-smi | tee "$OUT/02-nvidia-smi-fp16-loaded.txt"
echo "gpu memory used before=${before}MiB after=$(gpu_memory_used_mib)MiB" | tee "$OUT/02-memory-fp16.txt"
prom 'DCGM_FI_DEV_GPU_UTIL' | tee "$OUT/02-dcgm-sample.json"; echo

kv_gib=$(grep -oiP 'Available KV cache memory:\s*\K[0-9.]+' "$OUT/vllm-fp16-startup.txt" | tail -1 || true)
kv_tokens=$(grep -oiP 'GPU KV cache size:\s*\K[0-9,]+' "$OUT/vllm-fp16-startup.txt" | tail -1 | tr -d , || true)
gpu_key=$(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)
log "vLLM reported KV memory=${kv_gib:-?} GiB, KV tokens=${kv_tokens:-?} on $gpu_key"
python3 -m gpuplat.capacity --model qwen2.5-7b --precision fp16 --context "$CONTEXT" --concurrency 8 \
  --gpu "${CALC_GPU:-l4}" | tee "$OUT/02-calculator-before-calibration.json"
if [ -n "$kv_gib" ] && [ -n "$kv_tokens" ]; then
  python3 -m gpuplat.capacity --model qwen2.5-7b --precision fp16 --gpu "${CALC_GPU:-l4}" \
    --calibrate "$kv_gib" "$kv_tokens" --calibration-out "$OUT/calibration.json"
  python3 -m gpuplat.capacity --model qwen2.5-7b --precision fp16 --context "$CONTEXT" --concurrency 8 \
    --gpu "${CALC_GPU:-l4}" --calibration "$OUT/calibration.json" | tee "$OUT/02-calculator-after-calibration.json"
else
  log "WARNING: could not parse the KV lines. Read $OUT/vllm-fp16-full.log and calibrate by hand."
fi

# ---- Idle rule on a real, loaded-but-unused GPU --------------------------------------
kubectl exec deploy/vllm-fp16 -- vllm bench serve --help > "$OUT/02-bench-help.txt" 2>&1 || true
log "idle check: the server holds the GPU and gets no requests for 5 minutes"
sleep 300
python3 -m gpuplat.idle --kubeconfig "$KUBECONFIG" --window 300 --step 15 --threshold 5 --action flag \
  --log "$OUT/idle-actions.jsonl" | tee "$OUT/02-idle-when-unused.jsonl"

# ---- FP16 benchmark matrix (the load also makes the GPU busy for the second idle check)
for c in 1 4 16 32; do bench fp16 fp16 "$c"; done
bench fp16 fp16-rerun 16
bench fp16 fp16-long 16 1500
python3 -m gpuplat.idle --kubeconfig "$KUBECONFIG" --window 120 --step 15 --threshold 5 --action report \
  | tee "$OUT/02-idle-when-busy.jsonl"
log "idle rule: expect one finding in 02-idle-when-unused.jsonl and none in 02-idle-when-busy.jsonl"
prom 'vllm:num_requests_waiting' > "$OUT/02-vllm-waiting-metric.json" || true
kubectl exec deploy/vllm-fp16 -- curl -s localhost:8000/metrics > "$OUT/02-vllm-metrics.txt" 2>/dev/null || true

log "regression check: same config twice should pass"
python3 -m gpuplat.bench check --baseline "$OUT/bench/fp16-c16.json" --current "$OUT/bench/fp16-rerun-c16.json" \
  --tolerance 10 | tee "$OUT/02-regression-same-config.txt" || true

# ---- Prefix caching off, for comparison (optional: skip if short on time) -------------
if [ "${SKIP_PREFIX:-0}" != "1" ]; then
  log "FP16 with prefix caching disabled"
  remove_vllm fp16
  deploy_vllm fp16 "$MODEL_FP16" --max-model-len "$CONTEXT" --gpu-memory-utilization 0.90 --no-enable-prefix-caching
  if wait_vllm fp16 900; then bench fp16 fp16-noprefix 16; else save_startup_log fp16; log "prefix-off server failed; skipped"; fi
fi
remove_vllm fp16

# ---- AWQ 4-bit ----------------------------------------------------------------------
log "serving $MODEL_AWQ (AWQ 4-bit). Downloads about 6 GB."
deploy_vllm awq "$MODEL_AWQ" --max-model-len "$CONTEXT" --gpu-memory-utilization 0.90
wait_vllm awq 1800 || { save_startup_log awq; echo "AWQ server did not become ready" >&2; exit 1; }
save_startup_log awq
echo "gpu memory used with AWQ loaded: $(gpu_memory_used_mib)MiB" | tee "$OUT/02-memory-awq.txt"
for c in 1 4 16 32; do bench awq awq "$c"; done
log "regression check: AWQ against the FP16 baseline (expected to differ; this shows the check catching it)"
python3 -m gpuplat.bench check --baseline "$OUT/bench/fp16-c16.json" --current "$OUT/bench/awq-c16.json" \
  --tolerance 10 | tee "$OUT/02-regression-awq-vs-fp16.txt" || true
remove_vllm awq

python3 -m gpuplat.bench report "$OUT/bench" | tee "$OUT/02-bench-report.md"
log "02 done"
