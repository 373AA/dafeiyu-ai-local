# 干净基线自动测试：空闲时清场 → 确认 Basalt/语音服务就绪 → 跑压测 → 出报告
#
# 由 Windows 计划任务「DafeiyuCleanBaselineSoak」每天 04:00 触发，
# 命中空闲条件（连续 30 分钟无键鼠 + CPU<10%）才开始动手；4:00 起最多等 210 分钟。
#
# 用法：
#   powershell -NoProfile -ExecutionPolicy Bypass -File G:\dafeiyu_v2\tools\clean-baseline-soak.ps1
#   ... -DryRun            只体检、只列出"会清谁"，不做任何结束动作、不跑压测
#   ... -Force             跳过空闲等待立即执行（人工在旁时用）
#   ... -SkipSoak          只清场 + 基线核对，不跑压测
#   ... -Minutes 10        压测时长（默认 30）
#
# 清场白名单：GPT-SoVITS(9880 / api_v2.py)、Steam+桌面日常、Chrome/Edge
# 永不动：Basalt(serve.server)、voice_call、ov-server、本脚本自身
# 报告：G:\dafeiyu_v2\data\clean-baseline\

[CmdletBinding()]
param(
    [int]$Minutes = 30,
    [switch]$Force,
    [switch]$DryRun,
    [switch]$SkipSoak,
    [int]$MaxWaitMinutes = 210,
    [int]$IdleMinutes = 30,
    [double]$CpuPct = 10
)

$ErrorActionPreference = 'Continue'
$Root = 'G:\dafeiyu'
$OutDir = Join-Path $Root 'data\clean-baseline'
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmm'
$script:LogFile = Join-Path $OutDir "run-$stamp.log"
$script:Steps = [ordered]@{}

function Log([string]$msg) {
    $line = '[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $msg
    Add-Content -LiteralPath $script:LogFile -Value $line -Encoding UTF8
    Write-Host $line
}

function Step([string]$name, [string]$result, $detail = $null) {
    $script:Steps[$name] = [ordered]@{ result = $result; detail = $detail }
}

# ---------- 空闲检测 ----------
if (-not ('IdleProbe' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class IdleProbe {
    [StructLayout(LayoutKind.Sequential)]
    public struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }
    [DllImport("user32.dll")]
    public static extern bool GetLastInputInfo(ref LASTINPUTINFO plii);
    public static double IdleSeconds() {
        LASTINPUTINFO info = new LASTINPUTINFO();
        info.cbSize = (uint)Marshal.SizeOf(info);
        if (!GetLastInputInfo(ref info)) return -1;
        uint idle = (uint)(Environment.TickCount - info.dwTime);
        return idle / 1000.0;
    }
}
'@
}

function Get-IdleMinutes {
    $s = [IdleProbe]::IdleSeconds()
    if ($s -lt 0) { return 999 } # 取不到就当作空闲，交给 CPU 判据兜底
    return [math]::Round($s / 60, 1)
}

function Get-CpuPct {
    $vals = @()
    for ($i = 0; $i -lt 3; $i++) {
        $v = (Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average
        if ($null -ne $v) { $vals += [double]$v }
        if ($i -lt 2) { Start-Sleep -Seconds 2 }
    }
    if ($vals.Count -eq 0) { return 0 }
    return [math]::Round(($vals | Measure-Object -Maximum).Maximum, 1)
}

function Get-Gpu {
    $out = & 'C:\Windows\System32\nvidia-smi.exe' --query-gpu=memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits 2>$null
    if (-not $out) { return @{ used = -1; total = -1; util = -1 } }
    $p = ($out -split ',')
    return @{ used = [int]$p[0].Trim(); total = [int]$p[1].Trim(); util = [int]$p[2].Trim() }
}

# ---------- 清场 ----------
$KillNames = @('steam', 'steamwebhelper', 'steamerrorreporter', 'DesktopDaily')
$KillCmdPatterns = @('api_v2\.py')
$ProtectPatterns = @('serve\.server', 'basalt', 'voice_call\.server', 'openviking', 'clean-baseline-soak', 'omni', 'gcu')

function Get-WsMb([int]$procId) {
    try { return [int]((Get-Process -Id $procId -ErrorAction Stop).WorkingSet64 / 1MB) } catch { return -1 }
}

function Get-KillTargets {
    $rows = @()
    $procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
    foreach ($p in $procs) {
        $name = $p.Name
        $cmd = [string]$p.CommandLine
        $hit = $false
        $reason = ''
        $base = [IO.Path]::GetFileNameWithoutExtension($name).ToLower()
        if ($KillNames -contains $base) { $hit = $true; $reason = '白名单程序' }
        foreach ($pat in $KillCmdPatterns) {
            if ($cmd -match $pat) { $hit = $true; $reason = "命令行匹配 $pat" }
        }
        if ($base -eq 'chrome' -or $base -eq 'msedge') { $hit = $true; $reason = '浏览器' }
        if (-not $hit) { continue }
        foreach ($pat in $ProtectPatterns) {
            if ($cmd -match $pat) { $hit = $false; $reason = "被保护规则 $pat 拦下" }
        }
        if ($p.ProcessId -eq $PID) { $hit = $false; $reason = '就是我自己' }
        $rows += [pscustomobject]@{
            pid = $p.ProcessId; name = $name; reason = $reason; hit = $hit
            ws_mb = (Get-WsMb $p.ProcessId)
            cmd = $cmd
        }
    }
    # 9880 端口的占用者也一起算上（GPT-SoVITS 有时不是 python -m 形式起的）
    try {
        $listen = Get-NetTCPConnection -LocalPort 9880 -State Listen -ErrorAction SilentlyContinue
        foreach ($c in $listen) {
            if ($rows.pid -contains $c.OwningProcess) { continue }
            $pr = Get-CimInstance Win32_Process -Filter "ProcessId=$($c.OwningProcess)" -ErrorAction SilentlyContinue
            if ($pr) {
                $rows += [pscustomobject]@{
                    pid = $pr.ProcessId; name = $pr.Name; reason = '占着 9880'
                    hit = $true
                    ws_mb = (Get-WsMb $pr.ProcessId)
                    cmd = [string]$pr.CommandLine
                }
            }
        }
    } catch { }
    return $rows
}

function Clear-HeavyProcesses {
    $targets = @(Get-KillTargets | Where-Object { $_.hit })
    if (-not $targets) { Log '没有需要清理的进程'; Step '清理' 'skip' '无匹配进程'; return }
    foreach ($g in ($targets | Group-Object name)) {
        $mb = ($g.Group | Measure-Object -Property ws_mb -Sum).Sum
        Log "结束 $($g.Name) ×$($g.Count)（$($g.Group[0].reason)，合计 $mb MB）"
        foreach ($t in $g.Group) {
            try { Stop-Process -Id $t.pid -Force -ErrorAction Stop }
            catch { Log "  pid=$($t.pid) 取消失败：$($_.Exception.Message)" }
        }
    }
    Start-Sleep -Seconds 5
    $left = @(Get-KillTargets | Where-Object { $_.hit })
    Step '清理' ($(if ($left.Count -eq 0) { 'ok' } else { 'partial' })) ([ordered]@{
        killed = $targets.Count; remaining = $left.Count
        names = (($targets | Group-Object name) | ForEach-Object { "$($_.Name)×$($_.Count)" }) -join ','
    })
    if ($left.Count -gt 0) { Log "仍有 $($left.Count) 个目标存活：$(($left | ForEach-Object { $_.name }) -join ',')" }
}

# ---------- 就绪核对 ----------
function Ensure-Basalt {
    $health = $null
    try { $health = Invoke-RestMethod 'http://127.0.0.1:8090/health' -TimeoutSec 5 } catch {
        Log "8090 不可达：$($_.Exception.Message)"; Step 'Basalt' 'fail' '8090 不可达'; return $false
    }
    if ($health.loaded) { Log "Basalt 已载入：$($health.model)"; Step 'Basalt' 'ok' "$($health.model) loaded"; return $true }
    Log 'Basalt 未载入，发一条最小请求触发加载（可能要等几分钟）'
    $body = @{ model = 'qwen4-speed'; messages = @(@{ role = 'user'; content = 'hi' }); max_tokens = 1; stream = $false } | ConvertTo-Json -Depth 5
    try {
        Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8090/v1/chat/completions' `
            -Headers @{ Authorization = 'Bearer sk-basalt-local' } -ContentType 'application/json' `
            -Body $body -TimeoutSec 600 | Out-Null
    } catch { Log "加载请求返回异常（可能是超时，继续看 /health）：$($_.Exception.Message)" }
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 5
        try { $h = Invoke-RestMethod 'http://127.0.0.1:8090/health' -TimeoutSec 5 } catch { continue }
        if ($h.loaded) { Log 'Basalt 载入完成'; Step 'Basalt' 'ok' "$($h.model) loaded(触发加载)"; return $true }
    }
    Step 'Basalt' 'fail' '加载超时'
    return $false
}

$VoiceCfg = 'G:\dafeiyu_v2\voice_call\config.json'
$script:EngineBefore = $null

function Set-VoiceEngine([string]$name) {
    # 压测一律用 edge：林离（sovits）走 CPU，每句 1.6–2.8 s，会把首字延迟基线彻底打偏
    $c = Get-Content -LiteralPath $VoiceCfg -Raw -Encoding UTF8 | ConvertFrom-Json
    $cur = [string]$c.tts.engine
    if (-not $script:EngineBefore) { $script:EngineBefore = $cur }
    if ($cur -eq $name) { return $false }
    $c.tts.engine = $name
    $c | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $VoiceCfg -Encoding UTF8
    Log "tts.engine：$cur → $name"
    return $true
}

function Restart-VoiceService {
    $conns = Get-NetTCPConnection -LocalPort 19400 -State Listen -ErrorAction SilentlyContinue
    foreach ($c in $conns) {
        $proc = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
        if ($proc -and $proc.ProcessName -match 'python') { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
    }
    Start-Sleep -Seconds 2
    $cmd = 'cmd /c powershell -NoProfile -ExecutionPolicy Bypass -File "G:\dafeiyu_v2\start-voice-call.ps1" > G:\dafeiyu_v2\cache\vc-start.log 2>&1'
    ([wmiclass]'Win32_Process').Create($cmd) | Out-Null
    for ($i = 0; $i -lt 24; $i++) {
        Start-Sleep -Seconds 5
        if (Get-NetTCPConnection -LocalPort 19400 -State Listen -ErrorAction SilentlyContinue) { return $true }
    }
    return $false
}

function Ensure-VoiceService {
    $switched = Set-VoiceEngine 'edge'
    $listen = Get-NetTCPConnection -LocalPort 19400 -State Listen -ErrorAction SilentlyContinue
    if ($switched -and $listen) {
        Log '引擎从 sovits 切回 edge，重启语音服务使其生效'
        $listen = if (Restart-VoiceService) { $true } else { $null }
    }
    if (-not $listen) {
        Log '19400 没在监听，后台拉起语音服务'
        $cmd = 'cmd /c powershell -NoProfile -ExecutionPolicy Bypass -File "G:\dafeiyu_v2\start-voice-call.ps1" > G:\dafeiyu_v2\cache\vc-start.log 2>&1'
        ([wmiclass]'Win32_Process').Create($cmd) | Out-Null
        for ($i = 0; $i -lt 24; $i++) {
            Start-Sleep -Seconds 5
            if (Get-NetTCPConnection -LocalPort 19400 -State Listen -ErrorAction SilentlyContinue) { break }
        }
    }
    try {
        $h = Invoke-RestMethod 'http://127.0.0.1:19400/health' -TimeoutSec 10
        Log "语音服务就绪：asr_loaded=$($h.asr_loaded) model=$($h.model) tts=$($h.tts)"
        Step '语音服务' ($(if ($h.asr_loaded) { 'ok' } else { 'warn' })) ([ordered]@{ asr_loaded = $h.asr_loaded; model = $h.model })
        return $true
    } catch { Log "语音服务不可用：$($_.Exception.Message)"; Step '语音服务' 'fail' $_.Exception.Message; return $false }
}

# ---------- 主流程 ----------
Log "===== 干净基线测试开始（干跑=$($DryRun) 强制=$($Force) 时长=$Minutes 分钟）====="
$lock = Join-Path $OutDir 'running.lock'
if (Test-Path -LiteralPath $lock) {
    $oldPid = (Get-Content -LiteralPath $lock -Raw).Trim()
    if ($oldPid -and (Get-Process -Id $oldPid -ErrorAction SilentlyContinue)) {
        Log "已有实例在跑（pid=$oldPid），本次退出"; exit 0
    }
}
if (-not $DryRun) { Set-Content -LiteralPath $lock -Value $PID -Encoding ASCII }

try {
    # 1) 等空闲
    $waitStart = Get-Date
    while (-not $Force) {
        $idle = Get-IdleMinutes
        $cpu = Get-CpuPct
        Log "空闲检查：无输入 $idle 分钟 / CPU $cpu%（判据 ≥$IdleMinutes 分钟且 <$CpuPct%）"
        if ($idle -ge $IdleMinutes -and $cpu -lt $CpuPct) { Step '空闲判定' 'ok' ([ordered]@{ idle_min = $idle; cpu = $cpu }); break }
        if (((Get-Date) - $waitStart).TotalMinutes -gt $MaxWaitMinutes) {
            Log "等待超过 $MaxWaitMinutes 分钟仍不空闲，本次不做（不动任何进程）"
            Step '空闲判定' 'busy' ([ordered]@{ idle_min = $idle; cpu = $cpu })
            $script:aborted = $true
            break
        }
        Start-Sleep -Seconds 600
    }
    if ($script:aborted) { return }

    $gpu0 = Get-Gpu
    Log "清场前 GPU：$($gpu0.used)/$($gpu0.total) MiB，利用率 $($gpu0.util)%"
    Step '清场前GPU' 'info' $gpu0

    $targets = @(Get-KillTargets | Where-Object { $_.hit })
    if ($DryRun) {
        Log ("干跑：命中 $($targets.Count) 个可清理进程")
        foreach ($g in ($targets | Group-Object name)) {
            $mb = ($g.Group | Measure-Object -Property ws_mb -Sum).Sum
            Log "  [会结束] $($g.Name) ×$($g.Count)（$($g.Group[0].reason)，合计 $mb MB）"
        }
        # 干跑不触发加载，只报告现状
        try {
            $h = Invoke-RestMethod 'http://127.0.0.1:8090/health' -TimeoutSec 5
            Log "Basalt 现状：loaded=$($h.loaded) model=$($h.model)"
            Step 'Basalt' ($(if ($h.loaded) { 'ok' } else { 'warn' })) ([ordered]@{ loaded = $h.loaded; model = $h.model })
        } catch { Log "8090 不可达：$($_.Exception.Message)"; Step 'Basalt' 'fail' '不可达' }
        Ensure-VoiceService | Out-Null
        $gpu1 = Get-Gpu
        Log "干跑结束，GPU 现状：$($gpu1.used)/$($gpu1.total) MiB，利用率 $($gpu1.util)%"
        Step '清理' 'dryrun' ([ordered]@{ would_kill = $targets.Count })
        return
    }

    # 2) 清场
    Clear-HeavyProcesses
    $gpu1 = Get-Gpu
    Log "清场后 GPU：$($gpu1.used)/$($gpu1.total) MiB，利用率 $($gpu1.util)%"
    Step '清场后GPU' 'info' $gpu1

    # 3) 就绪
    $basaltOk = Ensure-Basalt
    $voiceOk = Ensure-VoiceService
    if (-not ($basaltOk -and $voiceOk)) {
        Log '基线没准备好，不跑压测（避免出无效数字）'
        Step '压测' 'skip' '基座未就绪'
        return
    }
    if ($SkipSoak) { Log '按参数跳过压测'; Step '压测' 'skip' 'SkipSoak'; return }

    # 4) 压测（network 走本地直连 + edge-tts 走代理）
    $env:NO_PROXY = '127.0.0.1,localhost'
    $env:HTTP_PROXY = 'http://127.0.0.1:7897'
    $env:HTTPS_PROXY = 'http://127.0.0.1:7897'
    $py = Join-Path $Root 'venv\Scripts\python.exe'
    Push-Location $Root
    try {
        Log "开始 $Minutes 分钟压测（e2e_selftest --mode auto）"
        $soakLog = Join-Path $OutDir "soak-$stamp.log"
        & $py -m voice_call.selftest.e2e_selftest --minutes $Minutes --mode auto 2>&1 |
            Tee-Object -FilePath $soakLog | Select-Object -Last 12 | ForEach-Object { Log "  $_" }
        Step '压测' ($(if ($LASTEXITCODE -eq 0) { 'ok' } else { 'fail' })) ([ordered]@{ exit = $LASTEXITCODE; log = $soakLog })

        Log '打断回归（barge_selftest 5 轮）'
        & $py -m voice_call.selftest.barge_selftest --rounds 5 2>&1 |
            Tee-Object -FilePath (Join-Path $OutDir "barge-$stamp.log") | Select-Object -Last 8 | ForEach-Object { Log "  $_" }
        Step '打断' ($(if ($LASTEXITCODE -eq 0) { 'ok' } else { 'fail' })) $LASTEXITCODE

        Log 'ASR 句尾回归（纯 CPU）'
        & $py -m voice_call.selftest.asr_tail_selftest --voices 2 2>&1 |
            Tee-Object -FilePath (Join-Path $OutDir "asrtail-$stamp.log") | Select-Object -Last 6 | ForEach-Object { Log "  $_" }
        Step 'ASR句尾' ($(if ($LASTEXITCODE -eq 0) { 'ok' } else { 'fail' })) $LASTEXITCODE
    } finally { Pop-Location }

    $gpu2 = Get-Gpu
    Log "压测后 GPU 峰值参考：$($gpu2.used)/$($gpu2.total) MiB"
    Step '压测后GPU' 'info' $gpu2
}
finally {
    if (-not $DryRun) { Remove-Item -LiteralPath $lock -Force -ErrorAction SilentlyContinue }

    # 恢复压测前的 TTS 引擎（例如用户平时用林离）
    if ($script:EngineBefore -and $script:EngineBefore -ne 'edge') {
        try {
            if (Set-VoiceEngine $script:EngineBefore) {
                # 恢复成林离时，清场阶段已经把 9881 的实例杀掉了，这里补拉一个（CPU、零显存）
                if ($script:EngineBefore -eq 'sovits') {
                    try {
                        & 'G:\dafeiyu_v2\tools\start-sovits-cpu.ps1' -Wait -TimeoutSec 120 2>&1 |
                            ForEach-Object { Log "  [sovits] $_" }
                    } catch { Log "拉不起 9881 CPU 实例：$($_.Exception.Message)" }
                }
                if (Restart-VoiceService) { Log "已恢复 tts.engine=$($script:EngineBefore) 并重启语音服务" }
                else { Log "已恢复 tts.engine=$($script:EngineBefore)，但语音服务没起来，需手动重启" }
            }
        } catch { Log "恢复 tts.engine 失败：$($_.Exception.Message)" }
    }

    # ---------- 汇总 ----------
    $soak = $null
    $p = Join-Path $Root 'cache\e2e-soak.json'
    if (Test-Path -LiteralPath $p) {
        try { $soak = Get-Content -LiteralPath $p -Raw -Encoding UTF8 | ConvertFrom-Json } catch { }
    }
    $soakSummary = $null
    if ($soak) {
        $soakSummary = [ordered]@{
            rounds = $soak.rounds; ok_rate = $soak.ok_rate
            first_char_p50 = $soak.first_char_p50; first_char_p90 = $soak.first_char_p90
            first_char_max = $soak.first_char_max
            gpu_mem_max = $soak.gpu_mem_max
        }
    }
    $summary = [ordered]@{
        时间 = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
        干跑 = [bool]$DryRun
        强制 = [bool]$Force
        压测分钟 = $Minutes
        步骤 = $script:Steps
        压测摘要 = $soakSummary
        日志 = $script:LogFile
    }
    $jsonPath = Join-Path $OutDir "summary-$stamp.json"
    $summary | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $jsonPath -Encoding UTF8
    Log "汇总写入 $jsonPath"
    Write-Host "SUMMARY_JSON=$jsonPath"
}