param([string]$Python, [switch]$Dev)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

function Test-Python([string]$Executable, [string[]]$Arguments) {
    try {
        & $Executable @Arguments 2>$null | Out-Null
        return $LASTEXITCODE -eq 0
    } catch {
        return $false
    }
}

$venvDir = Join-Path $PSScriptRoot '.venv'
$venvPython = Join-Path $venvDir 'Scripts\python.exe'
$versionCheck = 'import sys; sys.exit(sys.version_info < (3, 10))'
$venvCheck = 'import pathlib, sys, pip; sys.exit(sys.version_info < (3, 10) or pathlib.Path(sys.prefix).resolve() != pathlib.Path(sys.argv[1]).resolve())'
$healthy = (Test-Path -LiteralPath $venvPython -PathType Leaf) -and
    (Test-Python $venvPython @('-c', $venvCheck, $venvDir))

if ($Python -or -not $healthy) {
    $launcherArgs = @()
    if ($Python) {
        $launcher = (Get-Command $Python -CommandType Application).Source
    } elseif ((Get-Command py -CommandType Application -ErrorAction SilentlyContinue) -and
        (Test-Python 'py' @('-3', '-c', $versionCheck))) {
        $launcher = 'py'
        $launcherArgs = @('-3')
    } else {
        $launcher = 'python'
    }
    if (-not (Test-Python $launcher ($launcherArgs + @('-c', $versionCheck)))) {
        throw 'A working Python 3.10 or later is required. Install Python or run setup.ps1 -Python <path-to-python.exe>.'
    }
    if (Test-Path -LiteralPath $venvDir) {
        $backupName = '.venv.backup-' + (Get-Date -Format 'yyyyMMdd-HHmmssfff')
        Rename-Item -LiteralPath $venvDir -NewName $backupName
        Write-Host "Previous environment saved as $backupName."
    }
    & $launcher @launcherArgs -m venv $venvDir
    if ($LASTEXITCODE -ne 0) { throw 'Creating the Python environment failed.' }
}

$requirements = if ($Dev) { 'requirements-dev.lock.txt' } else { 'requirements.lock.txt' }
& $venvPython -m pip --disable-pip-version-check install -r $requirements
if ($LASTEXITCODE -ne 0) {
    throw "Installation from $requirements failed. Check the Python version and the package index output above."
}
Write-Host 'Ready. Run .\start.ps1. Installed Edge/Chrome is used; no browser profile is saved.'
