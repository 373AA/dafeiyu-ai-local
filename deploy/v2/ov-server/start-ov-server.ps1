# OpenViking memory server launcher for DaFeiYu v2 (G:\dafeiyu_v2\ov-server)
# ASCII-only. Uses v2 venv python + v2 ov.conf (workspace = G:\dafeiyu_v2\data\openviking).
# Model traffic still goes to v1 local endpoints (8082 embedding / 8090 vlm) from ov.conf.
$ErrorActionPreference = 'Continue'

$OvDir  = $PSScriptRoot
$Conf   = Join-Path $OvDir 'ov.conf'
$Py     = Join-Path $OvDir 'venv\Scripts\python.exe'
$Runner = Join-Path $OvDir 'run_server.py'

function Test-OvReady {
    try {
        $r = Invoke-RestMethod 'http://127.0.0.1:1933/ready' -TimeoutSec 2
        return ($r.status -eq 'ready')
    } catch { return $false }
}

if (Test-OvReady) {
    Write-Host '[v2-ov] 1933 already ready (could be v1 OV, check owner before use)'
    exit 0
}
if (-not (Test-Path $Py))     { Write-Host '[v2-ov] python not found, skip'; exit 0 }
if (-not (Test-Path $Conf))   { Write-Host '[v2-ov] ov.conf missing, skip'; exit 0 }
if (-not (Test-Path $Runner)) { Write-Host '[v2-ov] run_server.py missing, skip'; exit 0 }

$env:OPENVIKING_CONFIG_FILE = $Conf
Write-Host '[v2-ov] starting OpenViking server (v2)...'
Start-Process -FilePath $Py `
    -ArgumentList @("`"$Runner`"", '--config', "`"$Conf`"") `
    -WorkingDirectory $OvDir `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $OvDir 'server.out.log') `
    -RedirectStandardError  (Join-Path $OvDir 'server.err.log')

for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 500
    if (Test-OvReady) { Write-Host '[v2-ov] ready on 127.0.0.1:1933'; exit 0 }
}
Write-Host '[v2-ov] not ready within 30s, see server.err.log'
exit 1