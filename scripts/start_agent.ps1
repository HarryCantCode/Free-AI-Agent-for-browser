param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$AgentArgs
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$MainPy = Join-Path $ProjectRoot "main.py"
$LaunchEdgeScript = Join-Path $PSScriptRoot "launch_edge_agent.ps1"

if (-not (Test-Path $PythonExe)) {
    Write-Error "Virtual environment not found at $PythonExe. Create it and install requirements.txt first."
    exit 1
}

function Test-TcpPort {
    param([int]$Port)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        $connected = $async.AsyncWaitHandle.WaitOne(250, $false)
        if ($connected -and $client.Connected) {
            $client.EndConnect($async)
            return $true
        }
        return $false
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

$UtilityFlags = @("--help", "-h", "--check-config", "--tasks", "--list-prefs", "--show-data", "--recall")
$IsUtilityOnly = $false
foreach ($arg in $AgentArgs) {
    if (
        $UtilityFlags -contains $arg -or
        $arg -eq "--set-pref" -or $arg -like "--set-pref=*" -or
        $arg -like "--show-data=*" -or $arg -like "--recall=*"
    ) {
        $IsUtilityOnly = $true
        break
    }
}

if (-not $IsUtilityOnly) {
    $Port = 9222
    try {
        Push-Location $ProjectRoot
        $cfgPort = & $PythonExe -c "from config import load_settings; print(load_settings().cdp_port)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $cfgPort -match '^\d+$') {
            $Port = [int]$cfgPort
        }
    } catch {
        $Port = 9222
    } finally {
        Pop-Location
    }

    for ($i = 0; $i -lt $AgentArgs.Count; $i++) {
        if ($AgentArgs[$i] -eq "--port" -and ($i + 1) -lt $AgentArgs.Count -and $AgentArgs[$i + 1] -match '^\d+$') {
            $Port = [int]$AgentArgs[$i + 1]
        } elseif ($AgentArgs[$i] -like "--port=*" -and ($AgentArgs[$i].Substring(7) -match '^\d+$')) {
            $Port = [int]$AgentArgs[$i].Substring(7)
        }
    }

    if (Test-TcpPort -Port $Port) {
        Write-Host "Agent-Ready browser is already running on port $Port."
    } else {
        Write-Host "Agent-Ready browser is closed. Starting Microsoft Edge on port $Port..."
        & $LaunchEdgeScript -Port $Port
        $ready = $false
        for ($attempt = 0; $attempt -lt 40; $attempt++) {
            if (Test-TcpPort -Port $Port) {
                $ready = $true
                break
            }
            Start-Sleep -Milliseconds 250
        }
        if ($ready) {
            Write-Host "Browser ready on port $Port."
        } else {
            Write-Warning "Edge launched, but port $Port is still initializing; main.py will connect automatically."
        }
    }
}

Set-Location $ProjectRoot
& $PythonExe $MainPy @AgentArgs
exit $LASTEXITCODE
