# 停止林离 CPU 实例（9881）。只结束占用该端口的 api_v2 进程，不碰其它 python
$ErrorActionPreference = 'Stop'
$conns = Get-NetTCPConnection -LocalPort 9881 -State Listen -ErrorAction SilentlyContinue
if (-not $conns) { '9881 未在监听，无需停止'; return }
foreach ($c in $conns) {
    $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
    if ($p) {
        "结束 $($p.ProcessName) pid=$($p.Id)（占用 $([int]($p.WS / 1MB)) MB）"
        Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
    }
}
Start-Sleep -Seconds 3
if (Get-NetTCPConnection -LocalPort 9881 -State Listen -ErrorAction SilentlyContinue) { "⚠ 9881 仍在监听" } else { '已停止' }