# 林离（GPT-SoVITS）CPU 实例：9881 端口，零显存，约 5 GB 内存
# 关键点：启动前清空 CUDA_VISIBLE_DEVICES，否则 torch 仍会初始化 CUDA 上下文白占约 400 MB 显存
# 用法：.\start-sovits-cpu.ps1 [-Wait]   /   .\stop-sovits-cpu.ps1
param([switch]$Wait, [int]$TimeoutSec = 120)
$ErrorActionPreference = 'Stop'
$env:NO_PROXY = '127.0.0.1,localhost'
$env:HTTP_PROXY = ''
$env:HTTPS_PROXY = ''

$Gs = 'G:\GPT-SoVITS-v2pro-20250604-nvidia50'
$Cfg = 'G:\dafeiyu\models\gptsovits\olivia\tts_infer_cpu.yaml'
$Log = 'G:\dafeiyu_v2\cache\sovits-cpu.log'

$listen = Get-NetTCPConnection -LocalPort 9881 -State Listen -ErrorAction SilentlyContinue
if ($listen) {
    "9881 已在监听（pid=$($listen[0].OwningProcess)），无需重复启动"
    return
}
if (-not (Test-Path "$Gs\runtime\python.exe")) { throw "找不到 GPT-SoVITS runtime：$Gs\runtime\python.exe" }
if (-not (Test-Path $Cfg)) { throw "找不到 CPU 推理配置：$Cfg" }

# 日志滚动，避免无限增长
if (Test-Path $Log) { Move-Item $Log "$Log.1" -Force }
$cmd = "cmd /c set CUDA_VISIBLE_DEVICES= && cd /d `"$Gs`" && runtime\python.exe api_v2.py -a 127.0.0.1 -p 9881 -c `"$Cfg`" > `"$Log`" 2>&1"
$r = ([wmiclass]'Win32_Process').Create($cmd)
"已派生（ReturnValue=$($r.ReturnValue) pid=$($r.ProcessId)），日志：$Log"

if (-not $Wait) { return }
$t0 = Get-Date
while (((Get-Date) - $t0).TotalSeconds -lt $TimeoutSec) {
    Start-Sleep -Seconds 3
    if (Get-NetTCPConnection -LocalPort 9881 -State Listen -ErrorAction SilentlyContinue) {
        "9881 就绪，用时 $([int]((Get-Date) - $t0).TotalSeconds) 秒"
        return
    }
}
throw "等 $TimeoutSec 秒仍未监听 9881，看日志：$Log"