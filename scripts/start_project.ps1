$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

# Override machine-wide settings that may point to another Prometheus or cluster.
$env:CHAOS_KUBE_CONTEXT = "kind-drs"
$env:CHAOS_NAMESPACE = "chaos-demo"
$env:PROMETHEUS_URL = "http://127.0.0.1:9091"
$env:CHAOS_METRIC_SCHEME = "istio"

$kubectl = (Get-Command kubectl -ErrorAction Stop).Source
$dockerCli = (Get-Command docker -ErrorAction Stop).Source
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "Project Python environment not found at $python. Create it and install requirements first."
}
$logDir = Join-Path $repoRoot "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$dockerVersion = & $dockerCli info --format '{{.ServerVersion}}' 2>$null
if ($LASTEXITCODE -ne 0 -or -not $dockerVersion) {
    $dockerRoot = Split-Path (Split-Path (Split-Path $dockerCli -Parent) -Parent) -Parent
    $dockerDesktop = Join-Path $dockerRoot "Docker Desktop.exe"
    if (-not (Test-Path -LiteralPath $dockerDesktop)) {
        throw "Docker Desktop is unavailable at $dockerDesktop. Start Docker Desktop and rerun this script."
    }
    Start-Process -FilePath $dockerDesktop -WindowStyle Hidden
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        Start-Sleep -Seconds 2
        $dockerVersion = & $dockerCli info --format '{{.ServerVersion}}' 2>$null
        if ($LASTEXITCODE -eq 0 -and $dockerVersion) { break }
    }
    if (-not $dockerVersion) { throw "Docker Desktop did not start its Linux engine. Check Docker Desktop and WSL status." }
}

$clusterRunning = & $dockerCli inspect drs-control-plane --format '{{.State.Running}}' 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "Kind cluster container 'drs-control-plane' was not found. Run the project's cluster setup before starting Recovery Studio."
}
if ($clusterRunning.Trim() -ne "true") {
    & $dockerCli start drs-control-plane | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not start Kind control-plane container." }
}

# Docker Desktop maps this Kind API to an excluded Windows port (52421). A
# small relay on a stable localhost port keeps the existing cluster intact.
$proxyRunning = & $dockerCli inspect drs-api-proxy --format '{{.State.Running}}' 2>$null
if ($LASTEXITCODE -ne 0) {
    $proxyCode = @'
import socket, threading, select
def relay(client):
    upstream = None
    try:
        upstream = socket.create_connection(("drs-control-plane", 6443), timeout=15)
        client.settimeout(None); upstream.settimeout(None); peers = (client, upstream)
        while True:
            readable, _, _ = select.select(peers, [], [], 300)
            if not readable: return
            for source in readable:
                data = source.recv(65536)
                if not data: return
                (upstream if source is client else client).sendall(data)
    except Exception: pass
    finally:
        client.close()
        if upstream: upstream.close()
listener = socket.socket(); listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("0.0.0.0", 54443)); listener.listen(128)
while True:
    client, _ = listener.accept(); threading.Thread(target=relay, args=(client,), daemon=True).start()
'@
    $encodedProxy = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($proxyCode))
    $proxyRunner = "import base64; exec(base64.b64decode('$encodedProxy'))"
    $nodeImage = (& $dockerCli inspect drs-control-plane --format '{{.Image}}').Trim()
    & $dockerCli run -d --name drs-api-proxy --restart unless-stopped --network kind `
        -p 127.0.0.1:54443:54443 --entrypoint python3 $nodeImage -u -c $proxyRunner | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not start the Kind API relay on localhost:54443." }
} elseif ($proxyRunning.Trim() -ne "true") {
    & $dockerCli start drs-api-proxy | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not restart the Kind API relay." }
}

# Keep the cluster credentials in the OS temp directory, not in the repo or
# the user's shared kubeconfig. The hostname remains 127.0.0.1 for TLS SANs.
$projectKubeconfig = Join-Path $env:TEMP "drs-kind-drs-kubeconfig.yaml"
$configLines = & $kubectl config view --raw --flatten --minify
if ($LASTEXITCODE -ne 0) { throw "Could not read the current Kind kubeconfig." }
$configYaml = ($configLines -join "`n") -replace 'server: https://127\.0\.0\.1:\d+', 'server: https://127.0.0.1:54443'
Set-Content -LiteralPath $projectKubeconfig -Value $configYaml -Encoding ascii
$env:KUBECONFIG = $projectKubeconfig

$clusterReady = $false
for ($attempt = 0; $attempt -lt 60; $attempt++) {
    try {
        $ready = & $kubectl --context $env:CHAOS_KUBE_CONTEXT get --raw=/readyz 2>$null
        if ($LASTEXITCODE -eq 0 -and $ready -match "ok") { $clusterReady = $true; break }
    } catch { }
    Start-Sleep -Seconds 2
}
if (-not $clusterReady) {
    throw "Kind cluster API is not ready through localhost:54443. Check Docker/Kind containerd and scripts/start_project.ps1 logs."
}

$promReady = $false
try {
    $probe = Invoke-RestMethod "http://127.0.0.1:9091/api/v1/query?query=up%7Bjob%3D%22chaos-demo-istio%22%7D" -TimeoutSec 3
    $promReady = $probe.data.result.Count -gt 0
} catch { }

if (-not $promReady) {
    # Keep kubectl's Go runtime bounded on Windows hosts with limited available
    # memory. Start-Process inherits these values; restore the parent shell
    # immediately afterward so the limits apply only to the port-forward.
    $previousGoMaxProcs = $env:GOMAXPROCS
    $previousGoMemLimit = $env:GOMEMLIMIT
    try {
        $env:GOMAXPROCS = "2"
        $env:GOMEMLIMIT = "256MiB"
        $portForward = Start-Process -FilePath $kubectl -ArgumentList @(
            "--context", $env:CHAOS_KUBE_CONTEXT,
            "-n", "drs-monitoring", "port-forward", "svc/drs-prometheus", "9091:9090"
        ) -WorkingDirectory $repoRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logDir "prometheus-port-forward.log") -RedirectStandardError (Join-Path $logDir "prometheus-port-forward-error.log") -PassThru
    }
    finally {
        if ($null -eq $previousGoMaxProcs) { Remove-Item Env:\GOMAXPROCS -ErrorAction SilentlyContinue }
        else { $env:GOMAXPROCS = $previousGoMaxProcs }
        if ($null -eq $previousGoMemLimit) { Remove-Item Env:\GOMEMLIMIT -ErrorAction SilentlyContinue }
        else { $env:GOMEMLIMIT = $previousGoMemLimit }
    }

    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        Start-Sleep -Seconds 1
        try {
            $probe = Invoke-RestMethod "http://127.0.0.1:9091/api/v1/query?query=up%7Bjob%3D%22chaos-demo-istio%22%7D" -TimeoutSec 2
            if ($probe.data.result.Count -gt 0) { $promReady = $true; break }
        } catch { }
        if ($portForward.HasExited) { break }
    }
}
if (-not $promReady) {
    throw "Project Prometheus is unavailable on 127.0.0.1:9091. Check logs/prometheus-port-forward-error.log."
}

try {
    $status = Invoke-RestMethod "http://127.0.0.1:8000/api/status" -TimeoutSec 2
    if ($status.prometheus_url -eq $env:PROMETHEUS_URL) {
        Write-Host "Recovery Studio is already using this project's Prometheus: http://127.0.0.1:8000"
        exit 0
    }
} catch { }

if (Test-NetConnection 127.0.0.1 -Port 8000 -InformationLevel Quiet) {
    throw "Port 8000 is already occupied by a process using different settings. Stop that dashboard and run this script again."
}

$dashboard = Start-Process -FilePath $python -ArgumentList @(
    "main.py", "dashboard", "--no-browser", "--host", "127.0.0.1", "--port", "8000"
) -WorkingDirectory $repoRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logDir "dashboard.log") -RedirectStandardError (Join-Path $logDir "dashboard-error.log") -PassThru

for ($attempt = 0; $attempt -lt 20; $attempt++) {
    Start-Sleep -Seconds 1
    try {
        $status = Invoke-RestMethod "http://127.0.0.1:8000/api/status" -TimeoutSec 2
        if ($status.prometheus_url -eq $env:PROMETHEUS_URL) {
            Write-Host "Recovery Studio started at http://127.0.0.1:8000"
            Write-Host "Project Prometheus: $env:PROMETHEUS_URL"
            exit 0
        }
    } catch { }
    if ($dashboard.HasExited) { break }
}
throw "Dashboard did not start with the project's monitoring settings. Check logs/dashboard-error.log."
