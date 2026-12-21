# 停止大肥鱼 v2（G:\dafeiyu_v2）的全部进程：按路径/命令行含 dafeiyu_v2 找根进程，连带其子进程树。
# 不碰 v1 的进程，也不碰模型服务（Basalt 8090 / llama-server 8081-8083）。
$V2 = Split-Path -Parent $MyInvocation.MyCommand.Path
$procs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
$byParent = @{}
foreach ($p in $procs) { $pp = [int]$p.ParentProcessId; if (-not $byParent.ContainsKey($pp)) { $byParent[$pp] = @() }; $byParent[$pp] += $p }

$roots = @()
foreach ($p in $procs) {
  if ($p.ProcessId -eq $PID) { continue }
  if ($p.Name -match '^(powershell|pwsh|conhost|cmd)\.exe$' -or $p.Name -eq 'AI启动器v2.exe') { continue }
  $exe = [string]$p.ExecutablePath; $cmd = [string]$p.CommandLine
  if ($exe -like "$V2\*" -or $cmd -like "*dafeiyu_v2*") { $roots += $p }
}
$all = @{}
function Add-Sub([int]$id) {
  if ($all.Contains($id)) { return }
  $all[$id] = $true
  if ($byParent.ContainsKey($id)) { foreach ($c in $byParent[$id]) { Add-Sub $c.ProcessId } }
}
foreach ($r in $roots) { Add-Sub $r.ProcessId }

$stopped = 0
# 先子后父
$ids = @($all.Keys); [array]::Reverse($ids)
foreach ($id in $ids) {
  $pr = Get-Process -Id $id -ErrorAction SilentlyContinue
  if ($pr) { try { Stop-Process -Id $id -Force -ErrorAction Stop; $stopped++ } catch {} }
}
"stopped $stopped process(es)"
Start-Sleep -Seconds 1
$left = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in @(11435, 11437, 11439, 11440, 6800, 6811, 6812, 1933) } | ForEach-Object { $o = Get-CimInstance Win32_Process -Filter "ProcessId=$($_.OwningProcess)" -ErrorAction SilentlyContinue; if ($o -and (([string]$o.CommandLine) -like '*dafeiyu_v2*' -or ([string]$o.ExecutablePath) -like "$V2\*")) { $_.LocalPort } })
if ($left.Count -gt 0) { "still listening (v2): $($left -join ', ')" } else { "v2 ports clear" }