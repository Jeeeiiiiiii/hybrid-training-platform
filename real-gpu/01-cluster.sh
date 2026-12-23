#!/usr/bin/env bash
# Step 1 (budget 40 min): host check, Kubernetes (k3s), NVIDIA GPU Operator, first GPU pod.
# Needs: Ubuntu 22.04/24.04, sudo, NVIDIA driver already installed (nvidia-smi works).
source "$(dirname "$0")/lib.sh"

log "01 start: host check"
{
  uname -a; lsb_release -ds 2>/dev/null || true
  nproc; free -g | head -2; df -h / | tail -1
  nvidia-smi
} | tee "$OUT/00-host.txt"
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv | tee "$OUT/00-gpu.csv"

if ! command -v nvidia-container-runtime >/dev/null; then
  log "installing NVIDIA Container Toolkit $TOOLKIT_VERSION"
  sudo apt-get update && sudo apt-get install -y --no-install-recommends ca-certificates curl gnupg2
  curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
  curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
    | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
    | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list
  sudo apt-get update
  sudo apt-get install -y "nvidia-container-toolkit=$TOOLKIT_VERSION" "nvidia-container-toolkit-base=$TOOLKIT_VERSION" \
    "libnvidia-container-tools=$TOOLKIT_VERSION" "libnvidia-container1=$TOOLKIT_VERSION"
fi

# k3s finds the NVIDIA runtime at startup, so the toolkit must be installed before this.
if ! command -v k3s >/dev/null; then
  log "installing k3s"
  curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC="--write-kubeconfig-mode 644 --disable traefik" sh -
fi
kubectl wait --for=condition=Ready node --all --timeout=180s
if ! sudo grep -q nvidia /var/lib/rancher/k3s/agent/etc/containerd/config.toml; then
  echo "k3s did not detect the NVIDIA runtime. Check 'which nvidia-container-runtime', then: sudo systemctl restart k3s" >&2
  exit 1
fi
kubectl version | tee "$OUT/01-versions.txt"

if ! command -v helm >/dev/null; then
  curl -fsSL https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash
fi

log "installing GPU Operator $GPU_OPERATOR_VERSION (host driver and toolkit are reused)"
helm upgrade -i gpu-operator oci://nvcr.io/nvidia/cloud-native-charts/gpu-operator \
  -n gpu-operator --create-namespace --version "$GPU_OPERATOR_VERSION" \
  --set driver.enabled=false --set toolkit.enabled=false --wait --timeout 20m

log "waiting for the node to advertise a GPU"
for _ in $(seq 1 60); do
  gpus=$(kubectl get nodes -o jsonpath='{.items[0].status.allocatable.nvidia\.com/gpu}')
  [ "${gpus:-0}" -ge 1 ] && break
  sleep 10
done
[ "${gpus:-0}" -ge 1 ] || { kubectl get pods -n gpu-operator; echo "no GPU advertised" >&2; exit 1; }
kubectl get pods -n gpu-operator | tee "$OUT/01-gpu-operator-pods.txt"
kubectl get nodes -o json | grep -E '"nvidia.com/(gpu|gpu\.product|gpu\.memory|gpu\.count)"' | tee "$OUT/01-node-gpu-labels.txt"

log "first GPU pod: nvidia-smi inside a container"
kubectl delete pod gpu-check --ignore-not-found
cat <<EOF | kubectl apply -f -
apiVersion: v1
kind: Pod
metadata: {name: gpu-check}
spec:
  restartPolicy: Never
  runtimeClassName: nvidia
  containers:
    - name: main
      image: ubuntu:24.04
      command: ["nvidia-smi"]
      resources: {limits: {nvidia.com/gpu: 1}}
EOF
kubectl wait --for=jsonpath='{.status.phase}'=Succeeded pod/gpu-check --timeout=300s
kubectl logs gpu-check | tee "$OUT/01-gpu-check.txt"
kubectl delete pod gpu-check
log "01 done: $gpus GPU(s) advertised"
