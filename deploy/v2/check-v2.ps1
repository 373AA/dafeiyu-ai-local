param([switch]$Deep)
# 大肥鱼 v2 自检（只读，不改配置）：路径/版本、四个 profile 的 dump-config、模型端口、占用情况
$V2   = Split-Path -Parent $MyInvocation.MyCommand.Path
$Src  = Join-Path $V2 'src\dafeiyu-ai-local'
$Dsh  = Join-Path $Src 'dsh_web'
$Node = Join-Path $V2 'node\node.exe'
$Bin  = Join-Path $Dsh 'node_modules\@deepseek-ai\dsh\lib\bin.js'
$bad  = 0

"== 路径"
foreach ($p in @($Src, $Dsh, (Join-Path $V2 'data'), (Join-Path $V2 'cache'), (Join-Path $V2 'proxy\cloud_proxy.py'), (Join-Path $V2 'ov-server\ov.conf'), (Join-Path $V2 'web\dist\index.html'), (Join-Path $V2 'venv\Scripts\pythonw.exe'))) {
  "{0}  {1}" -f $(if (Test-Path $p) { 'OK  ' } else { 'MISS'; $script:bad++ }), $p
}
"== 版本"
& $Node --version
& $Node $Bin --version
& (Join-Path $V2 'venv\Scripts\python.exe') -c "import sys; print(sys.executable, sys.version.split()[0])"

"== dump-config（DSH_HOME=v2 dshhome）"
$oldHome = $env:DSH_HOME
$env:DSH_HOME = Join-Path $Dsh 'dshhome'
Push-Location $Dsh
try {
  foreach ($pf in @('web','dfyweb','dfysdk')) {
    $out = & $Node $Bin --profile $pf --dump-config 2>&1 | Out-String
    $code = $LASTEXITCODE
    $warns = @($out -split "`r?`n" | Where-Object { $_ -match 'warning|Error:' } | Select-Object -First 3)
    "[{0}] exit={1}  lines={2}" -f $pf, $code, @($out -split "`r?`n" | Where-Object { $_.Trim() }).Count
    foreach ($w in $warns) { "    $w"; $bad++ }
    if ($code -ne 0) { $bad++ }
  }
} finally { Pop-Location; if ($null -eq $oldHome) { Remove-Item Env:DSH_HOME -ErrorAction SilentlyContinue } else { $env:DSH_HOME = $oldHome } }

if ($Deep) {
  "== dfysdk stdio initialize 握手"
  # 握手用的 provider/model 按当前生效配置来：云端启用 → provider=cloud + cloud_config.model，并注入
  # DFY_CLOUD_API_KEY；本地 → provider=basalt + cloud_config.local_model / qwen4-quality。
  # （旧版写死 basalt/qwen4-quality，云端模式下必回 error，而且不把 error 计入失败，造成假通过。）
  $prov = 'basalt'; $mdl = 'qwen4-quality'; $apiKey = ''
  try {
    $cc = Get-Content -LiteralPath (Join-Path $V2 'data\cloud_config.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($cc.enabled -eq $true -and ("$($cc.mode)" -eq 'cloud') -and $cc.base_url -and $cc.model) {
      $prov = 'cloud'; $mdl = "$($cc.model)"; $apiKey = "$($cc.api_key)"
    } elseif ($cc.local_model) { $mdl = "$($cc.local_model)" }
  } catch { }
  "   probe provider=$prov model=$mdl (云端 key $(if ($apiKey) { '已注入' } else { '无' }))"
  $psi = New-Object Diagnostics.ProcessStartInfo
  $psi.FileName = $Node; $psi.Arguments = "`"$Bin`" --profile dfysdk"; $psi.WorkingDirectory = $Dsh
  $psi.UseShellExecute = $false; $psi.RedirectStandardInput = $true; $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true; $psi.CreateNoWindow = $true
  $psi.StandardOutputEncoding = [Text.Encoding]::UTF8; $psi.StandardErrorEncoding = [Text.Encoding]::UTF8
  $psi.EnvironmentVariables['DSH_HOME'] = Join-Path $Dsh 'dshhome'
  if ($apiKey) { $psi.EnvironmentVariables['DFY_CLOUD_API_KEY'] = $apiKey }
  $psi.EnvironmentVariables['NO_PROXY'] = '127.0.0.1,localhost'
  $pr = [Diagnostics.Process]::Start($psi)
  Start-Sleep -Seconds 8
  $cwdJson = $Dsh -replace '\\', '\\'
  $req = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"cwd":"' + $cwdJson + '","provider":"' + $prov + '","model":"' + $mdl + '"}}'
  $pr.StandardInput.WriteLine($req); $pr.StandardInput.Flush()
  $t = $pr.StandardOutput.ReadLineAsync()
  if ($t.Wait(35000)) {
    $resp = [string]$t.Result
    "[dfysdk] initialize -> $resp"
    if (-not $resp -or $resp -match '"error"\s*:' -or $resp -notmatch '"result"\s*:') { $bad++ }
  } else { "[dfysdk] 35s 无响应"; $bad++ }
  if (-not $pr.HasExited) { Stop-Process -Id $pr.Id -Force -ErrorAction SilentlyContinue }
  Start-Sleep -Milliseconds 500
  $se = $pr.StandardError.ReadToEnd()
  if ($se.Trim()) { "[dfysdk] STDERR:"; @($se -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 10) | ForEach-Object { "    $_" }; $bad++ } else { "[dfysdk] STDERR 为空" }
}

"== 端口现状"
foreach ($p in @(8090, 8081, 8082, 8083, 1933, 11435, 11437, 11439, 6800, 6811, 6812)) {
  $c = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($c) { $o = Get-CimInstance Win32_Process -Filter "ProcessId=$($c.OwningProcess)" -ErrorAction SilentlyContinue; "{0,5}: LISTEN pid={1} {2}" -f $p, $c.OwningProcess, $o.Name } else { "{0,5}: -" -f $p }
}
if ($bad -gt 0) { "[check] 有 $bad 项异常"; exit 1 }
"[check] 全部通过"