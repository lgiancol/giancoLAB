#!/bin/sh
# Start Caddy, and reload it when a preview file is added or removed.
# The loop is a child of this shell. exec keeps Caddy as PID 1.
set -u

CONFIG=/srv/preview-manager/Caddyfile
DIR=/srv/preview-manager/previews

(
  applied=""
  while true; do
    current=$(stat -c '%n %Y %s' "$DIR"/*.caddy 2>/dev/null | sort)
    if [ "$current" != "$applied" ]; then
      if caddy reload --config "$CONFIG" --adapter caddyfile; then
        applied=$current
      fi
    fi
    sleep 1
  done
) &

exec caddy run --config "$CONFIG" --adapter caddyfile
