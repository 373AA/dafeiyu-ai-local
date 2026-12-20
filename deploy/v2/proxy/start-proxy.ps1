# 11435 protocol proxy launcher (Ollama-style -> OpenAI).
# Independent deploy dir G:\dafeiyu_v2\proxy. Configuration is NOT read next to
# this script: api_base resolves it via DFY_DATA_DIR\cloud_config.json
# (fallback: DFY_CLOUD_CONFIG, then this dir for old layouts).
# Local-only 127.0.0.1:11435. ASCII-only so Windows PowerShell 5.1 and pwsh 7 parse it.
$ErrorActionPreference = 'Continue'

$ProxyDir = 'G:\dafeiyu_v2\proxy'
$Script   = Join-Path $ProxyDir 'cloud_proxy.py'
$Py       = 'G:\dafeiyu_v2\venv\Scripts\pythonw.exe'
$DataDir  = 'G:\dafeiyu_v2\data'
$Port     = 11435

function Test-ProxyReady {
    $client = $null
    try {
        $client = New-Object Net.Sockets.TcpClient
        $iar = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne(800)
        if ($ok -and $client.Connected) { return $true }
    } catch {
    } finally {
        if ($client) { $client.Close() }
    }
    return $false
}

if (Test-ProxyReady) {
    Write-Host '[proxy] 11435 already ready'
    exit 0
}
if (-not (Test-Path -LiteralPath $Script)) {
    Write-Host "[proxy] $Script not found, skip"
    exit 0
}
if (-not (Test-Path -LiteralPath $Py)) { $Py = 'pythonw.exe' }
if (-not $env:DFY_DATA_DIR) { $env:DFY_DATA_DIR = $DataDir }
$env:PYTHONIOENCODING = 'utf-8'

Write-Host '[proxy] starting cloud_proxy from G:\dafeiyu_v2\proxy ...'
try {
    Start-Process -FilePath $Py -WorkingDirectory $ProxyDir -ArgumentList 'cloud_proxy.py' `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $ProxyDir 'proxy.out.log') `
        -RedirectStandardError  (Join-Path $ProxyDir 'proxy.err.log')
} catch {
    # 日志文件被占用等情况下，退回不重定向启动
    Start-Process -FilePath $Py -WorkingDirectory $ProxyDir -ArgumentList 'cloud_proxy.py' -WindowStyle Hidden
}

for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 250
    if (Test-ProxyReady) {
        Write-Host '[proxy] ready on 127.0.0.1:11435'
        exit 0
    }
}
Write-Host '[proxy] not ready within 10s, see proxy.err.log'
exit 1
