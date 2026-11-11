# Widow's Nest

Compose definitions live here. Application configuration lives under
`/srv/appdata/widows-nest`, and downloads/media under `/srv/storage/widows-nest`.
Keep `.env` (including the Proton VPN private key) outside version control.

## qBittorrent and VPN startup

qBittorrent shares Gluetun's network namespace and must bind torrent traffic
to `tun0`. Gluetun retains its firewall/kill switch. No qBittorrent host port
or separate Docker network is configured.

`depends_on: service_healthy` coordinates Compose startup, but Docker daemon
restart policies do not reevaluate Compose dependencies at boot. Restarting
Gluetun can also replace its namespace while a dependent container retains the
old one. A reference to the same container ID does not prove namespaces match.

The host systemd supervisor compares actual network namespace identifiers,
waits for a healthy Gluetun and `tun0`, and recreates qBittorrent when needed.
It stops qBittorrent when checks fail, and synchronizes the forwarded port and
VPN interface once the local Web API becomes ready. It checks every 5 seconds;
the firewall and torrent-interface binding provide traffic protection between
checks. This is recovery supervision, not a replacement for the VPN kill switch.

Only qBittorrent uses `restart: "no"`; its supervisor owns automatic recovery.
Gluetun and other services keep their Docker restart policies. The supervisor
does not start Gluetun if it was deliberately stopped or removed. Start it
with `docker compose up -d gluetun` when ready.

### Install, or move to another server

Prerequisites: Linux with systemd, Python 3, Docker Engine, Compose v2, and a
`docker` group. Restore `.env` and the bind-mounted application data at their
configured paths first. The installing user must have Docker access. The
saved qBittorrent configuration must bind `Session\Interface` to `tun0` (or
`lo`, used by the VPN-down hook); unbound initial configurations are refused.

```sh
docker compose up -d gluetun
sudo bash scripts/install-vpn-supervisor.sh
```

The installer derives the stack directory and account from its location and
sudo caller. It installs a root-owned copy of the Python program in
`/usr/local/libexec`, renders the checked-in unit into `/etc/systemd/system`,
disables the existing qBittorrent container's independent restart policy, and
enables/starts the supervisor. It does not restart Docker or other services.
Repeat the installer after changing the supervisor or moving this directory.
Running the installer requires a sudo password on this server.

If the supervisor has not yet been installed, qBittorrent's `restart: "no"`
means it will stay stopped after a reboot. Install the service to enable the
coordinated boot startup; editing Compose alone does not install systemd units.

### Status and maintenance

```sh
sudo systemctl status qbittorrent-vpn-supervisor
sudo journalctl -u qbittorrent-vpn-supervisor -f
python3 scripts/qbittorrent-vpn-supervisor.py --check
```

Stopping the supervisor also stops qBittorrent. For maintenance:

```sh
sudo systemctl stop qbittorrent-vpn-supervisor
# Make changes. Gluetun can be restarted/recreated while qBittorrent is stopped.
docker compose up -d gluetun
sudo systemctl start qbittorrent-vpn-supervisor
```

While supervision is active, manually stopping qBittorrent alone is temporary:
it is automatically restarted when the VPN checks pass. Stop the supervisor
first to keep torrents off. `docker compose down` is not a maintenance pause:
the supervisor may try to recreate qBittorrent until Gluetun disappears.

The service stays alive across Docker daemon restarts and resumes checks when
the daemon returns. A Docker outage can prevent it from stopping containers;
keep Gluetun's firewall and qBittorrent's VPN-only binding enabled, including
when using Docker live restore. No polling supervisor can guarantee detection
without delay or protection from an administrator changing Docker/firewall rules.

Docker control is effectively administrator-level access even though the service
runs as the installing user. It uses no additional container or published port.
Compose images must already be downloaded: recovery uses `--pull never`.

### Disable or remove

```sh
sudo systemctl disable --now qbittorrent-vpn-supervisor
```

This leaves qBittorrent stopped with `restart: "no"`. To resume manually, first
verify Gluetun is healthy, then use `docker compose up -d qbittorrent`.
Returning to Docker-managed autostart requires explicitly changing both the
Compose restart policy and the existing container's policy; doing that restores
the original startup race. Installed files can be removed after disabling the
service, followed by `sudo systemctl daemon-reload`.

### Web UI sessions

The supervisor reuses a private cookie jar in Gluetun at
`/tmp/qbittorrent-vpn-supervisor.cookies` for all its Web API requests. This
avoids creating a new session every five seconds and evicting browser sessions
under qBittorrent 5.3's concurrent-session limit. The jar is created with mode
0600 and survives supervisor restarts, but not Gluetun container replacement.
Expired/invalid cookies are refreshed through the existing localhost auth
bypass; browser authentication, session limits, and timeouts are not weakened.

### Tests

```sh
python3 -m unittest discover -s scripts -p 'test_vpn_supervisor.py' -v
docker compose config --quiet
bash -n scripts/install-vpn-supervisor.sh
```
