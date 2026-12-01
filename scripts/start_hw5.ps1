param([switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot)).TrimEnd('\')
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$applicationPath = Join-Path $projectRoot 'app.py'
$runtimePath = Join-Path $projectRoot '.runtime'
$recordPath = Join-Path $runtimePath 'server.json'
$serviceUrl = 'http://127.0.0.1:8505'

function Get-RecordedProcess($record) {
    if ($null -eq $record -or $record.root -ne $projectRoot -or $record.port -ne 8505) { return $null }
    $serviceProcessId = 0
    if (-not [int]::TryParse([string]$record.process_id, [ref]$serviceProcessId) -or $serviceProcessId -le 0) { return $null }
    $instance = Get-CimInstance Win32_Process -Filter "ProcessId = $serviceProcessId" -ErrorAction SilentlyContinue
    if ($null -eq $instance -or [string]::IsNullOrEmpty($instance.CommandLine)) { return $null }
    $creationTicks = [string]$instance.CreationDate.ToUniversalTime().Ticks
    if ($creationTicks -ne [string]$record.create_time_utc_ticks -or $instance.CommandLine -cne $record.command_line) { return $null }
    if ($instance.CommandLine.IndexOf($pythonPath, [StringComparison]::OrdinalIgnoreCase) -lt 0 -or
        $instance.CommandLine.IndexOf($applicationPath, [StringComparison]::OrdinalIgnoreCase) -lt 0 -or
        $instance.CommandLine -notmatch '\s-m\s+streamlit\s+run\s+' -or
        $instance.CommandLine -notmatch '(?:^|\s)--server\.port(?:=|\s+)8505(?:\s|$)') { return $null }
    return $instance
}

function Wait-ServiceReady($record) {
    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    while ([DateTime]::UtcNow -lt $deadline) {
        if ($null -eq (Get-RecordedProcess $record)) { throw 'HW5 server exited. Inspect .runtime log files.' }
        try {
            $response = Invoke-WebRequest -Uri "$serviceUrl/_stcore/health" -UseBasicParsing -TimeoutSec 2
            if ($response.StatusCode -eq 200 -and $response.Content.Trim() -eq 'ok') { return }
        } catch { }
        Start-Sleep -Milliseconds 300
    }
    throw 'HW5 server is not ready after 45 seconds. Inspect .runtime log files; the recorded process was left running.'
}

if (-not (Test-Path -LiteralPath $pythonPath) -or -not (Test-Path -LiteralPath $applicationPath)) {
    throw 'HW5 environment/app is missing. Run scripts\setup_hw5.ps1 first.'
}
New-Item -ItemType Directory -Path $runtimePath -Force | Out-Null
$record = $null
if (Test-Path -LiteralPath $recordPath) {
    try { $record = Get-Content -LiteralPath $recordPath -Raw -Encoding UTF8 | ConvertFrom-Json } catch { $record = $null }
}
if ($null -ne (Get-RecordedProcess $record)) {
    Wait-ServiceReady $record
    Write-Host "Reusing this project's HW5 server: $serviceUrl"
    if (-not $NoBrowser) { Start-Process $serviceUrl }
    exit 0
}

$listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Parse('127.0.0.1'), 8505)
try { $listener.Start() } catch {
    throw 'Port 8505 is occupied by an unverified process. No process was stopped. Free the port, then start HW5 again.'
} finally { $listener.Stop() }

$stamp = [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss-fff')
$stdoutPath = Join-Path $runtimePath "streamlit-$stamp.stdout.log"
$stderrPath = Join-Path $runtimePath "streamlit-$stamp.stderr.log"
$arguments = @('-B', '-X', 'utf8', '-m', 'streamlit', 'run', ('"' + $applicationPath + '"'),
    '--server.address', '127.0.0.1', '--server.port', '8505', '--server.headless', 'true',
    '--browser.gatherUsageStats', 'false')
$serverProcess = Start-Process -FilePath $pythonPath -ArgumentList $arguments -WorkingDirectory $projectRoot `
    -WindowStyle Hidden -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath -PassThru
$instance = $null
for ($attempt = 0; $attempt -lt 20 -and $null -eq $instance; $attempt++) {
    $instance = Get-CimInstance Win32_Process -Filter "ProcessId = $($serverProcess.Id)" -ErrorAction SilentlyContinue
    if ($null -eq $instance) { Start-Sleep -Milliseconds 100 }
}
if ($null -eq $instance) { throw "HW5 server failed to start. Inspect $stderrPath" }
$record = [ordered]@{
    root = $projectRoot
    port = 8505
    process_id = [int]$instance.ProcessId
    create_time_utc_ticks = [string]$instance.CreationDate.ToUniversalTime().Ticks
    command_line = [string]$instance.CommandLine
    stdout = $stdoutPath
    stderr = $stderrPath
}
$record | ConvertTo-Json | Set-Content -LiteralPath $recordPath -Encoding UTF8
Wait-ServiceReady ([pscustomobject]$record)
Write-Host "HW5 is ready: $serviceUrl"
if (-not $NoBrowser) { Start-Process $serviceUrl }
