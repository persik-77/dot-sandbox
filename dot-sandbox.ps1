# Windows launcher for Dot Sandbox 0.8.0 OS port. Compatible with PowerShell 5.1 and 7.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$cli = Join-Path $here 'windows\cli.py'
if ($args.Count -gt 0 -and $args[0] -eq 'quickstart') { $cli = Join-Path $here 'sandbox\quickstart.py' }
$python = $null
foreach ($name in @('python', 'python3')) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd) { $python = $cmd.Source; break }
}
if (-not $python) {
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) {
        & $py.Source -3 -I -B $cli @args
        exit $LASTEXITCODE
    }
    Write-Error 'Python 3.11+ is required.'
    exit 127
}
& $python -I -B $cli @args
exit $LASTEXITCODE
