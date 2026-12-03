param(
    [string]$Context = "kind-drs",
    [string]$IstioVersion = "1.31.1"
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$kubectl = (Get-Command kubectl -ErrorAction Stop).Source
$helm = Join-Path $repoRoot "tools\helm.exe"
if (-not (Test-Path -LiteralPath $helm)) {
    $helm = (Get-Command helm -ErrorAction Stop).Source
}

Write-Host "Installing Istio $IstioVersion into Kubernetes context '$Context'..."
& $helm repo add istio https://blob.istio.io/istio-release/charts --force-update
if ($LASTEXITCODE -ne 0) { throw "Could not add the official Istio Helm repository." }
& $helm repo update istio
if ($LASTEXITCODE -ne 0) { throw "Could not update the Istio Helm repository." }
& $helm upgrade --install istio-base istio/base --version $IstioVersion --namespace istio-system --create-namespace --set defaultRevision=default --kube-context $Context --wait
if ($LASTEXITCODE -ne 0) { throw "Istio base installation failed." }
& $helm upgrade --install istiod istio/istiod --version $IstioVersion --namespace istio-system --kube-context $Context --wait
if ($LASTEXITCODE -ne 0) { throw "Istio control plane installation failed." }

Write-Host "Enabling Istio telemetry for chaos-demo..."
& $kubectl --context $Context label namespace chaos-demo istio-injection=enabled --overwrite
if ($LASTEXITCODE -ne 0) { throw "Could not enable Istio injection for chaos-demo." }

Write-Host "Deploying the pinned upstream Online Boutique applications into chaos-demo..."
& $kubectl --context $Context apply -n chaos-demo -k (Join-Path $repoRoot "deploy\online-boutique")
if ($LASTEXITCODE -ne 0) { throw "Online Boutique application manifest apply failed." }

Write-Host "Installing project-specific Prometheus and Kubernetes state metrics..."
& $kubectl --context $Context apply -f (Join-Path $repoRoot "deploy\monitoring\prometheus.yaml")
if ($LASTEXITCODE -ne 0) { throw "Project monitoring manifest apply failed." }
& $kubectl --context $Context rollout status deployment/drs-prometheus -n drs-monitoring --timeout=180s
if ($LASTEXITCODE -ne 0) { throw "Project Prometheus did not become ready." }
& $kubectl --context $Context rollout status deployment/kube-state-metrics -n drs-monitoring --timeout=180s
if ($LASTEXITCODE -ne 0) { throw "kube-state-metrics did not become ready." }

Write-Host "Waiting for the real applications and load generator..."
& $kubectl --context $Context rollout status deployment -n chaos-demo --timeout=300s
if ($LASTEXITCODE -ne 0) { throw "Not all chaos-demo deployments became ready after injection." }

Write-Host "Monitoring setup complete. Start its local endpoint with:"
Write-Host "kubectl --context $Context -n drs-monitoring port-forward svc/drs-prometheus 9091:9090"
