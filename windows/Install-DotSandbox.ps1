# One-command Windows installer. PowerShell 5.1 and 7.
# Does not enable Windows features, reboot, register scheduled tasks, or sign in.
[CmdletBinding()]
param(
    [switch]$Yes,
    [switch]$Resume,
    [switch]$PreflightOnly,
    [string]$Client = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = Split-Path -Parent $here
$cli = Join-Path $here 'cli.py'
$requirements = Join-Path $repo 'provider061\runtime.lock'

function Find-Python {
    foreach ($name in @('python', 'python3')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) { return $py.Source }
    return $null
}

function Get-Root {
    if ($env:DOT_WIN_ROOT) { return $env:DOT_WIN_ROOT }
    $base = $env:LOCALAPPDATA
    if (-not $base) { $base = Join-Path $env:USERPROFILE 'AppData\Local' }
    return (Join-Path $base 'DotSandbox')
}

$python = Find-Python
if (-not $python) { throw 'Python 3.11+ is required.' }

if ($PreflightOnly) {
    & $python -I -B $cli preflight
    exit $LASTEXITCODE
}

$root = Get-Root
Write-Output "Private state: $root"

if (-not $Yes) {
    $answer = Read-Host 'Consent to a local Provider, private state, and optional WSL later? [y/N]'
    if ($answer -notin @('y', 'Y', 'yes', 'YES')) {
        Write-Output 'Setup cancelled before consent. No login was attempted.'
        exit 2
    }
}

if (-not $Client) {
    if ($Yes) {
        $Client = 'Skip'
    } else {
        Write-Output 'Client: 1 Hermes  2 OpenCode  3 OpenClaw  4 Continue  5 Cline  S Skip'
        $picked = Read-Host 'Choose a client or Skip [S]'
        if (-not $picked) { $picked = 'S' }
        $map = @{ '1' = 'hermes'; '2' = 'opencode'; '3' = 'openclaw'; '4' = 'continue'; '5' = 'cline'; 'S' = 'Skip' }
        if (-not $map.ContainsKey($picked)) { throw "Unknown client choice: $picked" }
        $Client = $map[$picked]
    }
}

& $python -I -B $cli init-root --consent
if ($LASTEXITCODE -ne 0) { throw 'Refusing unverified installation root' }
$venv = Join-Path $root 'venv'
$venvPython = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path $venvPython)) {
    Write-Output 'Creating a private virtual environment.'
    & $python -I -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'venv creation failed' }
}
Write-Output 'Installing pinned Provider dependencies into the private environment.'
& $venvPython -I -m pip --isolated install --only-binary=:all: --disable-pip-version-check --require-hashes -r $requirements
if ($LASTEXITCODE -ne 0) { throw 'dependency install failed' }

$chrome = $env:DOT_WIN_CHROME
$installedChrome = @(
    (Join-Path ${env:ProgramFiles} 'Google\Chrome\Application\chrome.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Google\Chrome\Application\chrome.exe'),
    (Join-Path $env:LOCALAPPDATA 'Google\Chrome\Application\chrome.exe')
) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $chrome -and $installedChrome) { $chrome = $installedChrome }
if (-not $chrome) {
    Write-Output 'Google Chrome was not found.'
    $fetch = $Yes
    if (-not $Yes) {
        $ask = Read-Host 'Download Chrome for Testing into the private state folder? [Y/n]'
        $fetch = [string]::IsNullOrWhiteSpace($ask) -or $ask.Trim() -in @('y', 'Y', 'yes', 'YES')
    }
    if (-not $fetch) { throw 'Chrome is required. Setup stopped before login.' }
}

$launcher = Join-Path $root 'dot-sandbox.cmd'
$launcherText = @"
@echo off
setlocal
"$venvPython" -I -B "$cli" %*
"@
[System.IO.File]::WriteAllText($launcher, $launcherText)

$setupArgs = @('-I', '-B', $cli, 'setup', '--yes')
if ($Resume) { $setupArgs += '--resume' }
Write-Output 'Starting setup. Sign in yourself if a browser window asks. This installer does not enter an account.'
& $venvPython @setupArgs
$setupCode = $LASTEXITCODE

if ($setupCode -eq 0 -and $Client -and $Client -ne 'Skip') {
    & $venvPython -I -B $cli clients $Client | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Client config creation failed' }
    Write-Output "Disposable client files written for the selected clients. Real profiles were not edited."
} else {
    Write-Output 'Client selection skipped.'
}

Write-Output "Launcher: $launcher"
if ($setupCode -eq 3) {
    Write-Output 'Login prompt was shown and sign-in was not completed. Cancel leaves no successful login.'
    exit 3
}
exit $setupCode
