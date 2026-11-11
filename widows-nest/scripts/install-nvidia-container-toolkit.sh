#!/usr/bin/env bash
# Install/configure the runtime, without restarting Docker or any containers.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Run: sudo bash scripts/install-nvidia-container-toolkit.sh" >&2
    exit 1
fi

for executable in curl gpg nvidia-smi docker dockerd; do
    command -v "$executable" >/dev/null
done
nvidia-smi --query-gpu=name,driver_version --format=csv,noheader

work_dir=$(mktemp -d)
cleanup() {
    rm -f "$work_dir/key.asc" "$work_dir/key.gpg" "$work_dir/repo.list" "$work_dir/signed.list"
    rmdir "$work_dir"
}
trap cleanup EXIT

# NVIDIA's production repository, with a repository-specific signing key.
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey -o "$work_dir/key.asc"
gpg --batch --dearmor --output "$work_dir/key.gpg" "$work_dir/key.asc"
curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
    -o "$work_dir/repo.list"
sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
    "$work_dir/repo.list" > "$work_dir/signed.list"
install -o root -g root -m 0644 "$work_dir/key.gpg" \
    /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
install -o root -g root -m 0644 "$work_dir/signed.list" \
    /etc/apt/sources.list.d/nvidia-container-toolkit.list

apt-get update
apt-get install --no-install-recommends nvidia-container-toolkit

install -d -m 0755 /etc/docker
backup_dir=$(mktemp -d /etc/docker/before-nvidia-toolkit.XXXXXXXX)
chmod 0700 "$backup_dir"
if [[ -e /etc/docker/daemon.json ]]; then
    cp -a /etc/docker/daemon.json "$backup_dir/daemon.json"
else
    touch "$backup_dir/daemon.json-did-not-exist"
fi
echo "Docker configuration backup: $backup_dir"
nvidia-ctk runtime configure --runtime=docker
if ! dockerd --validate --config-file=/etc/docker/daemon.json; then
    if [[ -f "$backup_dir/daemon.json" ]]; then
        cp -a "$backup_dir/daemon.json" /etc/docker/daemon.json
    else
        # Restore the previous absent-file state without deleting the failed config.
        mv /etc/docker/daemon.json "$backup_dir/invalid-daemon.json"
    fi
    echo "Validation failed; previous Docker configuration restored. Docker was not restarted." >&2
    exit 1
fi
nvidia-ctk --version
echo "Toolkit installed; Docker configuration validated."
echo "Docker and all containers were left running. No restart or reboot was requested."
echo "Next: coordinate a Docker restart, verify GPU access, then enable it in Jellyfin/Beszel."
