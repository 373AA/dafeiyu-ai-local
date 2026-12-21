param(
  [switch]$SkipConflictCheck
)
# 大肥鱼 v2（G:\dafeiyu_v2）整体启动脚本：只起 v2 副本，不碰 v1。
# 约定：v1 与 v2 共用端口（11435/11437/11439/1933/6811/6812），不能同时运行（6800 兼容宿主默认停用）；
#       模型服务（Basalt 8090、小车 8081-8083）继续用 v1 的，本脚本只检测不启停。
$ErrorActionPreference = 'Stop'
$V2   = Split-Path -Parent $MyInvocation.MyCommand.Path
$Src  = Join-Path $V2 'src\dafeiyu-ai-local'
$Dsh  = Join-Path $Src 'dsh_web'
$Node = Join-Path $V2 'node\node.exe'
$PyW  = Join-Path $V2 'venv\Scripts\pythonw.exe'
$Py   = Join-Path $V2 'venv\Scripts\python.exe'
$LogDir = Join-Path $V2 'logs'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Test-Port([int]$p) {
  return [bool](Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1)
}

# 1) 冲突检查
if (-not $SkipConflictCheck) {
  $busy = @()
  foreach ($p in @(11435, 11437, 11439, 1933, 6811, 6812)) { if (Test-Port $p) { $busy += $p } }
  if ($busy.Count -gt 0) {
    Write-Host ("[v2] 端口被占用: {0}" -f ($busy -join ', '))
    Write-Host '[v2] v1 与 v2 共用这些端口，不能同时运行。请先用 AI启动器停掉 v1（大肥鱼/代理/OV），或直接运行 stop-v2.ps1 清理残留的 v2 进程。'
    exit 1
  }
}

# 2) 环境变量：全部指到 v2（模型路径除外：脚本里保留的 G:\dafeiyu\models 仍指 v1）
$env:DFY_DATA_DIR     = Join-Path $V2 'data'
$env:DFY_CACHE_DIR    = Join-Path $V2 'cache'
$env:DFY_ENGINE_DIR   = Join-Path $V2 'engine'
$env:DFY_UI           = 'next'
$env:DFY_UI_DIST      = Join-Path $V2 'web\dist\index.html'
$env:DFY_NODE         = $Node
$env:DFY_BUN          = Join-Path $V2 'bun\bun-windows-x64\bun.exe'
$env:DFY_BIN_DIR      = Join-Path $V2 'bin'
$env:DFY_SKILLS_DIR   = Join-Path $V2 'skills'
$env:DFY_PROXY_SCRIPT = Join-Path $V2 'proxy\cloud_proxy.py'
$env:DFY_PNPM_STORE   = Join-Path $V2 'pnpm-store'
$env:DFY_TRASH        = Join-Path $V2 'bin\dfy-trash.cmd'
$env:DFY_DSH_PORT     = '6812'
$env:DFY_AUDIT_KEEP_DAYS = '180'
$env:DFY_ALLOW_MULTI  = '1'
$env:PYTHONIOENCODING = 'utf-8'
Remove-Item Env:DSH_HOME -ErrorAction SilentlyContinue

# 3) 模型服务（v1）：只报告，不启停
foreach ($mp in @(@(8090,'Basalt 主模型'), @(8081,'小车 轻量'), @(8082,'小车 向量'), @(8083,'小车 改写'))) {
  $ok = Test-Port $mp[0]
  $hint = if ($mp[0] -eq 8090) { '未监听（仅本地档需要，云端模式不用起）' } else { '未监听（主程序启动后会自动拉起）' }
  Write-Host ("[v2] 模型 {0} ({1}): {2}" -f $mp[0], $mp[1], $(if ($ok) { '在线' } else { $hint }))
}

# 4) OV 记忆服务（v2 副本，1933）
Write-Host '[v2] 启动 OV (v2)...'
& (Join-Path $V2 'ov-server\start-ov-server.ps1')
if (-not (Test-Port 1933)) { Write-Host '[v2] 警告：OV 未就绪，主程序照常启动（记忆功能可能退化）' }

# 5) 11435 代理（v2 副本，走 v2\proxy\cloud_proxy.py）
if (-not (Test-Port 11435)) {
  Write-Host '[v2] 启动 11435 代理 (v2)...'
  Start-Process -FilePath $PyW -ArgumentList @("`"$V2\proxy\cloud_proxy.py`"") `
    -WorkingDirectory (Join-Path $V2 'proxy') -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogDir 'proxy.out.log') `
    -RedirectStandardError (Join-Path $LogDir 'proxy.err.log') | Out-Null
  for ($i = 0; $i -lt 25; $i++) { Start-Sleep -Milliseconds 400; if (Test-Port 11435) { break } }
  if (Test-Port 11435) { Write-Host '[v2] 11435 代理就绪' } else { Write-Host '[v2] 警告：11435 代理没起来，看 logs\proxy.err.log' }
} else { Write-Host '[v2] 11435 已在监听，跳过代理启动' }

# 6) 主程序（v2 venv + v2 源码）
Write-Host '[v2] 启动大肥鱼主程序 (v2)...'
$mainLog = Join-Path $LogDir 'main.out.log'; $mainErr = Join-Path $LogDir 'main.err.log'
$p = Start-Process -FilePath $PyW -ArgumentList '大肥鱼AI.py' -WorkingDirectory $Src -PassThru `
  -RedirectStandardOutput $mainLog -RedirectStandardError $mainErr
Start-Sleep -Seconds 3
Write-Host ("[v2] 主程序已拉起 pid={0}  DFY_DATA_DIR={1}" -f $p.Id, $env:DFY_DATA_DIR)
Write-Host '[v2] DSH 网页（6812）由主程序内点开 DSH 界面时按需拉起（0.3.0-rc.3，profile=dfyweb）。'
Write-Host '[v2] 停止：& G:\dafeiyu_v2\stop-v2.ps1'