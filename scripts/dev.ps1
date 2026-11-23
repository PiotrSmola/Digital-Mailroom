# Start the stack with the development overlay (live reload for backend and frontend).
#
#   powershell -ExecutionPolicy Bypass -File scripts\dev.ps1        foreground, Ctrl+C stops
#   powershell -ExecutionPolicy Bypass -File scripts\dev.ps1 -d     extra arguments go to 'docker compose up'
#
# No param() block on purpose: every argument (including ones like -d) is passed through.

. (Join-Path $PSScriptRoot 'lib\common.ps1')

Assert-Docker
Assert-EnvFile

Write-Info ('Panel with hot reload: http://127.0.0.1:' + (Get-EnvValue 'WEB_PORT' '8080') + '/')
& docker compose -f compose.yaml -f compose.dev.yaml up --build @args
exit $LASTEXITCODE
