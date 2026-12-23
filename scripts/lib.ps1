# Shared paths and helpers. Dot-source it.
$script:RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$script:LocalDir = Join-Path $script:RepoRoot ".local"
$script:Kubeconfig = Join-Path $script:LocalDir "kubeconfig.yaml"
$script:KindExe = Join-Path $env:LOCALAPPDATA "Programs\kind\kind.exe"
$script:ClusterName = "gpu"
$script:Nodes = @("gpu-control-plane", "gpu-worker", "gpu-worker2", "gpu-worker3")

# Pinned versions (also recorded in the README).
$script:FakeGpuOperatorVersion = "0.2.1"

# The user's global Helm config has a broken repo entry, so keep Helm's state inside the repo.
$env:HELM_REPOSITORY_CONFIG = Join-Path $script:LocalDir "helm-repositories.yaml"
$env:HELM_REPOSITORY_CACHE = Join-Path $script:LocalDir "helm-cache"

# Native tools print progress on stderr, which Windows PowerShell treats as an error.
function Invoke-Native([string]$Exe, [string[]]$Arguments) {
    $ErrorActionPreference = "Continue"
    $output = & $Exe @Arguments 2>&1 | ForEach-Object { "$_" }
    if ($LASTEXITCODE -ne 0) { throw "$Exe $($Arguments -join ' ') failed: $($output -join "`n")" }
    $output
}
function Invoke-Kind { Invoke-Native $script:KindExe $args }
function Invoke-Kubectl { Invoke-Native "kubectl" (@("--kubeconfig", $script:Kubeconfig) + $args) }
function Invoke-Helm { Invoke-Native "helm" (@("--kubeconfig", $script:Kubeconfig) + $args) }
