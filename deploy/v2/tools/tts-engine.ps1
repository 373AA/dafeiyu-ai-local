# 语音通话 TTS 音色切换：edge（云端，首包约 0.5 s）<-> sovits（林离，CPU 零显存，每句 1.6–2.8 s）
# 用法：
#   .\tts-engine.ps1                 # 查看当前引擎
#   .\tts-engine.ps1 -Engine sovits  # 切到林离（CPU 实例 9881）
#   .\tts-engine.ps1 -Engine sovits -Gpu   # 切到林离（GPU 实例 9880，约占 4 GB 显存）
#   .\tts-engine.ps1 -Engine edge    # 切回 edge
#   .\tts-engine.ps1 -Engine sovits -NoRestart   # 只改配置不重启服务
param(
    [ValidateSet('edge', 'sovits')]
    [string]$Engine = '',
    [switch]$Gpu,
    [switch]$NoRestart
)
$ErrorActionPreference = 'Stop'
# 本机回环必须绕开系统代理（127.0.0.1:7897），否则探活/健康检查会误判失败
$env:NO_PROXY = '127.0.0.1,localhost'
$env:HTTP_PROXY = ''
$env:HTTPS_PROXY = ''
$root = 'G:\dafeiyu'
$cfgPath = Join-Path $root 'voice_call\config.json'

$cfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $Engine) {
    "当前 tts.engine = $($cfg.tts.engine)；sovits.base_url = $($cfg.tts.sovits.base_url)"
    return
}

$cfg.tts.engine = $Engine
if ($Engine -eq 'sovits') {
    $url = if ($Gpu) { $cfg.tts.sovits.base_url_gpu } else { $cfg.tts.sovits.base_url }
    $cfg.tts.sovits.base_url = $url
    "sovits 实例：$url"
    # 探活，不通就提示（不自动拉起，避免和 Basalt 抢卡/占内存）
    $probe = $url -replace 'http://', ''
    $hp = $probe.Split(':')
    try {
        $r = Invoke-WebRequest -Method Get -Uri "$url/docs" -TimeoutSec 3 -UseBasicParsing -ErrorAction Stop
        "实例在线（HTTP $($r.StatusCode)）"
    } catch {
        "⚠ 实例没响应：$url —— 先起 GPT-SoVITS 再切换（见运行说明第 10 节）"
    }
}
$cfg | ConvertTo-Json -Depth 10 | Set-Content $cfgPath -Encoding UTF8
"已写入 tts.engine = $Engine"

if ($NoRestart) { "未重启服务（-NoRestart）"; return }

# 重启 19400：只按端口定位本服务进程，Stop-Process 自身，禁 taskkill /T（会连带杀 Basalt）
$conns = Get-NetTCPConnection -LocalPort 19400 -State Listen -ErrorAction SilentlyContinue
foreach ($c in $conns) {
    $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
    if ($p -and $p.ProcessName -match 'python') {
        "停掉旧服务 pid $($p.Id)"
        Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
    }
}
Start-Sleep -Seconds 2
$start = Join-Path $root 'start-voice-call.ps1'
# 派生时重定向输出：否则 Start-Process 继承句柄会让 WMI 起的 shell 挂死，服务起不来
$cmd = "cmd /c powershell -NoProfile -ExecutionPolicy Bypass -File `"$start`" > `"$root\cache\start-vc.log`" 2>&1"
([wmiclass]'Win32_Process').Create($cmd) | Out-Null
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 2
    try {
        $h = Invoke-WebRequest -Uri 'http://127.0.0.1:19400/health' -TimeoutSec 3 -UseBasicParsing
        "服务已就绪：$($h.Content)"
        return
    } catch { }
}
"⚠ 30 次轮询仍没等到 /health，去看 G:\dafeiyu_v2\data\voice_call\server.log.err"