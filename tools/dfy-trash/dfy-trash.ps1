# dfy-trash - delete via Recycle Bin (DaFeiYu helper)
# usage: dfy-trash <path> [more paths...]
# moves files/dirs into the Recycle Bin so they stay recoverable.
param(
  [Parameter(ValueFromRemainingArguments = $true)]
  [string[]] $Path
)

Add-Type -AssemblyName Microsoft.VisualBasic

$UIOpt  = [Microsoft.VisualBasic.FileIO.UIOption]::OnlyErrorDialogs
$RecOpt = [Microsoft.VisualBasic.FileIO.RecycleOption]::SendToRecycleBin

if (-not $Path -or $Path.Count -eq 0) {
  Write-Output "dfy-trash: at least one path is required"
  exit 2
}

$bad = 0
foreach ($p in $Path) {
  if ([string]::IsNullOrWhiteSpace($p)) { continue }
  $full = $p
  try {
    if ([System.IO.Path]::IsPathRooted($p)) {
      $full = [System.IO.Path]::GetFullPath($p)
    } else {
      $full = [System.IO.Path]::GetFullPath((Join-Path (Get-Location).Path $p))
    }
  } catch { }

  if (-not (Test-Path -LiteralPath $full)) {
    Write-Output "missing: $full"
    continue
  }

  try {
    $item = Get-Item -LiteralPath $full -Force
    if ($item.PSIsContainer) {
      [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($full, $UIOpt, $RecOpt)
    } else {
      [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($full, $UIOpt, $RecOpt)
    }
    if (Test-Path -LiteralPath $full) {
      Write-Output "failed: $full (still in place)"
      $bad++
    } else {
      Write-Output "trashed: $full"
    }
  } catch {
    Write-Output "failed: $full ($($_.Exception.Message))"
    $bad++
  }
}

if ($bad -gt 0) { exit 1 }
exit 0