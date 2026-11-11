#!/usr/bin/env bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Run with sudo: sudo bash scripts/install-vpn-supervisor.sh" >&2
    exit 1
fi

stack_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
service_user=${SUDO_USER:-$(stat -c %U "$stack_dir")}
service_group=$(id -gn "$service_user")
if [[ ! $stack_dir =~ ^/[a-zA-Z0-9_./-]+$ || ! $service_user =~ ^[a-zA-Z0-9_-]+$ ]]; then
    echo "Use a stack path without spaces or systemd special characters." >&2
    exit 1
fi
command -v docker >/dev/null
command -v python3 >/dev/null
command -v systemctl >/dev/null
getent group docker >/dev/null
runuser -u "$service_user" -- docker info >/dev/null
runuser -u "$service_user" -- python3 "$stack_dir/scripts/qbittorrent-vpn-supervisor.py" \
    --stack-dir "$stack_dir" --check-config

unit_file=$(mktemp --suffix=.service)
trap 'rm -f "$unit_file"' EXIT
sed -e "s|@STACK_DIR@|$stack_dir|g" \
    -e "s|@SERVICE_USER@|$service_user|g" \
    -e "s|@SERVICE_GROUP@|$service_group|g" \
    "$stack_dir/systemd/qbittorrent-vpn-supervisor.service" > "$unit_file"

# Stop the previous copy before replacing it on upgrades.
systemctl stop qbittorrent-vpn-supervisor.service 2>/dev/null || true
install -d -m 0755 /usr/local/libexec
install -o root -g root -m 0755 "$stack_dir/scripts/qbittorrent-vpn-supervisor.py" \
    /usr/local/libexec/qbittorrent-vpn-supervisor.py
systemd-analyze verify "$unit_file"
install -o root -g root -m 0644 "$unit_file" \
    /etc/systemd/system/qbittorrent-vpn-supervisor.service
systemctl daemon-reload
# Disable Docker's independent startup before enabling the supervisor.
docker update --restart=no qbittorrent >/dev/null
systemctl enable qbittorrent-vpn-supervisor.service
systemctl start qbittorrent-vpn-supervisor.service
systemctl --no-pager --full status qbittorrent-vpn-supervisor.service
