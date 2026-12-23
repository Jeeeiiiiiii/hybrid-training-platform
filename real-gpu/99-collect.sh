#!/usr/bin/env bash
# Last step (budget 10 min): bundle everything to copy off the machine before it is destroyed.
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

log "99 collect"
python3 -m gpuplat.bench report "$OUT/bench" > "$OUT/bench-report.md" || true
kubectl get nodes -o wide > "$OUT/99-nodes.txt" 2>&1 || true
kubectl get pods -A > "$OUT/99-pods.txt" 2>&1 || true
helm list -A > "$OUT/99-helm.txt" 2>&1 || true
nvidia-smi > "$OUT/99-nvidia-smi.txt" 2>&1 || true
sudo dmesg 2>/dev/null | grep -iE "xid|nvrm" > "$OUT/99-dmesg-gpu.txt" || true

bundle="$HOME/real-gpu-results-$(date -u +%Y%m%d-%H%M).tar.gz"
tar -czf "$bundle" -C "$HERE" results
echo
echo "Bundle: $bundle"
echo "From your laptop:  scp <user>@<host>:$bundle ."
echo "Then DESTROY the machine in the provider's console and check billing has stopped."
cat "$OUT/timeline.txt"
