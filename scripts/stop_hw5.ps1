$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot)).TrimEnd('\')
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$applicationPath = Join-Path $projectRoot 'app.py'
$recordPath = Join-Path $projectRoot '.runtime\server.json'
if (-not (Test-Path -LiteralPath $recordPath)) { Write-Host 'No recorded HW5 server.'; exit 0 }
try { $record = Get-Content -LiteralPath $recordPath -Raw -Encoding UTF8 | ConvertFrom-Json } catch {
    throw 'Invalid HW5 process record; no process was stopped.'
}
$serviceProcessId = 0
if ($record.root -ne $projectRoot -or $record.port -ne 8505 -or
    -not [int]::TryParse([string]$record.process_id, [ref]$serviceProcessId) -or $serviceProcessId -le 0) {
    throw 'HW5 process record belongs to another application; no process was stopped.'
}
$instance = Get-CimInstance Win32_Process -Filter "ProcessId = $serviceProcessId" -ErrorAction SilentlyContinue
if ($null -eq $instance) {
    Remove-Item -LiteralPath $recordPath
    Write-Host 'Recorded HW5 process has already exited.'
    exit 0
}
if ([string]::IsNullOrEmpty($instance.CommandLine) -or
    [string]$instance.CreationDate.ToUniversalTime().Ticks -ne [string]$record.create_time_utc_ticks -or
    $instance.CommandLine -cne $record.command_line -or
    $instance.CommandLine.IndexOf($pythonPath, [StringComparison]::OrdinalIgnoreCase) -lt 0 -or
    $instance.CommandLine.IndexOf($applicationPath, [StringComparison]::OrdinalIgnoreCase) -lt 0 -or
    $instance.CommandLine -notmatch '\s-m\s+streamlit\s+run\s+' -or
    $instance.CommandLine -notmatch '(?:^|\s)--server\.port(?:=|\s+)8505(?:\s|$)') {
    throw 'PID, creation time or command line does not match this HW5 service; no process was stopped.'
}
Stop-Process -Id $serviceProcessId -ErrorAction Stop
try { Wait-Process -Id $serviceProcessId -Timeout 10 -ErrorAction Stop } catch {
    $remaining = Get-CimInstance Win32_Process -Filter "ProcessId = $serviceProcessId" -ErrorAction SilentlyContinue
    if ($null -ne $remaining -and [string]$remaining.CreationDate.ToUniversalTime().Ticks -eq [string]$record.create_time_utc_ticks) {
        throw 'HW5 process did not exit; retained its process record.'
    }
}
Remove-Item -LiteralPath $recordPath
Write-Host 'Stopped this project''s HW5 server.'
