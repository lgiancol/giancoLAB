# Beszel

Central hub and optional local host agent. No images pulled, containers
started, or Caddy reload performed. Runtime operation remains untested.

## Private access

Add an AdGuard DNS rewrite: `status.lucasgiancola.io` -> server LAN IP.
Caddy handles HTTPS on port 443 and proxies to `beszel:8090` over the
existing `giancolab_internal` Docker network. Neither Beszel container
publishes ports. The saved Caddy route uses `home_only` (LAN 192.168.2.0/24
and WireGuard 10.77.0.0/24) and `tls internal`. Clients must trust Caddy's
private CA. DNS alone does not enforce access restrictions; Caddy does.

## Privileges and data

Both containers run as UID/GID 1000, drop all capabilities, prevent privilege
escalation, and use read-only root filesystems with bounded temporary storage.
The hub writes only its data directory. The agent writes its state and shared
socket directory. The hub's socket directory mount is read-only.

The agent retains host networking for host network metrics and listens on a
Unix socket, without an agent TCP port. No privileged mode or host PID access
is granted. The NVIDIA-enabled local agent has utility-only GPU access for
monitoring, with `GPU_COLLECTOR=nvidia-smi`; it cannot use the video/compute
driver libraries through this grant. The hub and Pi agents have no GPU grant.
The agent mounts `/var/run/docker.sock:ro`
and has supplementary group 1001 (the host's Docker socket group) for
per-container statistics alongside host CPU, memory, disk, and network data.
The hub has no Docker socket access. The read-only mount does not restrict
Docker API operations; the agent is trusted with Docker daemon access.

An empty `/srv/storage/beszel` directory mounted read-only lets the agent
measure storage capacity without reading the rest of `/srv/storage`.

## When ready to start

1. Prepare the directories (these have not been created):

   ```sh
   sudo install -d -o 1000 -g 1000 -m 0750 /srv/appdata/beszel
   sudo install -d -o 1000 -g 1000 -m 0700 /srv/appdata/beszel/hub /srv/appdata/beszel/agent /srv/appdata/beszel/socket
   sudo install -d -o 1000 -g 1000 -m 0755 /srv/storage/beszel
   ```

   Bind directories must exist and be writable by UID 1000; Compose will
   refuse missing paths rather than auto-create root-owned directories.
2. In `/opt/stacks/beszel`, copy `.env.example` to `.env`. If selecting a
   different hostname, update both `BESZEL_APP_URL` and the Caddy route.
3. Run `docker compose up -d beszel`, then reload Caddy when ready.
4. Open `https://status.lucasgiancola.io` and create the first account.
5. Choose **Add System**. For this server, use Host / IP
   `/beszel_socket/beszel.sock`. Copy its public key and token into
   `BESZEL_AGENT_KEY` and `BESZEL_AGENT_TOKEN` in `.env`.
6. Run `docker compose --profile agent up -d`, then finish adding the system.
   Include `--profile agent` in subsequent full-stack lifecycle commands.

Add each Pi separately using the hub's generated agent installation command.
For remote agents, hub-initiated SSH works over the private network.
Agents using WebSocket through Caddy must originate from allowed subnets
and trust Caddy's CA.

Validate without starting: `docker compose --profile agent config --quiet`.

References: https://beszel.dev/guide/getting-started and
https://beszel.dev/guide/additional-disks.
