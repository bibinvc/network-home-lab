"""Offline tests. All mounts, disks and Windows mappings are synthetic."""
import http.client
from http.server import HTTPServer
import io
import json
import shutil
import stat
import subprocess
import threading
import unittest
from unittest.mock import Mock, patch

import collect_linux
import storage_check as check


def example():
    return check.read_json(check.BASE / "example.json")


class Comparison(unittest.TestCase):
    def setUp(self):
        self.payload = example()
        self.linux, self.windows = self.payload["observed"]
        self.nfs, self.smb, self.disk = self.linux["mounts"]

    def test_example_normalizes_unc_cifs_and_drive_letters(self):
        self.nfs["source"] = "FILES.LAB:/research"
        result = check.compare(self.payload)
        self.assertTrue(result["ok"])
        self.assertEqual(result["counts"], {"match": 3, "mapping_only": 1})

    def test_unknown_windows_access_requires_review_when_rw_expected(self):
        self.payload["plan"][1]["mounts"][0]["mode"] = "rw"
        result = check.compare(self.payload)
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"]["review_access"], 1)

    def test_wrong_lun_and_case_sensitive_nfs_export(self):
        self.disk["source"] = "iqn.2026-01.test.example:lab/lun/2"
        self.nfs["source"] = "files.lab:/Research"
        self.smb["mode"] = "ro"
        result = check.compare(self.payload)
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"], {"wrong_source": 2, "wrong_mode": 1, "mapping_only": 1})

    def test_missing_mount_differs_from_absent_snapshot(self):
        self.payload["observed"].remove(self.windows)
        self.nfs["mount"] = "/another"
        result = check.compare(self.payload)
        self.assertEqual(result["counts"], {"missing": 1, "no_snapshot": 1, "unplanned": 1, "match": 2})

    def test_duplicate_drive_after_normalization(self):
        mappings = self.windows["mounts"]
        mappings.append(dict(mappings[0], mount="R:"))
        with self.assertRaises(ValueError):
            check.compare(self.payload)

    def test_invalid_or_unnecessary_fields(self):
        for update in ({"mode": "any"}, {"mount": "/../data"}, {"source": "user@files:/x"},
                       {"protocol": "other"}, {"extra": "irrelevant"}, {"source": None}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                data = example()
                data["observed"][0]["mounts"][0].update(update)
                check.compare(data)


class Collectors(unittest.TestCase):
    def test_bracketed_ipv6_nfs_survives_comparison(self):
        data = example()
        data["plan"][0]["mounts"][0]["source"] = "[2001:db8::1]:/Research"
        line = "1 0 0:1 / /data ro - nfs4 [2001:DB8::1]:/Research rw"
        observed, = collect_linux.parse_mountinfo([line], {})
        data["observed"][0]["mounts"][0] = observed
        self.assertTrue(check.compare(data)["ok"])

    def test_linux_mount_types_and_access(self):
        lines = [
            r"1 0 0:1 / /my\040data rw - nfs4 files.lab:/research ro,relatime",
            "2 0 0:2 / /team rw - cifs //files.lab/team rw,username=ignored",
            "3 0 8:16 / /scratch rw - ext4 /dev/sdb rw",
            "4 0 8:17 / /local rw - ext4 /dev/sdb1 rw",
            "5 0 0:2 /sub /bind rw - cifs //files.lab/team rw",
            "6 0 0:3 / /bad rw - cifs //user@files.lab/team rw",
            "malformed line",
        ]
        lun = "iqn.2026-01.test.example:lab/lun/0"
        self.assertEqual(collect_linux.parse_mountinfo(lines, {"8:16": lun}), [
            dict(mount="/my data", source="files.lab:/research", protocol="nfs", mode="ro"),
            dict(mount="/scratch", source=lun, protocol="iscsi", mode="rw"),
            dict(mount="/team", source="//files.lab/team", protocol="smb", mode="rw"),
        ])

    def test_ambiguous_device_identity_is_omitted(self):
        directory = Mock()
        links = []
        for lun in [0, 1]:
            link = Mock()
            link.name = f"ip-lab-iscsi-iqn.2026-01.test.example:lab-lun-{lun}-part1"
            link.stat.return_value = Mock(st_mode=stat.S_IFBLK, st_rdev=17)
            links.append(link)
        with patch.object(collect_linux.os, "major", return_value=8, create=True), \
                patch.object(collect_linux.os, "minor", return_value=17, create=True):
            directory.iterdir.return_value = links[:1]
            self.assertEqual(collect_linux.iscsi_devices(directory),
                             {"8:17": "iqn.2026-01.test.example:lab/lun/0"})
            directory.iterdir.return_value = links
            self.assertEqual(collect_linux.iscsi_devices(directory), {})

    @unittest.skipUnless(shutil.which("pwsh"), "PowerShell 7 unavailable")
    def test_windows_only_connected_plain_drive_shares(self):
        script = r"""
        $ErrorActionPreference = 'Stop'
        function Get-SmbMapping {
            [pscustomobject]@{Status='OK'; LocalPath='r:'; RemotePath='\\files.lab\team'}
            [pscustomobject]@{Status='Offline'; LocalPath='S:'; RemotePath='\\files.lab\team'}
            [pscustomobject]@{Status='OK'; LocalPath='T:'; RemotePath='\\files.lab\team\sub'}
            [pscustomobject]@{Status='OK'; LocalPath='U:'; RemotePath='\\user@files.lab\team'}
        }
        & ./collect_windows.ps1 -AliasName lab-windows
        """
        process = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", script],
                                 cwd=check.BASE, capture_output=True, text=True, timeout=15)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(json.loads(process.stdout), {
            "host": "lab-windows", "os": "windows",
            "mounts": [dict(mount="R:", source="//files.lab/team", protocol="smb", mode="unknown")],
        })


class Interfaces(unittest.TestCase):
    def test_cli_exit_codes(self):
        drift = example()
        drift["observed"][0]["mounts"] = []
        for data, code in [(example(), 0), (drift, 1), ({}, 2)]:
            with self.subTest(code=code), patch.object(check, "read_json", return_value=data), \
                    patch("sys.argv", ["storage_check.py"]), patch("sys.stdout", io.StringIO()), \
                    patch("sys.stderr", io.StringIO()):
                self.assertEqual(check.main(), code)

    def test_loopback_endpoint(self):
        with HTTPServer(("127.0.0.1", 0), check.Handler) as server:
            worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            worker.start()
            try:
                for body, status in [(json.dumps(example()), 200), ("{", 400), ("{}", 400)]:
                    client = http.client.HTTPConnection(*server.server_address, timeout=5)
                    try:
                        client.request("POST", "/check", body, {"Content-Type": "application/json"})
                        response = client.getresponse()
                        self.assertEqual(response.status, status)
                        result = json.loads(response.read())
                        if status == 200:
                            self.assertEqual(result, check.compare(example()))
                        else:
                            self.assertIn("error", result)
                    finally:
                        client.close()
            finally:
                server.shutdown()
                worker.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
