$ErrorActionPreference = "Stop"

# PowerShell alias for app.sh. Git Bash/WSL users can call ./app.sh directly.
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$shellScript = Join-Path $scriptDir "app.sh"

$candidates = @(
  "$env:ProgramFiles\Git\bin\bash.exe",
  "${env:ProgramFiles(x86)}\Git\bin\bash.exe",
  "$env:LOCALAPPDATA\Programs\Git\bin\bash.exe"
)
$bashPath = $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1

if (-not $bashPath) {
  $bashPath = Get-Command bash -CommandType Application -ErrorAction SilentlyContinue |
    Where-Object { $_.Source -notmatch '\\Windows\\(System32|WindowsApps)\\bash\.exe$' } |
    Select-Object -First 1 -ExpandProperty Source
}

if (-not $bashPath) {
  throw "Git Bash was not found. Install Git for Windows or run app.sh from Git Bash/WSL."
}

& $bashPath $shellScript @args
exit $LASTEXITCODE
