param(
    [int]$Port = 9222
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$ProfileDir = Join-Path $ProjectRoot "profiles\edge"
New-Item -ItemType Directory -Force -Path $ProfileDir | Out-Null

$EdgeCandidates = @(
    "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "C:\Program Files\Microsoft\Edge\Application\msedge.exe"
)

$EdgeExe = $EdgeCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $EdgeExe) {
    $Cmd = Get-Command msedge -ErrorAction SilentlyContinue
    if ($Cmd) { $EdgeExe = $Cmd.Source }
}

if (-not $EdgeExe) {
    Write-Error "Microsoft Edge (msedge.exe) was not found."
    exit 1
}

Write-Host "Launching Agent-Ready Microsoft Edge..."
Write-Host "  Debug Port  : $Port"
Write-Host "  Profile Dir : $ProfileDir"
Write-Host ""
Write-Host "Log into your sites (e.g., Gmail, YouTube, quiz) in this window, then run:"
Write-Host "  .\.venv\Scripts\python.exe main.py"

Start-Process -FilePath $EdgeExe -ArgumentList @(
    "--remote-debugging-port=$Port",
    "--user-data-dir=`"$ProfileDir`"",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--disable-background-mode",
    "about:blank"
)
