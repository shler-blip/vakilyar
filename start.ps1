param([int]$Port = 8765, [switch]$NoOpen)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    throw 'Run .\setup.ps1 first.'
}
$taskArgs = @('-m', 'vakilyar', '--port', $Port)
if ($NoOpen) { $taskArgs += '--no-open' }
& '.\.venv\Scripts\python.exe' @taskArgs
exit $LASTEXITCODE
