import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("install_source", Path(__file__).with_name("install-source.py"))
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallerTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        self.base = home / "Library/Application Support/TaskIsland"
        for mock in (patch.object(installer, "BASE", self.base),
                     patch.object(Path, "home", return_value=home),
                     patch.object(installer, "TS", None),
                     patch.object(installer.subprocess, "run", side_effect=self.launchctl)):
            mock.start()
            self.addCleanup(mock.stop)

    def launchctl(self, command, **options):
        self.assertEqual(command[0], "launchctl")
        return subprocess.CompletedProcess(command, int(command[1] == "print"), b"", b"")

    def install(self, *args):
        with patch.object(sys, "argv", ["install-source.py", *args]):
            installer.main()
        return json.loads((self.base / "bridge.json").read_text())

    def test_local_install_and_update(self):
        fresh = self.install("--port", "51001")
        self.assertEqual(set(fresh), {"tokens", "port"})
        self.assertEqual(set(fresh["tokens"]), {"local"})
        self.assertEqual(fresh, self.install())
        client = json.loads((self.base / "connection.json").read_text())
        self.assertEqual(client, {"url": "http://127.0.0.1:51001/v1/state", "token": fresh["tokens"]["local"]})
        self.assertEqual((self.base / "bridge.json").stat().st_mode & 0o777, 0o600)

    def test_upgrade_preserves_existing_receiver(self):
        self.install()
        # Documentation-only tailnet endpoints inside the range used by Tailscale.
        whois = json.dumps({"Node": {"StableID": "fixture-peer"}}).encode()
        with patch.object(installer, "TS", "tailscale"), patch.object(
                installer.subprocess, "check_output", side_effect=[whois, "100.64.0.1\n"]):
            paired = self.install("--air-ip", "100.64.0.2")
        self.assertEqual(paired["airNodeID"], "fixture-peer")
        self.assertEqual(set(paired["tokens"]), {"local", "air"})
        self.assertEqual(self.install(), paired)
