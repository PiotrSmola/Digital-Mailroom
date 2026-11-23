# Run the panel alone on the mock API (compose.mock.yaml): no backend, database or broker.
# Hot reload as in scripts\dev; the data comes from docs\api\fixtures and is reset on
# every page reload. Sign in as admin@wektra.example or accounting@wektra.example,
# password 'demo'.
#
#   powershell -ExecutionPolicy Bypass -File scripts\dev-panel.ps1        foreground, Ctrl+C stops
#   powershell -ExecutionPolicy Bypass -File scripts\dev-panel.ps1 -d     extra arguments go to 'docker compose up'
#
# The port is PANEL_MOCK_PORT from .env (default 8090); .env is optional here.
# No param() block on purpose: every argument (including ones like -d) is passed through.

. (Join-Path $PSScriptRoot 'lib\common.ps1')

Assert-Docker

$MockProject = (Get-ProjectName) + '-mock'
Write-Info ('Panel on the mock API: http://127.0.0.1:' + (Get-EnvValue 'PANEL_MOCK_PORT' '8090') + '/  (project ' + $MockProject + ')')
& docker compose -p $MockProject -f compose.mock.yaml up --build @args
exit $LASTEXITCODE
