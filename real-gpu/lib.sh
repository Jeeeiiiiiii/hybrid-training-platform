#!/usr/bin/env bash
# Shared settings and helpers for the real-GPU session. Source it; do not run it.
# UNTESTED until the first real session: written from documentation, not from a run.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
OUT="$HERE/results"
mkdir -p "$OUT/bench"

export KUBECONFIG="${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}"
export GPU_LAB_KUBECONFIG="$KUBECONFIG"

# Pinned versions (checked 2026-11-17).
GPU_OPERATOR_VERSION="v26.7.2"
KUEUE_VERSION="v0.20.6"
TOOLKIT_VERSION="1.20.1-1"
VLLM_IMAGE="${VLLM_IMAGE:-vllm/vllm-openai:v0.34.0}"
# Apache-2.0 and not gated, so no Hugging Face token is needed.
MODEL_FP16="Qwen/Qwen2.5-7B-Instruct"
MODEL_AWQ="Qwen/Qwen2.5-7B-Instruct-AWQ"
CONTEXT=8192
HF_CACHE="/var/lib/hf-cache"

SESSION_START_FILE="$OUT/.session-start"
[ -f "$SESSION_START_FILE" ] || date +%s > "$SESSION_START_FILE"

log() {
  local elapsed=$(( ($(date +%s) - $(cat "$SESSION_START_FILE")) / 60 ))
  echo "[+${elapsed}m $(date -u +%H:%M:%S)] $*" | tee -a "$OUT/timeline.txt"
}

gpu_memory_used_mib() { nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -1; }

# deploy_vllm NAME MODEL [extra vLLM args...]
deploy_vllm() {
  local name="$1" model="$2"; shift 2
  local args="" arg
  for arg in --model "$model" --served-model-name "$name" --port 8000 "$@"; do
    args="$args            - \"$arg\"\n"
  done
  sudo mkdir -p "$HF_CACHE"
  printf '%b' "$(cat <<EOF
apiVersion: apps/v1
kind: Deployment
metadata:
  name: vllm-$name
  namespace: default
spec:
  replicas: 1
  strategy: {type: Recreate}
  selector:
    matchLabels: {app: vllm, server: $name}
  template:
    metadata:
      labels: {app: vllm, server: $name}
    spec:
      runtimeClassName: nvidia
      containers:
        - name: vllm
          image: $VLLM_IMAGE
          args:
$args
          ports:
            - containerPort: 8000
          resources:
            limits:
              nvidia.com/gpu: 1
          readinessProbe:
            httpGet: {path: /health, port: 8000}
            periodSeconds: 5
            failureThreshold: 3
          volumeMounts:
            - {name: hf, mountPath: /root/.cache/huggingface}
            - {name: shm, mountPath: /dev/shm}
      volumes:
        - name: hf
          hostPath: {path: $HF_CACHE, type: DirectoryOrCreate}
        - name: shm
          emptyDir: {medium: Memory}
EOF
)" | kubectl apply -f -
}

# wait_vllm NAME [timeout seconds]: returns 0 when ready, 1 if it crashed or timed out.
wait_vllm() {
  local name="$1" timeout="${2:-1800}" start; start=$(date +%s)
  while (( $(date +%s) - start < timeout )); do
    if [ "$(kubectl get deploy "vllm-$name" -o jsonpath='{.status.readyReplicas}' 2>/dev/null)" = "1" ]; then
      # Cold start: apply to ready. The first start of a model includes the download.
      echo "$name: ready $(( $(date +%s) - start ))s after deploy" | tee -a "$OUT/cold-start.txt"
      return 0
    fi
    local restarts
    restarts=$(kubectl get pods -l "server=$name" -o jsonpath='{.items[0].status.containerStatuses[0].restartCount}' 2>/dev/null || echo 0)
    if [ "${restarts:-0}" -ge 1 ]; then return 1; fi
    sleep 10
  done
  return 1
}

save_startup_log() {  # NAME: keep the lines the capacity calibration needs
  local name="$1"
  kubectl logs "deploy/vllm-$name" --tail=-1 > "$OUT/vllm-$name-full.log" 2>&1 || true
  kubectl logs "deploy/vllm-$name" --previous --tail=-1 >> "$OUT/vllm-$name-full.log" 2>/dev/null || true
  grep -iE "KV cache|Maximum concurrency|Model loading took|model weights|out of memory|No available memory|max seq len|ValueError" \
    "$OUT/vllm-$name-full.log" > "$OUT/vllm-$name-startup.txt" || true
  cat "$OUT/vllm-$name-startup.txt"
}

remove_vllm() {
  kubectl delete deploy "vllm-$1" --ignore-not-found --wait=true --timeout=120s
}

# bench NAME LABEL CONCURRENCY [NUM_PROMPTS]: runs vLLM's own benchmark inside the server pod.
bench() {
  local name="$1" label="$2" conc="$3" prompts="${4:-200}"
  local file="$label-c$conc.json"
  log "bench $label concurrency=$conc prompts=$prompts"
  kubectl exec "deploy/vllm-$name" -- vllm bench serve \
    --base-url http://localhost:8000 --model "$name" \
    --dataset-name random --random-input-len 512 --random-output-len 128 --ignore-eos \
    --num-prompts "$prompts" --max-concurrency "$conc" --request-rate inf \
    --percentile-metrics ttft,tpot,itl,e2el \
    --save-result --result-dir /tmp/bench --result-filename "$file" \
    > "$OUT/bench/$label-c$conc.stdout.txt" 2>&1
  kubectl exec "deploy/vllm-$name" -- cat "/tmp/bench/$file" > "$OUT/bench/$file"
  tail -25 "$OUT/bench/$label-c$conc.stdout.txt"
}
