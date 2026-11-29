# Every automated check, in one command:   powershell -File scripts/check.ps1
#
# Database and end-to-end tests need PostgreSQL:
#   $env:KT5_TEST_DATABASE_URL = "postgresql://kt5:kt5@localhost:5432/kt5"   (a migrated, disposable database)
# Without it this script FAILS, unless you pass -SkipDatabase.
# Optional: KT5_PG_BIN (folder with pg_dump/pg_restore), KT5_E2E_REDIS_URL (a real Redis for the end-to-end test).
param([switch]$SkipDatabase)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root "backend"
$frontend = Join-Path $root "frontend"
$python = Join-Path $backend ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

if (-not $env:KT5_TEST_DATABASE_URL -and -not $SkipDatabase) {
    Write-Host "KT5_TEST_DATABASE_URL is not set: most backend tests would be skipped. Set it, or pass -SkipDatabase." -ForegroundColor Red
    exit 2
}
# this script may run inside your own session: put the variables it changes back afterwards
$saved = @{ KT5_TEST_DATABASE_URL = $env:KT5_TEST_DATABASE_URL; KT5_DATABASE_URL = $env:KT5_DATABASE_URL }
function Restore-Environment {
    foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key], "Process") }
}
if ($SkipDatabase) { Remove-Item Env:KT5_TEST_DATABASE_URL -ErrorAction SilentlyContinue }

$failed = @()
function Invoke-Step([string]$name, [string]$dir, [scriptblock]$command) {
    Write-Host "`n== $name" -ForegroundColor Cyan
    Push-Location $dir
    try {
        $global:LASTEXITCODE = 0
        & $command
        if ($LASTEXITCODE -ne 0) { $script:failed += $name }
    } finally { Pop-Location }
}

Invoke-Step "backend lint" $backend { & $python -m ruff check . }
try {
    if (-not $SkipDatabase) {
        $env:KT5_DATABASE_URL = $env:KT5_TEST_DATABASE_URL -replace '^postgresql:', 'postgresql+asyncpg:'
        Invoke-Step "migrations" $backend { & $python -m alembic upgrade head }
    }
    Invoke-Step "backend tests" $backend { & $python -m pytest -q }
    Invoke-Step "frontend types" $frontend { npm run typecheck }
    Invoke-Step "frontend tests" $frontend { npm test }
    Invoke-Step "frontend build" $frontend { npm run build }
} finally {
    Restore-Environment
}

if ($failed.Count) {
    Write-Host "`nFAILED: $($failed -join ', ')" -ForegroundColor Red
    exit 1
}
$note = ""
if ($SkipDatabase) { $note = " (database and end-to-end tests SKIPPED)" }
Write-Host "`nAll checks passed$note." -ForegroundColor Green
