# ensure-work-ready.ps1 —— 大肥鱼「新工作任务」就绪检查 / 拉起（幂等）
# 作用：确保工作内核 (dfysdk) 能干活所需的最小链路就绪：
#   1) Basalt 8090  quality 档已装载（唯一带视觉、32K 的本地档）
#   2) 采样中转 11437 在听（独立起也行；大肥鱼主程序再起时 ensure() 看到端口已占会跳过）
#   3) 可选 -App：大肥鱼主程序没跑就调 G:\dafeiyu_v2\启动大肥鱼.ps1（会弹 GUI 窗口）
# 用法：
#   pwsh -NoProfile -File G:\dafeiyu_v2\tools\ensure-work-ready.ps1          # 只保证 8090+11437
#   pwsh -NoProfile -File G:\dafeiyu_v2\tools\ensure-work-ready.ps1 -App     # 连大肥鱼主程序一起
#   ... -StatusOnly   只体检不拉起
# 退出码：0 = 工作链路就绪（8090 loaded + 11437 在听）；1 = 超时/失败
param([switch]$App, [switch]$StatusOnly, [int]$TimeoutSec = 150)
$ErrorActionPreference = 'Stop'

$basaltRoot = 'G:\doubaoG'
$dfyRoot    = 'G:\dafeiyu'
$src        = 'E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local'
$venvPy     = Join-Path $dfyRoot 'venv\Scripts\python.exe'
$basaltExe  = Join-Path $basaltRoot 'basalt\bin\basalt.exe'
$basaltCfg  = Join-Path $basaltRoot 'configs\quality.json'

function Test-Port([int]$p) {
  return [bool](Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue)
}
function Get-BasaltHealth {
  try {
    $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8090/health' -NoProxy -TimeoutSec 3 -UseBasicParsing
    return ($r.Content | ConvertFrom-Json)
  } catch { return $null }
}

# ---------- 1) Basalt 8090 ----------
$h = if (Test-Port 8090) { Get-BasaltHealth } else { $null }
if (-not $h -and -not $StatusOnly) {
  Write-Host '[ready] 8090 down, starting Basalt quality ...'
  $env:PATH = (Join-Path $basaltRoot 'cuda13\bin') + ';' + $env:PATH
  # 注意：必须用文件重定向（-RedirectStandardOutput/Error）。用管道/不读的重定向会写满缓冲区把引擎卡死（2026-12-16 踩过）。
  Start-Process -FilePath $basaltExe -ArgumentList @('serve', '--config', $basaltCfg) `
    -WorkingDirectory (Join-Path $basaltRoot 'basalt') -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $basaltRoot 'logs\quality.log') `
    -RedirectStandardError  (Join-Path $basaltRoot 'logs\quality.err.log') | Out-Null
  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  do {
    Start-Sleep -Milliseconds 500
    $h = if (Test-Port 8090) { Get-BasaltHealth } else { $null }
  } while ((-not $h -or -not $h.loaded) -and (Get-Date) -lt $deadline)
}
$basaltOk = [bool]($h -and $h.loaded)

# ---------- 2) 采样中转 11437 ----------
$p11437 = Test-Port 11437
if (-not $p11437 -and -not $StatusOnly) {
  Write-Host '[ready] 11437 down, starting sampling proxy ...'
  $env:DFY_DATA_DIR  = Join-Path $dfyRoot 'data'
  $env:DFY_CACHE_DIR = Join-Path $dfyRoot 'cache'
  Start-Process -FilePath $venvPy -ArgumentList 'dfy_sampling_proxy.py' `
    -WorkingDirectory $src -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $dfyRoot 'logs\sampling_proxy.log') `
    -RedirectStandardError  (Join-Path $dfyRoot 'logs\sampling_proxy.err.log') | Out-Null
  for ($i = 0; $i -lt 20 -and -not $p11437; $i++) { Start-Sleep -Milliseconds 250; $p11437 = Test-Port 11437 }
}

# ---------- 3) 大肥鱼主程序（可选） ----------
$appRun = @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -like '*dafeiyu-ai-local*' -or $_.CommandLine -like '*AI.py*' } | Where-Object { $_.CommandLine -notlike '*cloud_proxy*' })
if (-not $appRun.Count -and $App -and -not $StatusOnly) {
  Write-Host '[ready] starting dafeiyu app ...'
  Start-Process -FilePath 'pwsh' -ArgumentList @('-NoProfile','-File',(Join-Path $dfyRoot '启动大肥鱼.ps1')) -WindowStyle Hidden | Out-Null
  for ($i = 0; $i -lt 40 -and -not $appRun.Count; $i++) {
    Start-Sleep -Milliseconds 500
    $appRun = @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" -ErrorAction SilentlyContinue |
      Where-Object { $_.CommandLine -like '*dafeiyu-ai-local*' -or $_.CommandLine -like '*AI.py*' } | Where-Object { $_.CommandLine -notlike '*cloud_proxy*' })
  }
}

# ---------- 4) 报表 ----------
$rows = @(
  [pscustomobject]@{ Item = 'Basalt 8090'; State = $(if ($basaltOk) { "UP model=$($h.model) ctx=$($h.max_context) images=$($h.images)" } elseif (Test-Port 8090) { 'LISTEN but not loaded' } else { 'DOWN' }) },
  [pscustomobject]@{ Item = 'Sampling 11437'; State = $(if ($p11437) { 'UP' } else { 'DOWN' }) },
  [pscustomobject]@{ Item = 'Proxy 11435'; State = $(if (Test-Port 11435) { 'UP' } else { 'down (optional)' }) },
  [pscustomobject]@{ Item = 'MemoryAPI 11439'; State = $(if (Test-Port 11439) { 'UP' } else { 'down' }) },
  [pscustomobject]@{ Item = 'Dafeiyu app'; State = $(if ($appRun.Count) { 'running pid=' + (($appRun | ForEach-Object ProcessId) -join ',') } else { 'not running' }) }
)
$rows | Format-Table -AutoSize | Out-String -Width 200 | Write-Host
if ($basaltOk -and $p11437) { exit 0 } else { exit 1 }