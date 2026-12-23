# Add autoscaling to the running lab: KEDA and the mock model server.
# Kept out of deploy.ps1 so the base profile stays light. Run deploy.ps1 first (Prometheus).
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib.ps1")
$KedaVersion = "2.21.1"

$manifest = Join-Path $script:LocalDir "keda-$KedaVersion.yaml"
if (-not (Test-Path $manifest)) {
    Invoke-WebRequest -UseBasicParsing "https://github.com/kedacore/keda/releases/download/v$KedaVersion/keda-$KedaVersion.yaml" -OutFile $manifest
}
$null = Invoke-Kubectl apply --server-side -f $manifest
foreach ($deploy in Invoke-Kubectl get deploy -n keda -o name) {
    $null = Invoke-Kubectl -n keda rollout status $deploy --timeout=600s
}

$null = Invoke-Kubectl apply -f (Join-Path $script:RepoRoot "deploy\serving\mock-llm.yaml")
$yaml = (Invoke-Kubectl create configmap mock-llm-script -n serving `
    "--from-file=$(Join-Path $script:RepoRoot 'platform\mock_llm_server.py')" `
    "--from-file=$(Join-Path $script:RepoRoot 'platform\loadgen.py')" --dry-run=client -o yaml) -join "`n"
$path = Join-Path $script:LocalDir "cm-mock-llm-script.yaml"
[IO.File]::WriteAllText($path, $yaml)
$null = Invoke-Kubectl apply -f $path
$null = Invoke-Kubectl -n serving rollout status deploy/mock-llm --timeout=300s
Write-Output "autoscaling ready: KEDA $KedaVersion, mock model server in namespace serving"
