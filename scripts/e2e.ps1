# End-to-end tests in containers (compose.test.yaml, profile 'e2e'): Playwright with the
# pinned browsers against the panel on the mock API. The stack is removed afterwards.
#
#   powershell -ExecutionPolicy Bypass -File scripts\e2e.ps1                  run the tests
#   powershell -ExecutionPolicy Bypass -File scripts\e2e.ps1 -Screenshots     also save review screenshots
#                                     (login, shell, UI kit at 375 and 1280 px, light and dark)
#                                     to frontend\test-results\screenshots\
#   powershell -ExecutionPolicy Bypass -File scripts\e2e.ps1 -- <args>        extra arguments for 'playwright test'
#
# Exit code: 0 when every test passed, 1 otherwise.

. (Join-Path $PSScriptRoot 'lib\common.ps1')

Assert-Docker

$Screenshots = '0'
$PlaywrightArgs = @()
$rest = $false
foreach ($arg in $args) {
    if ($rest) { $PlaywrightArgs += $arg; continue }
    if ($arg -eq '-Screenshots' -or $arg -eq '--screenshots') { $Screenshots = '1'; continue }
    if ($arg -eq '--') { $rest = $true; continue }
    Write-Fail "Unknown option: $arg (use -Screenshots, or -- <playwright arguments>)"
    exit 1
}

$E2eProject = (Get-ProjectName) + '-e2e'
$ComposeE2e = @('compose', '-p', $E2eProject, '-f', 'compose.test.yaml', '--profile', 'e2e')
$script:ExitCode = 0

function Invoke-E2e {
    New-Item -ItemType Directory -Force -Path 'frontend\test-results' | Out-Null
    Write-Info "Building the e2e image ($E2eProject)"
    & docker @ComposeE2e build e2e
    if ($LASTEXITCODE -ne 0) {
        Write-Fail 'Building the e2e image failed'
        $script:ExitCode = 1
        return
    }
    Write-Info ''
    Write-Info 'End-to-end tests'
    $env:E2E_SCREENSHOTS = $Screenshots
    & docker @ComposeE2e run --rm e2e npx playwright test @PlaywrightArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Fail 'End-to-end tests FAILED (traces in frontend\test-results\artifacts)'
        $script:ExitCode = 1
        return
    }
    if ($Screenshots -eq '1') { Write-Info 'Screenshots: frontend\test-results\screenshots\' }
    Write-Info 'End-to-end tests passed.'
}

try {
    Invoke-E2e
} finally {
    Remove-Item Env:\E2E_SCREENSHOTS -ErrorAction SilentlyContinue
    & docker @ComposeE2e down --volumes --remove-orphans --timeout 5 *> $null
}
exit $script:ExitCode
