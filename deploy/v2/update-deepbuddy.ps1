<#
更新大肥鱼 v2 自带的 DeepBuddy（G:\dafeiyu_v2\DeepBuddy，源码版 · git 跟踪 Gitee 上游）。
用法：
  .\update-deepbuddy.ps1              # 拉取上游最新源码 + 按需补装依赖
  .\update-deepbuddy.ps1 -Restart     # 更新完顺手重启 DeepBuddy 窗口
  .\update-deepbuddy.ps1 -Check       # 只看有没有新提交 / 版本号，不改动

可更新性说明：
  - DeepBuddy 目录是一个干净的 git 工作副本（不手改上游文件）；本机数据 config.json / workspace /
    runtime / components / .venv 都在 .gitignore 或 .git\info\exclude 里，pull 不会冲突也不会被覆盖。
  - 上游仓库：https://gitee.com/liu-xingyuec/deepbuddy（默认分支 master）。
  - 应用内「检查更新」在源码模式下只能把安装包下载到 %LOCALAPPDATA%\DeepBuddy\updates，不会替换源码，
    所以源码版请用本脚本更新；打包版（DeepBuddy.exe）才走应用内替换。
#>
[CmdletBinding()]
param(
    [switch]$Restart,
    [switch]$Check
)
$ErrorActionPreference = 'Stop'
$Buddy = Join-Path $PSScriptRoot 'DeepBuddy'
if (-not (Test-Path -LiteralPath (Join-Path $Buddy 'deepbuddy.py'))) { Write-Host "[DeepBuddy] 没找到 $Buddy\deepbuddy.py"; exit 1 }
if (-not (Test-Path -LiteralPath (Join-Path $Buddy '.git'))) { Write-Host "[DeepBuddy] $Buddy 不是 git 工作副本，无法自动更新"; exit 1 }

function Get-BuddyVersion([string]$dir) {
    $f = Join-Path $dir 'deepbuddy.py'
    if (Test-Path -LiteralPath $f) {
        $m = Select-String -LiteralPath $f -Pattern '^APP_VERSION\s*=\s*"([^"]+)"' -Encoding UTF8 | Select-Object -First 1
        if ($m) { return $m.Matches[0].Groups[1].Value }
    }
    return '?'
}
$git = 'git'
$oldHead = (& $git -C $Buddy rev-parse --short HEAD).Trim()
$oldVer = Get-BuddyVersion $Buddy
Write-Host "[DeepBuddy] 当前：$oldVer（$oldHead）"

& $git -C $Buddy fetch --quiet origin master 2>&1 | ForEach-Object { Write-Host "  $_" }
if ($LASTEXITCODE -ne 0) { Write-Host '[DeepBuddy] 拉取失败：检查网络（Gitee 国内直连，一般不需要代理）'; exit 2 }
$newHead = (& $git -C $Buddy rev-parse --short origin/master).Trim()
if ($oldHead -eq $newHead) {
    Write-Host '[DeepBuddy] 已是最新，无新提交。'
    if ($Check) { exit 0 }
} elseif ($Check) {
    Write-Host "[DeepBuddy] 有新提交：$oldHead -> $newHead（去掉 -Check 执行更新）"
    & $git -C $Buddy log --oneline "$oldHead..origin/master" | Select-Object -First 8 | ForEach-Object { Write-Host "  $_" }
    exit 0
} else {
    $dirty = (& $git -C $Buddy status --porcelain)
    if ($dirty) { Write-Host '[DeepBuddy] 工作区有本机改动，放弃自动合并（请先处理）：'; $dirty | ForEach-Object { Write-Host "  $_" }; exit 3 }
    & $git -C $Buddy merge --ff-only origin/master 2>&1 | ForEach-Object { Write-Host "  $_" }
    if ($LASTEXITCODE -ne 0) { Write-Host '[DeepBuddy] 快进合并失败'; exit 4 }
    $reqChanged = $false
    try { $reqChanged = [bool](& $git -C $Buddy diff --name-only "$oldHead..HEAD" -- requirements.txt) } catch { $reqChanged = $true }
    if ($reqChanged) {
        Write-Host '[DeepBuddy] requirements.txt 有变化，补装依赖…'
        $env:HTTPS_PROXY = if ($env:HTTPS_PROXY) { $env:HTTPS_PROXY } else { 'http://127.0.0.1:7897' }
        $env:HTTP_PROXY  = if ($env:HTTP_PROXY)  { $env:HTTP_PROXY }  else { 'http://127.0.0.1:7897' }
        & (Join-Path $Buddy '.venv\Scripts\python.exe') -m pip install -q -r (Join-Path $Buddy 'requirements.txt') 2>&1 | Select-Object -Last 3 | ForEach-Object { Write-Host "  $_" }
        if ($LASTEXITCODE -ne 0) { Write-Host '[DeepBuddy] 依赖安装失败，代码已更新但可能缺包'; exit 5 }
    } else {
        Write-Host '[DeepBuddy] requirements.txt 无变化，跳过依赖安装。'
    }
}
$newVer = Get-BuddyVersion $Buddy
$newHead = (& $git -C $Buddy rev-parse --short HEAD).Trim()
Write-Host "[DeepBuddy] 更新后：$newVer（$newHead）"

if ($Restart) {
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object { $_.CommandLine -match 'deepbuddy\.py' } | ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Milliseconds 800
    $env:DFY_DIR = Join-Path $PSScriptRoot 'data'
    Start-Process -FilePath (Join-Path $Buddy '.venv\Scripts\pythonw.exe') -ArgumentList "`"$(Join-Path $Buddy 'deepbuddy.py')`"" -WorkingDirectory $Buddy
    Write-Host '[DeepBuddy] 已重启 DeepBuddy 窗口（同样会由大肥鱼下次启动自动带起）。'
} else {
    $running = @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object { $_.CommandLine -match 'deepbuddy\.py' })
    if ($running.Count -gt 0) { Write-Host '[DeepBuddy] 提示：DeepBuddy 正在运行，新代码在重启后生效（更新完可加 -Restart，或关闭窗口后再开）。' }
}
exit 0