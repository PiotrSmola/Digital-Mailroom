# Stop the stack and delete all its data (database, broker, documents, dev caches).
#
#   powershell -ExecutionPolicy Bypass -File scripts\reset.ps1           asks for confirmation
#   powershell -ExecutionPolicy Bypass -File scripts\reset.ps1 -Force    no question (alias -y)
#
# .env is kept; run scripts\setup.ps1 to start again with an empty database.
param(
    [Alias('y', 'Yes')]
    [switch]$Force
)

. (Join-Path $PSScriptRoot 'lib\common.ps1')

Assert-Docker

$project = Get-ProjectName
if (-not $Force) {
    Write-Info "This stops '$project' and permanently deletes its volumes (database, broker, documents)."
    $answer = Read-Host "Type 'yes' to continue"
    if ($answer -ne 'yes') {
        Write-Info 'Aborted; nothing was changed.'
        exit 1
    }
}

# 'down' needs the variables that compose.yaml requires; without a .env (already deleted)
# use placeholders, they are not used for anything when removing containers.
if (-not (Test-Path -LiteralPath $EnvPath)) {
    foreach ($key in @('POSTGRES_PASSWORD', 'RABBITMQ_PASSWORD', 'JWT_SECRET', 'WEBHOOK_HMAC_SECRET', 'DEMO_USER_PASSWORD')) {
        Set-Item -Path "Env:$key" -Value 'unused-during-reset'
    }
}

# Include the dev overlay and every profile, so their containers and volumes go too.
& docker compose -f compose.yaml -f compose.dev.yaml --profile '*' down --volumes --remove-orphans
if ($LASTEXITCODE -ne 0) {
    Write-Fail 'docker compose down failed.'
    exit $LASTEXITCODE
}
Write-Info 'Reset complete. Run scripts\setup.ps1 to start again.'
exit 0
