# Run the whole quality gate in containers (compose.test.yaml):
#   backend:  ruff check, ruff format --check, mypy (src, tests, alembic), alembic upgrade + check, pytest
#   frontend: contract fixtures, codegen up to date, eslint, tsc (app, tests, node, e2e), vitest run,
#             production build without mocks
#   accounting mock: composer validate, pint --test, phpunit
# The throwaway test stack is always removed afterwards (down -v), pass or fail.
# Exit code: 0 when everything passed, 1 otherwise.
#
#   powershell -ExecutionPolicy Bypass -File scripts\check.ps1         fast: skips backend tests marked slow
#   powershell -ExecutionPolicy Bypass -File scripts\check.ps1 -All    everything; required before merging a stage

param(
    [switch]$All
)

. (Join-Path $PSScriptRoot 'lib\common.ps1')

Assert-Docker

$TestProject = (Get-ProjectName) + '-test'
$ComposeTest = @('compose', '-p', $TestProject, '-f', 'compose.test.yaml')
$script:ExitCode = 0
$BackendCheck = @('sh', 'docker/check.sh')
if ($All) { $BackendCheck += '--all' }

function Invoke-QualityGate {
    Write-Info 'Building test images'
    & docker @ComposeTest build
    if ($LASTEXITCODE -ne 0) {
        Write-Fail 'Building the test images failed'
        $script:ExitCode = 1
        return
    }

    $failures = @()
    Write-Info ''
    Write-Info 'Backend checks'
    & docker @ComposeTest run --rm tests @BackendCheck
    if ($LASTEXITCODE -ne 0) { $failures += 'backend' }

    Write-Info ''
    Write-Info 'Frontend checks'
    & docker @ComposeTest run --rm web-tests
    if ($LASTEXITCODE -ne 0) { $failures += 'frontend' }

    Write-Info ''
    Write-Info 'Accounting mock checks'
    & docker @ComposeTest run --rm php-tests
    if ($LASTEXITCODE -ne 0) { $failures += 'accounting-mock' }

    Write-Info ''
    if ($failures.Count -gt 0) {
        Write-Fail ('Quality gate FAILED: ' + ($failures -join ', '))
        $script:ExitCode = 1
        return
    }
    Write-Info 'Quality gate passed.'
}

try {
    Invoke-QualityGate
} finally {
    Write-Info ''
    Write-Info "Removing the test stack ($TestProject)"
    & docker @ComposeTest down --volumes --remove-orphans --timeout 5 *> $null
}
exit $script:ExitCode
