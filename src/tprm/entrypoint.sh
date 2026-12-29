#!/bin/sh
set -eu

if [ "${HOME:-}" != "/home/session" ] || [ -L "$HOME" ] || [ ! -d "$HOME" ]; then
    echo "Expected the Foundry session directory at /home/session." >&2
    exit 1
fi
chown 10001:10001 "$HOME"
exec setpriv --reuid=10001 --regid=10001 --init-groups python /app/main.py
