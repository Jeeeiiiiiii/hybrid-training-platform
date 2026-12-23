#!/usr/bin/env bash
# Step 3 (budget 15 min): a deliberate failure. Give the server too little GPU memory for
# the context length and check the calculator predicted it before the server refused.
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

UTIL=0.70
log "03 start: prediction for FP16, context $CONTEXT, gpu-memory-utilization $UTIL"
calibration=(); [ -f "$OUT/calibration.json" ] && calibration=(--calibration "$OUT/calibration.json")
python3 -m gpuplat.capacity --model qwen2.5-7b --precision fp16 --context "$CONTEXT" --concurrency 1 \
  --gpu "${CALC_GPU:-l4}" --gpu-memory-utilization "$UTIL" "${calibration[@]}" | tee "$OUT/03-prediction.json"
predicted=$(python3 -c "import json;print(json.load(open('$OUT/03-prediction.json'))['max_concurrency_one_gpu'])")

deploy_vllm oom "$MODEL_FP16" --max-model-len "$CONTEXT" --gpu-memory-utilization "$UTIL"
if wait_vllm oom 600; then
  actual="started"
else
  actual="refused"
fi
save_startup_log oom
kubectl get pods -l server=oom | tee "$OUT/03-pod-status.txt"
remove_vllm oom

expected=$([ "$predicted" -ge 1 ] && echo started || echo refused)
{
  echo "calculator: $predicted full-context sequence(s) fit -> expected the server to be $expected"
  echo "server: $actual"
  [ "$expected" = "$actual" ] && echo "MATCH" || echo "MISMATCH: write down why (this is a finding, not a failure of the session)"
} | tee "$OUT/03-result.txt"
log "03 done"
