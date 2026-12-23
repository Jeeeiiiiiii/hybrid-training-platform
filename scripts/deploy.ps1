# Install the platform on the running kind cluster: simulated GPUs, Kueue, team queues,
# checkpoint store, Prometheus and Grafana. Safe to re-run.
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib.ps1")
$KueueVersion = "v0.20.6"
$JobImage = "python:3.12-slim"

function Apply-ConfigMapFromFiles([string]$Namespace, [string]$Name, [string[]]$Files) {
    $kubectlArgs = @("create", "configmap", $Name, "-n", $Namespace, "--dry-run=client", "-o", "yaml")
    foreach ($file in $Files) { $kubectlArgs += "--from-file=$file" }
    $yaml = (Invoke-Kubectl @kubectlArgs) -join "`n"
    $path = Join-Path $script:LocalDir "cm-$Name.yaml"
    [IO.File]::WriteAllText($path, $yaml)
    $null = Invoke-Kubectl apply -f $path
}

# 1. Simulated GPUs (fake-gpu-operator). Image pulls are slow on first install.
try { $null = Invoke-Kubectl create namespace gpu-operator } catch { }
$null = Invoke-Kubectl label ns gpu-operator pod-security.kubernetes.io/enforce=privileged --overwrite
Invoke-Helm upgrade -i gpu-operator oci://ghcr.io/run-ai/fake-gpu-operator/fake-gpu-operator `
    -n gpu-operator --version $script:FakeGpuOperatorVersion `
    -f (Join-Path $script:RepoRoot "deploy\fake-gpu\values.yaml") --wait --timeout 20m | Select-Object -Last 1

# 2. Kueue. Downloaded with PowerShell because other downloaders fail TLS on this machine.
$manifest = Join-Path $script:LocalDir "kueue-manifests-$KueueVersion.yaml"
if (-not (Test-Path $manifest)) {
    Invoke-WebRequest -UseBasicParsing "https://github.com/kubernetes-sigs/kueue/releases/download/$KueueVersion/manifests.yaml" -OutFile $manifest
}
$null = Invoke-Kubectl apply --server-side -f $manifest
# Our controller config (adds quota/usage metrics). Restart only when it changed.
$before = Invoke-Kubectl get configmap kueue-manager-config -n kueue-system -o "jsonpath={.metadata.resourceVersion}"
$null = Invoke-Kubectl apply --server-side --force-conflicts -f (Join-Path $script:RepoRoot "deploy\kueue\controller-config.yaml")
$after = Invoke-Kubectl get configmap kueue-manager-config -n kueue-system -o "jsonpath={.metadata.resourceVersion}"
if ("$before" -ne "$after") { $null = Invoke-Kubectl -n kueue-system rollout restart deploy/kueue-controller-manager }
$null = Invoke-Kubectl -n kueue-system rollout status deploy/kueue-controller-manager --timeout=420s

# 3. Team policy. The webhook can take a few seconds to accept requests after rollout.
foreach ($attempt in 1..12) {
    try {
        $null = Invoke-Kubectl apply -f (Join-Path $script:RepoRoot "deploy\kueue\flavors-sim.yaml")
        $null = Invoke-Kubectl apply -f (Join-Path $script:RepoRoot "deploy\kueue\policy.yaml")
        break
    }
    catch { if ($attempt -eq 12) { throw }; Start-Sleep -Seconds 5 }
}

# 4. Shared checkpoint store.
$null = Invoke-Kubectl apply -f (Join-Path $script:RepoRoot "deploy\platform\ckpt-store.yaml")
Apply-ConfigMapFromFiles "platform" "ckpt-store-script" @((Join-Path $script:RepoRoot "platform\ckpt_store.py"))
$null = Invoke-Kubectl -n platform rollout status deploy/ckpt-store --timeout=300s

# 5. Prometheus and Grafana.
$null = Invoke-Kubectl apply -f (Join-Path $script:RepoRoot "deploy\monitoring\prometheus.yaml")
try { $null = Invoke-Kubectl get secret grafana-admin -n monitoring }
catch {
    $password = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 20 | ForEach-Object { [char]$_ })
    $null = Invoke-Kubectl create secret generic grafana-admin -n monitoring "--from-literal=password=$password"
}
Apply-ConfigMapFromFiles "monitoring" "grafana-dashboards" @(Get-ChildItem (Join-Path $script:RepoRoot "deploy\monitoring\dashboards") -Filter *.json | ForEach-Object FullName)
$null = Invoke-Kubectl apply -f (Join-Path $script:RepoRoot "deploy\monitoring\grafana.yaml")
# Prometheus re-reads its config file when told to; restart is not needed.
$null = Invoke-Kubectl -n monitoring rollout status deploy/prometheus --timeout=600s
try { $null = Invoke-Kubectl exec -n monitoring deploy/prometheus -- wget -qO- --post-data= http://localhost:9090/-/reload } catch { }
$null = Invoke-Kubectl -n monitoring rollout status deploy/grafana --timeout=600s

# 6. Pre-pull the job image so scenario timings measure scheduling, not downloads.
foreach ($node in $script:Nodes | Select-Object -Skip 1) {
    $null = Invoke-Native "docker" @("exec", $node, "crictl", "pull", $JobImage)
}
Write-Output "platform deployed: fake GPUs, Kueue $KueueVersion, team queues, checkpoint store, Prometheus, Grafana"
Write-Output "Grafana: kubectl --kubeconfig .local\kubeconfig.yaml -n monitoring port-forward svc/grafana 3000:3000, then http://localhost:3000"
