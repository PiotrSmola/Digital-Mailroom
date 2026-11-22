#!/bin/sh
# Entrypoint of the frontend `dev` image (dev overlay and test runner).
#
# node_modules lives in /workspace/node_modules (a named volume in dev mode), outside the
# bind-mounted source in /workspace/app. A fresh volume is filled from the image. When the
# host's package-lock.json no longer matches what was installed, `npm ci` reinstalls.
set -eu

lock=/workspace/app/package-lock.json
stamp=/workspace/node_modules/.package-lock.sha256

if [ -f "$lock" ]; then
    wanted=$(sha256sum "$lock" | cut -d' ' -f1)
    installed=$(cat "$stamp" 2>/dev/null || true)
    if [ "$wanted" != "$installed" ]; then
        echo "dev-entrypoint: package-lock.json changed, running npm ci"
        cp /workspace/app/package.json /workspace/app/package-lock.json /workspace/
        (cd /workspace && npm ci)
        echo "$wanted" > "$stamp"
    fi
fi

exec "$@"
