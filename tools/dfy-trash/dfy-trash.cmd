@echo off
rem dfy-trash - move paths to Recycle Bin (unified cmd/pwsh entry)
set "DFY_PS=pwsh.exe"
where pwsh.exe >nul 2>nul || set "DFY_PS=powershell.exe"
"%DFY_PS%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0dfy-trash.ps1" %*
exit /b %ERRORLEVEL%