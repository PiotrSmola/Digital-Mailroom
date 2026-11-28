# First-time setup and (re)start of the production-like stack.
#
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
#
# 1. checks that Docker and Docker Compose are available and the daemon runs,
# 2. creates .env from .env.example with random secrets (or appends missing keys only),
# 3. looks for LM Studio / Ollama on this machine and suggests an LLM_PROVIDER,
# 4. builds the images, starts the stack and waits until every service is healthy,
# 5. prints the URLs and the demo logins.

. (Join-Path $PSScriptRoot 'lib\common.ps1')

$SecretKeys = $RequiredSecretKeys
# Set by Show-LlmSuggestion: true when the server answers on this machine.
$script:HostLmStudio = $false
$script:HostOllama = $false
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Get-SecretLength([string]$Key) {
    switch ($Key) {
        'JWT_SECRET' { return 64 }
        'WEBHOOK_HMAC_SECRET' { return 64 }
        'DEMO_USER_PASSWORD' { return 16 }
        default { return 32 }
    }
}

# Random alphanumeric string from the OS CSPRNG (rejection sampling keeps it uniform).
function New-RandomSecret([int]$Length) {
    $alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789'
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $buffer = New-Object byte[] 64
    $builder = New-Object System.Text.StringBuilder
    try {
        while ($builder.Length -lt $Length) {
            $rng.GetBytes($buffer)
            foreach ($byte in $buffer) {
                if ($byte -lt 248 -and $builder.Length -lt $Length) {
                    [void]$builder.Append($alphabet[$byte % 62])
                }
            }
        }
    } finally {
        $rng.Dispose()
    }
    return $builder.ToString()
}

# KEY=VALUE line for .env, with a generated value when it is an empty secret.
function Format-EnvLine([string]$Line) {
    $index = $Line.IndexOf('=')
    $key = $Line.Substring(0, $index)
    $value = $Line.Substring($index + 1)
    if (($SecretKeys -ccontains $key) -and ($value -eq '')) {
        $value = New-RandomSecret (Get-SecretLength $key)
    }
    return "$key=$value"
}

function Initialize-EnvFile {
    $exampleLines = [System.IO.File]::ReadAllLines($EnvExamplePath)

    if (-not (Test-Path -LiteralPath $EnvPath)) {
        Write-Info 'Creating .env from .env.example with random secrets'
        $output = New-Object System.Collections.Generic.List[string]
        foreach ($line in $exampleLines) {
            if ($line -cmatch '^[A-Z0-9_]+=') {
                $output.Add((Format-EnvLine $line))
            } else {
                $output.Add($line)
            }
        }
        $content = ($output -join "`n") + "`n"
        [System.IO.File]::WriteAllText($EnvPath, $content, $Utf8NoBom)
        return
    }

    Write-Info 'Keeping the existing .env (values are never overwritten)'
    $existing = [System.IO.File]::ReadAllText($EnvPath)

    $additions = New-Object System.Collections.Generic.List[string]
    foreach ($line in $exampleLines) {
        if ($line -cmatch '^([A-Z0-9_]+)=') {
            $key = $Matches[1]
            if (-not (Test-EnvKey $key)) {
                $additions.Add((Format-EnvLine $line))
                Write-Info "  added missing key $key"
            }
        }
    }
    if ($additions.Count -gt 0) {
        $prefix = ''
        if ($existing.Length -gt 0 -and -not $existing.EndsWith("`n")) { $prefix = "`n" }
        $header = '# Added by scripts/setup on ' + (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd')
        $text = $prefix + "`n" + $header + "`n" + ($additions -join "`n") + "`n"
        [System.IO.File]::AppendAllText($EnvPath, $text, $Utf8NoBom)
    }
    foreach ($key in $SecretKeys) {
        if (-not (Get-EnvValue $key)) {
            Write-Warn "$key is empty in .env; Compose will refuse to start. Set a value or delete the line and re-run setup."
        }
    }
}

function Show-LlmSuggestion {
    $current = Get-EnvValue 'LLM_PROVIDER' 'fake'
    Write-Info ''
    Write-Info 'Looking for a local language model on this machine'
    $lmstudio = Test-HttpOk 'http://127.0.0.1:1234/v1/models'
    $ollama = Test-HttpOk 'http://127.0.0.1:11434/v1/models'
    $script:HostLmStudio = $lmstudio
    $script:HostOllama = $ollama
    if ($lmstudio) {
        Write-Info '  LM Studio: found at http://127.0.0.1:1234'
    } else {
        Write-Info '  LM Studio: not running (no answer on http://127.0.0.1:1234)'
    }
    if ($ollama) {
        Write-Info '  Ollama:    found at http://127.0.0.1:11434'
    } else {
        Write-Info '  Ollama:    not running (no answer on http://127.0.0.1:11434)'
    }

    $suggestion = 'fake'
    if ($lmstudio) {
        $suggestion = 'lmstudio'
    } elseif ($ollama) {
        $suggestion = 'ollama'
    }
    Write-Info "  LLM_PROVIDER in .env is '$current'."
    if ($suggestion -ne $current) {
        Write-Info "  Suggestion: set LLM_PROVIDER=$suggestion in .env (setup does not change it)."
    }
}

function Start-Stack {
    Write-Info ''
    Write-Info 'Building images (the first run downloads base images and takes a few minutes)'
    & docker compose build
    if ($LASTEXITCODE -ne 0) {
        Write-Fail 'Building the images failed.'
        exit 1
    }
    Write-Info ''
    Write-Info 'Starting the stack and waiting until every service is healthy'
    & docker compose up --detach --wait --wait-timeout 300
    if ($LASTEXITCODE -ne 0) {
        Write-Fail 'The stack did not become healthy. Current state:'
        & docker compose ps --all
        Write-Fail 'Inspect the logs with: docker compose logs <service>'
        exit 1
    }
}

# A model server that answers on this machine may still be unreachable from containers
# (LM Studio without "Serve on Local Network", Ollama bound to 127.0.0.1). Check from
# inside the api container and print the hint when that is the case.
function Test-ContainerReach {
    $probeArgs = @()
    if ($script:HostLmStudio) { $probeArgs += @('--only', 'lmstudio') }
    if ($script:HostOllama) { $probeArgs += @('--only', 'ollama') }
    if ($probeArgs.Count -eq 0) { return }

    Write-Info ''
    Write-Info 'Checking that the containers can reach the model server(s) found on this machine'
    $output = @(& docker compose exec -T api python -m digital_mailroom.tools.llm_probe @probeArgs)
    $unreachable = $false
    foreach ($line in $output) {
        if ($line -clike 'LLM_PROVIDER=*') { continue }
        Write-Host $line
        if ($line -clike 'WARN*' -or $line -clike 'FAIL*') { $unreachable = $true }
    }
    if ($unreachable) {
        Write-Warn 'A model server runs on this machine but the containers cannot reach it; see the hint above.'
    }
}

function Show-Summary {
    $webPort = Get-EnvValue 'WEB_PORT' '8080'
    $rabbitPort = Get-EnvValue 'RABBITMQ_MANAGEMENT_PORT' '15672'
    $accountingPort = Get-EnvValue 'ACCOUNTING_PORT' '8081'
    $rabbitUser = Get-EnvValue 'RABBITMQ_USER' 'mailroom'
    $demoPassword = Get-EnvValue 'DEMO_USER_PASSWORD'

    Write-Info ''
    & docker compose ps --all --format 'table {{.Service}}\t{{.Status}}\t{{.Ports}}'
    Write-Info ''
    Write-Info 'Digital Mailroom is running.'
    Write-Info "  Panel:        http://127.0.0.1:$webPort/"
    Write-Info "  API docs:     http://127.0.0.1:$webPort/docs"
    Write-Info "  Health:       http://127.0.0.1:$webPort/health"
    Write-Info "  RabbitMQ UI:  http://127.0.0.1:$rabbitPort/  (user '$rabbitUser', password: RABBITMQ_PASSWORD in .env)"
    Write-Info "  Accounting:   http://127.0.0.1:$accountingPort/  (invoices received over the webhook)"
    Write-Info ''
    Write-Info "Demo logins (password for all: $demoPassword; the sign-in screen arrives in a later stage):"
    & docker compose exec -T api python -m digital_mailroom.tools.seed --list
    Write-Info ''
    Write-Info "Stop with 'docker compose down'; remove all data with scripts\reset.ps1."
}

Assert-Docker
Initialize-EnvFile
Show-LlmSuggestion
Start-Stack
Test-ContainerReach
Show-Summary
exit 0
