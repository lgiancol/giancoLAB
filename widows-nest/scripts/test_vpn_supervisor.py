"""Safety and recovery tests; never contact the live Docker daemon."""
import copy
import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

spec = importlib.util.spec_from_file_location(
    "vpn_supervisor", Path(__file__).with_name("qbittorrent-vpn-supervisor.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def containers():
    return ({"Id": "vpn-current", "State": {"Running": True,
             "Health": {"Status": "healthy"}}},
            {"Id": "qbit", "State": {"Running": True}, "HostConfig": {
                "NetworkMode": "container:vpn-current", "RestartPolicy": {"Name": "no"}}})


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.guard = module.Supervisor(self.temp.name)
        self.vpn, self.qbit = containers()
        self.guard.inspect = Mock(side_effect=lambda: (self.vpn, self.qbit))
        self.guard.namespace = Mock(return_value="net:[123]")
        self.guard.command = Mock(return_value="")
        self.guard.sync_preferences = Mock()
        self.guard.forwarded_port = Mock(return_value=34407)
        self.guard.validate_config = Mock(return_value=Path(self.temp.name) / "qbit.conf")
        self.guard.validate_binding = Mock()

    def compose_calls(self):
        return [c for c in self.guard.command.call_args_list if c.args[:2] == ("docker", "compose")]

    def stopped(self):
        return any(c.args[:2] == ("docker", "stop") for c in self.guard.command.call_args_list)

    def test_healthy_matching_namespace_is_left_running(self):
        self.assertTrue(self.guard.reconcile())
        self.assertFalse(self.stopped())
        self.assertFalse(self.compose_calls())
        self.guard.sync_preferences.assert_called_once_with(34407)

    def test_unhealthy_or_starting_vpn_stops_qbit_without_starting(self):
        for health in ("unhealthy", "starting"):
            with self.subTest(health=health):
                self.vpn["State"]["Health"]["Status"] = health
                self.guard.command.reset_mock()
                self.assertFalse(self.guard.reconcile())
                self.assertTrue(self.stopped())
                self.assertFalse(self.compose_calls())

    def test_missing_vpn_stops_qbit(self):
        self.vpn = None
        self.assertFalse(self.guard.reconcile())
        self.assertTrue(self.stopped())
        self.assertFalse(self.compose_calls())

    def test_same_container_id_but_changed_namespace_recreates_qbit(self):
        self.guard.namespace.side_effect = lambda name: "net:[123]" if name == "gluetun" else "net:[old]"
        self.assertFalse(self.guard.reconcile())
        self.assertTrue(self.stopped())
        self.assertEqual(len(self.compose_calls()), 1)
        self.assertIn("--force-recreate", self.compose_calls()[0].args)
        self.assertIn("--no-deps", self.compose_calls()[0].args)

    def test_new_vpn_container_id_recreates_qbit(self):
        self.qbit["HostConfig"]["NetworkMode"] = "container:vpn-old"
        self.assertFalse(self.guard.reconcile())
        self.assertTrue(self.stopped())
        self.assertEqual(len(self.compose_calls()), 1)

    def test_stopped_qbit_starts_only_after_vpn_and_saved_binding_checks(self):
        self.qbit["State"]["Running"] = False
        self.assertFalse(self.guard.reconcile())
        self.guard.validate_binding.assert_called_once()
        self.assertEqual(len(self.compose_calls()), 1)

    def test_unsafe_saved_binding_prevents_start(self):
        self.qbit["State"]["Running"] = False
        self.guard.validate_binding.side_effect = module.GuardError("Unbound")
        with self.assertRaises(module.GuardError):
            self.guard.reconcile()
        self.assertFalse(self.compose_calls())

    def test_vpn_change_during_startup_stops_qbit(self):
        old_qbit = copy.deepcopy(self.qbit)
        old_qbit["State"]["Running"] = False
        changed_vpn = copy.deepcopy(self.vpn)
        changed_vpn["Id"] = "vpn-newer"
        self.guard.inspect.side_effect = [
            (self.vpn, old_qbit), (self.vpn, old_qbit),
            (self.vpn, old_qbit), (changed_vpn, self.qbit), (changed_vpn, self.qbit)]
        self.assertFalse(self.guard.reconcile())
        self.assertTrue(self.stopped())

    def test_qbit_crash_restart_policy_is_disabled(self):
        self.qbit["HostConfig"]["RestartPolicy"]["Name"] = "unless-stopped"
        self.guard.reconcile()
        self.guard.command.assert_any_call("docker", "update", "--restart=no", "qbittorrent")

    def test_api_startup_gets_a_bounded_grace_period(self):
        self.guard.sync_preferences.side_effect = module.APIUnavailable("Starting")
        self.assertFalse(self.guard.reconcile())
        self.assertFalse(self.stopped())
        self.guard.api_deadline = time.monotonic() - 1
        with self.assertRaises(module.APIUnavailable):
            self.guard.reconcile()

    def test_actual_saved_binding_parser_rejects_any_interface(self):
        path = Path(self.temp.name) / "qbit.conf"
        for interface in ("tun0", "lo", "", "eth0"):
            path.write_text("[BitTorrent]\nSession\\Interface=" + interface + "\n")
            if interface in ("tun0", "lo"):
                module.Supervisor.validate_binding(self.guard, path)
            else:
                with self.assertRaises(module.GuardError):
                    module.Supervisor.validate_binding(self.guard, path)

    def test_sigterm_during_recovery_does_not_start_qbit(self):
        self.qbit["State"]["Running"] = False
        self.guard.stopping.set()
        self.assertFalse(self.guard.reconcile())
        self.assertFalse(self.compose_calls())

    def test_unavailable_api_after_grace_stops_qbit(self):
        self.guard.sync_preferences.side_effect = module.APIUnavailable("Unavailable")
        self.guard.api_deadline = time.monotonic() - 1
        self.guard.run(1, once=True)
        self.assertTrue(self.stopped())

    def test_missing_forwarded_port_prevents_start(self):
        self.qbit["State"]["Running"] = False
        self.guard.forwarded_port.side_effect = module.GuardError("Missing port")
        with self.assertRaises(module.GuardError):
            self.guard.reconcile()
        self.assertFalse(self.compose_calls())

    def test_compose_network_bypass_is_rejected(self):
        self.guard.command.return_value = '{"services":{"qbittorrent":{"network_mode":"host"}}}'
        with self.assertRaisesRegex(module.GuardError, "network_mode"):
            module.Supervisor.validate_config(self.guard)

    def test_api_requests_reuse_private_cookie_jar_for_reads_and_writes(self):
        old = {"listen_port": 11111, "current_network_interface": "tun0",
               "random_port": False, "upnp": False}
        desired = dict(old, listen_port=34407)
        self.guard.command.side_effect = [json.dumps(old), "", json.dumps(desired)]
        module.Supervisor.sync_preferences(self.guard, 34407)
        calls = self.guard.command.call_args_list
        self.assertEqual(len(calls), 3)
        for call in calls:
            self.assertIn("umask 077", call.args[5])
            self.assertIn("--keep-session-cookies", call.args)
            load = call.args[call.args.index("--load-cookies") + 1]
            save = call.args[call.args.index("--save-cookies") + 1]
            self.assertEqual(load, "/tmp/qbittorrent-vpn-supervisor.cookies")
            self.assertEqual(load, save)
        self.assertIn("--post-data", calls[1].args)

    def test_matching_preferences_only_read_and_do_not_write(self):
        desired = {"listen_port": 34407, "current_network_interface": "tun0",
                   "random_port": False, "upnp": False}
        self.guard.command.return_value = json.dumps(desired)
        module.Supervisor.sync_preferences(self.guard, 34407)
        self.guard.command.assert_called_once()
        self.assertNotIn("--post-data", self.guard.command.call_args.args)


if __name__ == "__main__":
    unittest.main()
