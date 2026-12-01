param([string]$Python = '')
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot)).TrimEnd('\')
$environmentPath = Join-Path $projectRoot '.venv'
$pythonPath = Join-Path $environmentPath 'Scripts\python.exe'
$lockPath = Join-Path $projectRoot 'requirements-lock.txt'
foreach ($relative in @('data\reuters-21578\documents.jsonl', 'data\reuters-21578\manifest.json', 'resources\stopwords.json')) {
    if (-not (Test-Path -LiteralPath (Join-Path $projectRoot $relative))) {
        throw "Required local file is missing: $relative. Restore the HW5 data package. Setup does not download Reuters or access HW4."
    }
}
if (-not (Test-Path -LiteralPath $lockPath)) { throw 'requirements-lock.txt is missing.' }
if (-not (Test-Path -LiteralPath $pythonPath)) {
    if ($Python) {
        & $Python -B -m venv $environmentPath
    } else {
        $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
        if ($null -eq $launcher) { throw 'Python 3.12 is required. Re-run with -Python <python.exe path>.' }
        & $launcher.Source -3.12 -B -m venv $environmentPath
    }
    if ($LASTEXITCODE -ne 0) { throw 'Could not create an independent HW5 environment. Supply Python 3.12 with -Python.' }
}
& $pythonPath -B -c 'import sys; assert sys.version_info[:2] == (3, 12), "Use Python 3.12 for the locked environment"'
if ($LASTEXITCODE -ne 0) { throw 'The HW5 environment must use Python 3.12.' }
& $pythonPath -B -m pip install --requirement $lockPath
if ($LASTEXITCODE -ne 0) { throw 'Installing the locked HW5 packages failed.' }
Write-Host 'HW5 environment is ready. Start with start_hw5.cmd.'
