# Helpers shared by the scripts/*.ps1 wrappers. Dot-source it, do not run it.
# Written for Windows PowerShell 5.1: ASCII only, no '&&', '||', '??' or ternaries.
# Every script works from the repository root, wherever it is started from.

Set-StrictMode -Version 2.0
# Native commands (docker) write progress to stderr; with 'Stop' PowerShell 5.1 would
# turn that into terminating errors. Failures are detected through $LASTEXITCODE instead.
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'

$script:RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location -LiteralPath $script:RepoRoot
# .NET file APIs resolve relative paths against the process directory, not the PS location.
[System.IO.Directory]::SetCurrentDirectory($script:RepoRoot)

$script:DefaultProjectName = 'digital-mailroom'
$script:EnvPath = Join-Path $script:RepoRoot '.env'
$script:EnvExamplePath = Join-Path $script:RepoRoot '.env.example'

function Write-Info([string]$Message) { Write-Host $Message }
function Write-Warn([string]$Message) { Write-Host "WARN  $Message" -ForegroundColor Yellow }
function Write-Fail([string]$Message) { Write-Host "ERROR $Message" -ForegroundColor Red }

# Value of KEY from .env (last occurrence wins), or Default when absent or empty.
function Get-EnvValue([string]$Key, [string]$Default = '') {
    $value = ''
    if (Test-Path -LiteralPath $script:EnvPath) {
        foreach ($line in [System.IO.File]::ReadAllLines($script:EnvPath)) {
            if ($line -match ('^\s*' + [regex]::Escape($Key) + '=(.*)$')) {
                $value = $Matches[1].Trim()
            }
        }
        $value = $value.Trim('"').Trim("'")
    }
    if ($value) { return $value }
    return $Default
}

# The Compose project name, resolved the way Compose does: environment, then .env, then
# the `name:` in compose.yaml.
function Get-ProjectName {
    if ($env:COMPOSE_PROJECT_NAME) { return $env:COMPOSE_PROJECT_NAME }
    return (Get-EnvValue 'COMPOSE_PROJECT_NAME' $script:DefaultProjectName)
}

# Exit unless the Docker CLI, the Compose plugin and a running daemon are available.
function Assert-Docker {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Fail 'Docker is not installed. Install Docker Desktop: https://docs.docker.com/get-docker/'
        exit 1
    }
    & docker compose version *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Fail "Docker Compose v2 is not available ('docker compose'). Update Docker Desktop."
        exit 1
    }
    & docker info *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Fail 'The Docker daemon is not running. Start Docker Desktop and try again.'
        exit 1
    }
}

function Assert-EnvFile {
    if (-not (Test-Path -LiteralPath $script:EnvPath)) {
        Write-Fail 'No .env file. Run scripts\setup.ps1 first.'
        exit 1
    }
}

# True when an HTTP GET to Url succeeds within two seconds.
function Test-HttpOk([string]$Url) {
    try {
        $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
        return ($response.StatusCode -ge 200 -and $response.StatusCode -lt 300)
    } catch {
        return $false
    }
}
