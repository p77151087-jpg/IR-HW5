$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot)).TrimEnd('\')
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Run scripts\setup_hw5.ps1 first.' }
$reportDirectory = Join-Path $projectRoot 'reports\tests'
New-Item -ItemType Directory -Path $reportDirectory -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $projectRoot 'tmp') -Force | Out-Null
$stamp = [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss-fff') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 8)
$testTemporaryPath = Join-Path $projectRoot "tmp\pytest-$stamp"
$reportPath = Join-Path $reportDirectory "pytest-$stamp.xml"
Push-Location -LiteralPath $projectRoot
try {
    & $pythonPath -B -X utf8 -m pytest -q -p no:cacheprovider --basetemp $testTemporaryPath --junitxml $reportPath tests
    if ($LASTEXITCODE -ne 0) { throw "HW5 tests failed (exit $LASTEXITCODE). Report: $reportPath" }
    Write-Host "HW5 tests passed. Report: $reportPath"
} finally { Pop-Location }
