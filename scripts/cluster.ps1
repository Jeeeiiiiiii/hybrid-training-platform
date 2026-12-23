# The kind cluster `gpu`: up | stop | down
#   up     create or start it; kubeconfig in .local/kubeconfig.yaml
#   stop   stop the nodes, keeping everything
#   down   delete the cluster
param([Parameter(Mandatory)][ValidateSet("up", "stop", "down")][string]$Action)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib.ps1")

switch ($Action) {
    "up" {
        $state = docker ps -a --filter "name=^$($script:Nodes[0])$" --format "{{.State}}"
        if (-not $state) {
            New-Item -ItemType Directory -Force $script:LocalDir | Out-Null
            Invoke-Kind create cluster --config (Join-Path $script:RepoRoot "deploy\kind\cluster.yaml") --kubeconfig $script:Kubeconfig --wait 240s
        } elseif ($state -ne "running") {
            docker start @script:Nodes | Out-Null
        }
        # Don't come back on their own every time Docker starts.
        docker update --restart=no @script:Nodes | Out-Null
        Invoke-Kind export kubeconfig --name $script:ClusterName --kubeconfig $script:Kubeconfig
        foreach ($attempt in 1..36) {
            try { $null = Invoke-Kubectl wait --for=condition=Ready node --all --timeout=10s; break }
            catch { if ($attempt -eq 36) { throw }; Start-Sleep -Seconds 5 }
        }
        Write-Output "cluster up, kubeconfig: .local/kubeconfig.yaml"
    }
    "stop" { docker stop @script:Nodes | Out-Null; Write-Output "cluster stopped" }
    "down" { Invoke-Kind delete cluster --name $script:ClusterName; Write-Output "cluster deleted" }
}
