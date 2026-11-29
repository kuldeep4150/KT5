# Run KT5 programs on the MT5 machine with settings from an env file.
#
#   powershell -File scripts/run-gateway.ps1                      # the price gateway, restarted if it stops
#   powershell -File scripts/run-gateway.ps1 -Module app.gateway.cli -Arguments "create-source mt5-feed-1 --cidr 127.0.0.1/32"
#   powershell -File scripts/run-gateway.ps1 -EnvFile infra\owner.env -Module alembic -Arguments "upgrade head"
#
# Only the gateway is restarted; any other module runs once. Ctrl+C stops it.
param(
    [string]$EnvFile = "infra\gateway.env",
    [string]$Module = "app.gateway",
    [string]$Arguments = "",
    [int]$RestartDelaySeconds = 5,
    [int]$MaxRestarts = 0   # 0 = keep restarting
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root "backend"
if (-not [IO.Path]::IsPathRooted($EnvFile)) { $EnvFile = Join-Path $root $EnvFile }
if (-not (Test-Path $EnvFile)) {
    Write-Host "Settings file not found: $EnvFile (copy the .example file next to it)" -ForegroundColor Red
    exit 2
}
$python = Join-Path $backend ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

# load KEY=VALUE lines; put this session's variables back afterwards
$saved = @{}
foreach ($line in Get-Content $EnvFile) {
    if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
        $key = $Matches[1]; $value = $Matches[2].Trim()
        if (-not $saved.ContainsKey($key)) { $saved[$key] = [Environment]::GetEnvironmentVariable($key, "Process") }
        if ($value -ne "") { [Environment]::SetEnvironmentVariable($key, $value, "Process") }
    }
}

$code = 0
Push-Location $backend
try {
    $argList = @("-m", $Module) + @($Arguments -split '\s+' | Where-Object { $_ })
    $restarts = 0
    while ($true) {
        $ErrorActionPreference = "Continue"   # a program writing to stderr is not a script error
        & $python @argList
        $code = $LASTEXITCODE
        $ErrorActionPreference = "Stop"
        if ($Module -ne "app.gateway") { break }
        $restarts++
        if ($MaxRestarts -gt 0 -and $restarts -gt $MaxRestarts) { break }
        Write-Host "$(Get-Date -Format o) gateway stopped (exit $code): restarting in $RestartDelaySeconds s" -ForegroundColor Yellow
        Start-Sleep -Seconds $RestartDelaySeconds
    }
} finally {
    Pop-Location
    foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key], "Process") }
}
exit $code
