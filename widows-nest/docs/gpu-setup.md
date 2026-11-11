# NVIDIA GPU setup

Hardware: GTX 970 (GM204/Maxwell), Ubuntu 24.04, NVIDIA 580 proprietary driver.
Driver 580 is the final branch supporting this card; do not substitute the
open kernel-module packages or a newer unsupported driver branch.

## Host runtime installation

```sh
sudo bash scripts/install-nvidia-container-toolkit.sh
```

This installs NVIDIA Container Toolkit from NVIDIA's production APT repository,
backs up `/etc/docker/daemon.json`, registers the NVIDIA runtime while preserving
existing Docker settings, and validates the configuration. It does not restart
Docker, install a new GPU driver, or change the running containers. Repeat on a
replacement host after installing a compatible NVIDIA driver.

Activating the runtime requires restarting Docker. Stop the qBittorrent supervisor
first to keep torrent startup coordinated, then restart Docker and resume the
supervisor. A Docker restart interrupts this server's containers. A host reboot
normally is not required. Verify other service health afterward.

## Application configuration

Jellyfin's Compose service now uses `runtime: nvidia`,
`NVIDIA_VISIBLE_DEVICES=all`, and the `compute,video,utility` driver capabilities.
Its saved encoding configuration enables `nvenc`, hardware H.264 decoding and
hardware encoding. Unsupported decoding options, HEVC/AV1 output, and HDR
tone-mapping remain disabled. This GM204 card does not provide HEVC 10-bit or AV1
hardware acceleration. Other input codecs can still use CPU decoding and GPU
H.264 encoding where the conversion path supports it.

Beszel's local agent in `/opt/stacks/beszel/docker-compose.yml` now uses
`henrygd/beszel-agent-nvidia`, `GPU_COLLECTOR=nvidia-smi`, and a utility-only
NVIDIA device reservation. The hub and remote Pi agents have no GPU access.
The Unix socket connection and existing network restrictions remain in place.
GPU metrics were confirmed in the hub's stored system statistics.

Apply the application configuration after the runtime is installed/activated:

```sh
docker compose up -d --no-deps jellyfin
docker compose -f /opt/stacks/beszel/docker-compose.yml --profile agent up -d --no-deps beszel-agent
```

Verification performed as Jellyfin's UID/GID 1000: NVIDIA GPU discovery, 1080p
H.264 NVENC encoding from a generated three-second sample, and CUDA/NVDEC decode
plus NVENC re-encoding of that sample. Both FFmpeg tests completed successfully.
Actual client playback should also be checked by lowering a video's playback
bitrate to force transcoding and inspecting its Jellyfin playback information.
Direct Play does not require GPU activity.

## Driver updates

The initial signed-driver installation explicitly targeted kernel
`6.8.0-147-generic`. Before adopting future kernels, install the compatible
`linux-modules-nvidia-580-generic` tracking package so signed NVIDIA modules follow
the generic kernel updates. On this host, version `6.8.0-147.147+1` is available
and matches the running kernel. Its simulated installation adds only the tracking
package, without a new kernel or removals:

```sh
sudo apt-get install linux-modules-nvidia-580-generic=6.8.0-147.147+1
```

This initial version selection does not hold/pin the package against subsequent
APT upgrades. It has been prepared/simulated but still requires the user's sudo
password to install. On another host, review the installation plan for its kernel
instead of copying this version blindly; the latest tracking package may bring
in a newer kernel. Do not assume an old kernel-specific module covers new kernels.

## Rollback

To return Jellyfin to CPU transcoding, select **None** for hardware acceleration
in Dashboard > Playback > Transcoding, and save. To remove container GPU access,
remove its `runtime` and `NVIDIA_*` environment entries from Compose and recreate
only Jellyfin. No driver removal is required for an application-only rollback.
For Beszel, restore `henrygd/beszel-agent:latest` and remove the NVIDIA runtime,
device reservation, and GPU-related environment entries, then recreate only the
agent. No GPU configuration change is needed on the Pis.

References:
- https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html
- https://docs.linuxserver.io/images/docker-jellyfin/#nvidia
- https://jellyfin.org/docs/general/post-install/transcoding/hardware-acceleration/nvidia/
- https://beszel.dev/guide/gpu
