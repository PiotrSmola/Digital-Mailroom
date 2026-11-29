# Diagnose the local environment:
#   - Docker and Compose versions, daemon running
#   - configured host ports free (or used by this project)
#   - LM Studio / Ollama reachable from inside a container (host.docker.internal); for
#     the selected provider: its models listed, generation speed in tokens/s (warns when
#     it is so slow that the model probably runs on the CPU)
#   - GPU name and VRAM usage, when nvidia-smi is available
# Exit code: 0 when no problems were found (warnings are fine), 1 otherwise.
#
#   powershell -ExecutionPolicy Bypass -File scripts\doctor.ps1

. (Join-Path $PSScriptRoot 'lib\common.ps1')

$script:Problems = 0
$script:Warnings = 0

function Write-Ok([string]$Message) { Write-Host "OK    $Message" }
function Write-Problem([string]$Message) {
    Write-Host "FAIL  $Message" -ForegroundColor Red
    $script:Problems++
}
function Write-Warning2([string]$Message) {
    Write-Host "WARN  $Message" -ForegroundColor Yellow
    $script:Warnings++
}
function Write-Hint([string]$Message) { Write-Host "      hint: $Message" }
function Write-Section([string]$Title) {
    Write-Host ''
    Write-Host "== $Title"
}

function Test-PortInUse([int]$Port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $attempt = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        if ($attempt.AsyncWaitHandle.WaitOne(1500, $false)) {
            $client.EndConnect($attempt)
            return $true
        }
        return $false
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

Write-Section 'Docker'
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Problem 'Docker is not installed'
    Write-Hint 'install Docker Desktop: https://docs.docker.com/get-docker/'
    Write-Host ''
    Write-Host '1 problem found.'
    exit 1
}
Write-Ok ((& docker --version) -join ' ')
$composeVersion = (& docker compose version 2> $null) -join ' '
if ($LASTEXITCODE -eq 0) {
    Write-Ok $composeVersion
} else {
    Write-Problem "Docker Compose v2 ('docker compose') is not available"
    Write-Hint 'update Docker Desktop'
}
$serverVersion = (& docker version --format '{{.Server.Version}}' 2> $null) -join ''
$daemonUp = $false
if ($LASTEXITCODE -eq 0) {
    Write-Ok "Docker daemon is running (server $serverVersion)"
    $daemonUp = $true
} else {
    Write-Problem 'Docker daemon is not running'
    Write-Hint 'start Docker Desktop'
}

Write-Section 'Configuration'
$project = Get-ProjectName
Write-Ok "Compose project: $project"
$haveEnv = Test-Path -LiteralPath $EnvPath
if ($haveEnv) {
    Write-Ok '.env exists'
} else {
    Write-Problem '.env is missing'
    Write-Hint 'run scripts\setup.ps1'
}

Write-Section 'Host ports'
$projectPorts = ''
if ($daemonUp) {
    $projectPorts = (& docker ps --filter "label=com.docker.compose.project=$project" --format '{{.Ports}}' 2> $null) -join ' '
}
foreach ($spec in @(@('WEB_PORT', '8080'), @('RABBITMQ_MANAGEMENT_PORT', '15672'), @('ACCOUNTING_PORT', '8081'))) {
    $key = $spec[0]
    $port = Get-EnvValue $key $spec[1]
    if (-not (Test-PortInUse ([int]$port))) {
        Write-Ok "$key=$port is free"
    } elseif ($projectPorts -like "*:$port->*") {
        Write-Ok "$key=$port is used by this project ($project)"
    } else {
        Write-Problem "$key=$port is used by another program"
        Write-Hint "stop that program or choose another $key in .env"
    }
}

Write-Section 'Language model (checked from inside a container)'
Write-Info ('LLM_PROVIDER=' + (Get-EnvValue 'LLM_PROVIDER' 'fake') + ' in .env')
$canProbe = $false
if ($haveEnv -and $daemonUp) {
    # Compose must be able to load the configuration first (all ${VAR:?} set).
    $configOutput = @(& docker compose config --quiet 2>&1 | ForEach-Object { "$_" })
    $configStatus = $LASTEXITCODE
    $backendImage = "$project-backend"
    if ($configStatus -ne 0) {
        $lastLine = ''
        if ($configOutput.Count -gt 0) { $lastLine = $configOutput[$configOutput.Count - 1] }
        Write-Problem "Compose cannot load the configuration: $lastLine"
        if (($configOutput -join ' ') -like '*is not set*') {
            Write-Hint 'a required secret is missing or empty in .env; run scripts\setup.ps1 (it adds missing keys) or fill in the empty value'
        } else {
            Write-Hint 'check .env and compose.yaml'
        }
    } else {
        & docker image inspect $backendImage *> $null
        if ($LASTEXITCODE -ne 0) {
            Write-Warning2 "skipped: the backend image $backendImage is not built yet"
            Write-Hint 'run scripts\setup.ps1 first (doctor does not build images)'
        } else {
            $canProbe = $true
        }
    }
} else {
    Write-Warning2 'skipped (needs .env and a running Docker daemon)'
}
if ($canProbe) {
    $probeOutput = @(& docker compose --progress quiet run --rm --no-deps -T api python -m digital_mailroom.tools.llm_probe --speed)
    $probeStatus = $LASTEXITCODE
    if ($probeOutput.Count -eq 0 -and $probeStatus -ne 0) {
        Write-Problem "could not run the probe container (exit code $probeStatus)"
        Write-Hint "see the error above; 'docker compose logs' may help"
    } else {
        foreach ($line in $probeOutput) {
            if ($line -clike 'LLM_PROVIDER=*') { continue }
            if ($line -clike 'WARN*') {
                Write-Host $line -ForegroundColor Yellow
                $script:Warnings++
            } elseif ($line -clike 'FAIL*') {
                Write-Host $line -ForegroundColor Red
            } else {
                Write-Host $line
            }
        }
        if ($probeStatus -ne 0) { $script:Problems++ }
    }
}

Write-Section 'GPU'
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    $gpuLines = @(& nvidia-smi --query-gpu=name,memory.used,memory.total --format=csv,noheader 2> $null)
    if ($LASTEXITCODE -eq 0) {
        foreach ($gpu in $gpuLines) {
            $parts = $gpu.Split(',')
            if ($parts.Count -ge 3) {
                Write-Ok ($parts[0].Trim() + ': VRAM in use ' + $parts[1].Trim() + ' of ' + $parts[2].Trim())
            }
        }
    } else {
        Write-Warning2 'nvidia-smi is installed but did not answer'
    }
} else {
    Write-Info 'nvidia-smi not found; GPU check skipped (not needed with LLM_PROVIDER=fake)'
}

Write-Host ''
Write-Host ("{0} problem(s), {1} warning(s)." -f $script:Problems, $script:Warnings)
if ($script:Problems -gt 0) { exit 1 }
exit 0
