#!/usr/bin/env python3
"""Coordinate qBittorrent with Gluetun; Docker itself must not restart qBittorrent."""

import argparse
import configparser
import fcntl
import json
import logging
import signal
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlencode


class GuardError(RuntimeError):
    pass


class APIUnavailable(GuardError):
    pass


def healthy(container):
    state = (container or {}).get("State", {})
    return (state.get("Running", False) and not state.get("Restarting", False)
            and not state.get("Paused", False)
            and state.get("Health", {}).get("Status") == "healthy")


def running(container):
    state = (container or {}).get("State", {})
    return state.get("Running", False) or state.get("Restarting", False)


class Supervisor:
    def __init__(self, stack):
        self.stack = Path(stack).resolve()
        self.stopping = threading.Event()
        self.last_status = None
        self.api_deadline = time.monotonic() + 90

    def status(self, message):
        if message != self.last_status:
            logging.info(message)
            self.last_status = message

    def command(self, *args, timeout=20, allow_missing=False):
        try:
            result = subprocess.run(args, cwd=self.stack, capture_output=True,
                                    text=True, timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GuardError(f"{args[0]} failed or timed out") from exc
        if result.returncode and not (
                allow_missing and "No such" in result.stderr):
            # Do not log inspect/config/API output: it can contain credentials.
            raise GuardError(f"{' '.join(args[:3])} failed (exit {result.returncode})")
        return result.stdout

    def inspect(self):
        data = json.loads(self.command("docker", "inspect", "--type=container",
                                       "gluetun", "qbittorrent", allow_missing=True))
        containers = {item["Name"].lstrip("/"): item for item in data}
        return containers.get("gluetun"), containers.get("qbittorrent")

    def namespace(self, name):
        value = self.command("docker", "exec", name, "readlink", "/proc/self/ns/net").strip()
        if not value.startswith("net:["):
            raise GuardError(f"Cannot verify {name}'s network namespace")
        return value

    def validate_config(self):
        config = json.loads(self.command("docker", "compose", "config", "--format", "json"))
        services = config["services"]
        qbit = services["qbittorrent"]
        if qbit.get("network_mode") != "service:gluetun":
            raise GuardError("Compose must use network_mode: service:gluetun")
        if qbit.get("restart", "no") != "no" or qbit.get("ports"):
            raise GuardError("qBittorrent must use restart: no and publish no ports")
        if services["gluetun"].get("environment", {}).get("FIREWALL", "on") == "off":
            raise GuardError("Gluetun's firewall must remain enabled")
        mounts = [v for v in qbit.get("volumes", []) if v.get("target") == "/config"]
        if len(mounts) != 1 or mounts[0].get("type") != "bind":
            raise GuardError("A persistent /config bind mount is required")
        return Path(mounts[0]["source"]) / "qBittorrent" / "qBittorrent.conf"

    def validate_binding(self, config_path):
        config = configparser.RawConfigParser(strict=False)
        config.optionxform = str
        config.read(config_path)
        # 'lo' is Gluetun's existing fail-closed down-hook value.
        if config.get("BitTorrent", "Session\\Interface", fallback="") not in ("tun0", "lo"):
            raise GuardError("Persisted qBittorrent interface must be tun0 (or fail-closed lo)")

    def stop_qbit(self, reason):
        _, qbit = self.inspect()
        if running(qbit):
            if qbit["State"].get("Paused"):
                self.command("docker", "unpause", "qbittorrent")
            self.command("docker", "stop", "--timeout", "20", "qbittorrent", timeout=30)
        self.status(reason)

    def forwarded_port(self):
        value = self.command("docker", "exec", "gluetun", "cat", "/tmp/gluetun/forwarded_port").strip()
        if not value.isdecimal() or not 0 < int(value) <= 65535:
            raise GuardError("No valid forwarded VPN port is available")
        return int(value)

    def sync_preferences(self, port):
        base = "http://127.0.0.1:8080/api/v2/app/"
        # qBittorrent 5.3 limits concurrent sessions. Local-auth bypass still
        # creates a session, so stateless polling can evict browser logins.
        # Keep one cookie jar inside Gluetun; reuse it across requests and
        # supervisor restarts, without logging or exposing cookies as argv.
        cookie_jar = "/tmp/qbittorrent-vpn-supervisor.cookies"
        prefix = ("docker", "exec", "gluetun", "sh", "-c",
                  'umask 077; touch "$1" || exit; shift; exec wget "$@"',
                  "sh", cookie_jar, "-qO-", "--timeout=5", "--tries=1",
                  "--keep-session-cookies", "--load-cookies", cookie_jar,
                  "--save-cookies", cookie_jar)
        try:
            prefs = json.loads(self.command(*prefix, base + "preferences"))
        except (GuardError, ValueError) as exc:
            raise APIUnavailable("qBittorrent Web API is not ready") from exc
        if prefs.get("current_network_interface") not in ("tun0", "lo"):
            raise GuardError("qBittorrent runtime interface is not restricted to tun0/lo")
        desired = {"listen_port": port, "current_network_interface": "tun0",
                   "random_port": False, "upnp": False}
        if any(prefs.get(key) != value for key, value in desired.items()):
            body = urlencode({"json": json.dumps(desired)})
            self.command(*prefix, "--post-data", body, base + "setPreferences")
            verified = json.loads(self.command(*prefix, base + "preferences"))
            if any(verified.get(key) != value for key, value in desired.items()):
                raise GuardError("qBittorrent rejected its VPN binding or forwarded port")
            logging.info("Synchronized VPN interface and forwarded port %s", port)

    def reconcile(self):
        gluetun, qbit = self.inspect()
        if qbit and qbit["HostConfig"]["RestartPolicy"]["Name"] != "no":
            self.command("docker", "update", "--restart=no", "qbittorrent")
        if not healthy(gluetun):
            self.stop_qbit("Waiting for a healthy Gluetun; qBittorrent is stopped")
            return False
        vpn_ns = self.namespace("gluetun")
        self.command("docker", "exec", "gluetun", "test", "-d", "/sys/class/net/tun0")
        expected_mode = "container:" + gluetun["Id"]
        attached = (running(qbit) and not qbit["State"].get("Paused")
                    and qbit["HostConfig"]["NetworkMode"] == expected_mode
                    and self.namespace("qbittorrent") == vpn_ns)
        if not attached:
            self.stop_qbit("Attaching qBittorrent to the healthy VPN namespace")
            config_path = self.validate_config()
            self.validate_binding(config_path)
            # Require a forwarded port before starting, including after a host reboot.
            self.forwarded_port()
            current, _ = self.inspect()
            if (self.stopping.is_set() or not healthy(current)
                    or current["Id"] != gluetun["Id"]
                    or self.namespace("gluetun") != vpn_ns):
                return False
            self.command("docker", "compose", "up", "-d", "--no-deps",
                         "--force-recreate", "--pull", "never", "qbittorrent", timeout=90)
            # Never assume a successful Compose call means the namespace stayed stable.
            current, qbit = self.inspect()
            if (self.stopping.is_set() or not healthy(current)
                    or current["Id"] != gluetun["Id"] or not running(qbit)
                    or qbit["HostConfig"]["NetworkMode"] != expected_mode
                    or self.namespace("gluetun") != vpn_ns
                    or self.namespace("qbittorrent") != vpn_ns):
                self.stop_qbit("VPN changed during startup; qBittorrent stopped")
                return False
            # LSIO initialization can take a while. No preferences call until ready.
            self.status("qBittorrent reattached; waiting for its Web API")
            self.api_deadline = time.monotonic() + 90
            return False
        try:
            self.sync_preferences(self.forwarded_port())
        except APIUnavailable:
            if time.monotonic() >= self.api_deadline:
                raise
            self.status("Waiting for qBittorrent Web API initialization (up to 90 seconds)")
            return False
        self.status("VPN healthy; namespaces match; qBittorrent bound to tun0")
        return True

    def check(self):
        self.validate_binding(self.validate_config())
        gluetun, qbit = self.inspect()
        if not healthy(gluetun) or not running(qbit):
            raise GuardError("Gluetun must be healthy and qBittorrent running")
        if qbit["HostConfig"]["NetworkMode"] != "container:" + gluetun["Id"]:
            raise GuardError("qBittorrent references a different container")
        if self.namespace("gluetun") != self.namespace("qbittorrent"):
            raise GuardError("Network namespaces differ")
        self.command("docker", "exec", "gluetun", "test", "-d", "/sys/class/net/tun0")
        logging.info("Read-only check passed: VPN healthy, namespaces match, saved binding restricted")

    def run(self, interval, once=False):
        # Coordinate manual invocations and systemd; only one writer may run.
        with (self.stack / ".qbittorrent-vpn-supervisor.lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise GuardError("Another supervisor instance already holds the lock") from exc
            try:
                while not self.stopping.is_set():
                    try:
                        self.reconcile()
                    except (GuardError, ValueError, KeyError, configparser.Error, OSError) as exc:
                        self.status(f"Check failed: {exc}")
                        try:
                            self.stop_qbit("Checks failed; qBittorrent stopped pending recovery")
                        except GuardError:
                            # Docker may be down. Keep polling; do not assume containers are safe.
                            self.status("Docker unavailable; cannot inspect or stop qBittorrent yet")
                    if once:
                        return
                    self.stopping.wait(interval)
            finally:
                if not once:
                    self.stop_qbit("Supervisor stopped; qBittorrent stopped")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stack-dir", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--check", action="store_true", help="Read-only configuration and live namespace check")
    parser.add_argument("--check-config", action="store_true", help="Read-only Compose and saved interface check")
    parser.add_argument("--once", action="store_true", help="Reconcile once without shutdown cleanup")
    args = parser.parse_args()
    if args.interval < 1:
        parser.error("interval must be at least one second")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    supervisor = Supervisor(args.stack_dir)
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: supervisor.stopping.set())
    try:
        if args.check_config:
            supervisor.validate_binding(supervisor.validate_config())
            logging.info("Compose and saved VPN interface configuration are valid")
        elif args.check:
            supervisor.check()
        else:
            supervisor.run(args.interval, args.once)
    except (GuardError, ValueError, KeyError, configparser.Error, OSError) as exc:
        logging.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
