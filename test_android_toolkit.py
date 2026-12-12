"""Tests for android_toolkit. No phone needed — adb is faked.
Run: python3 -m unittest -v
"""

import tempfile
import unittest
from pathlib import Path

import android_toolkit as at

DEVICES_OUT = """List of devices attached
R5CR30ABCDE            device usb:1-2 product:panther model:Pixel_7 device:panther transport_id:3
emulator-5554          offline transport_id:4
"""

BATTERY_OUT = """Current Battery Service state:
  AC powered: false
  USB powered: true
  Wireless powered: false
  status: 2
  health: 2
  level: 87
  temperature: 295
  voltage: 4200
"""

DF_OUT = """Filesystem      Size Used Avail Use% Mounted on
/dev/block/dm-1 107G  64G   43G  60% /data
"""


class FakeRunner:
    """Records commands and replies from a lookup table."""

    def __init__(self, replies):
        self.replies = replies  # list of (substring, (code, out, err))
        self.calls = []

    def __call__(self, cmd, binary=False):
        self.calls.append(cmd)
        joined = " ".join(cmd)
        for needle, reply in self.replies:
            if needle in joined:
                return reply
        return (0, "", "")


def make_adb(replies, serial=None):
    return at.Adb(serial=serial, runner=FakeRunner(replies))


class ParseTests(unittest.TestCase):
    def test_parse_devices(self):
        devices = at.parse_devices(DEVICES_OUT)
        self.assertEqual(len(devices), 2)
        self.assertEqual(devices[0].serial, "R5CR30ABCDE")
        self.assertEqual(devices[0].state, "device")
        self.assertEqual(devices[0].model, "Pixel 7")
        self.assertEqual(devices[1].state, "offline")

    def test_parse_devices_empty(self):
        self.assertEqual(at.parse_devices("List of devices attached\n\n"), [])

    def test_parse_battery(self):
        battery = at.parse_battery(BATTERY_OUT)
        self.assertEqual(battery["level_percent"], 87)
        self.assertEqual(battery["temperature_c"], 29.5)
        self.assertTrue(battery["charging"])

    def test_parse_storage(self):
        storage = at.parse_storage(DF_OUT)
        self.assertEqual(storage["size"], "107G")
        self.assertEqual(storage["available"], "43G")
        self.assertIsNone(at.parse_storage("nothing here"))


class DeviceSelectionTests(unittest.TestCase):
    def test_require_device_picks_the_authorized_one(self):
        adb = make_adb([("devices -l", (0, DEVICES_OUT, ""))])
        device = adb.require_device()
        self.assertEqual(device.serial, "R5CR30ABCDE")
        self.assertEqual(adb.serial, "R5CR30ABCDE")

    def test_require_device_none_connected(self):
        adb = make_adb([("devices -l", (0, "List of devices attached\n", ""))])
        with self.assertRaises(at.AdbError):
            adb.require_device()

    def test_require_device_unauthorized(self):
        out = "List of devices attached\nABC123 unauthorized\n"
        adb = make_adb([("devices -l", (0, out, ""))])
        with self.assertRaises(at.AdbError):
            adb.require_device()


class InfoTests(unittest.TestCase):
    def test_info_assembles_fields(self):
        adb = make_adb([
            ("devices -l", (0, DEVICES_OUT, "")),
            ("getprop ro.product.model", (0, "Pixel 7\n", "")),
            ("getprop ro.product.brand", (0, "google\n", "")),
            ("getprop ro.build.version.release", (0, "14\n", "")),
            ("getprop ro.build.version.sdk", (0, "34\n", "")),
            ("dumpsys battery", (0, BATTERY_OUT, "")),
            ("df -h /data", (0, DF_OUT, "")),
        ])
        info = adb.info()
        self.assertEqual(info["model"], "Pixel 7")
        self.assertEqual(info["android"], "14")
        self.assertEqual(info["battery"]["level_percent"], 87)
        self.assertEqual(info["storage"]["available"], "43G")


class BackupTests(unittest.TestCase):
    def test_backup_skips_existing_same_size(self):
        find_out = "1000 /sdcard/DCIM/a.jpg\n2000 /sdcard/DCIM/b.jpg\n"
        adb = make_adb([
            ("devices -l", (0, DEVICES_OUT, "")),
            ("find /sdcard/DCIM", (0, find_out, "")),
            ("pull", (0, "1 file pulled", "")),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            existing = dest / "DCIM" / "a.jpg"
            existing.parent.mkdir(parents=True)
            existing.write_bytes(b"x" * 1000)  # same size -> skipped
            result = adb.backup(dest, dirs=["DCIM"])
        self.assertEqual(result["copied"], 1)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["bytes"], 2000)

    def test_backup_tolerates_missing_folder(self):
        adb = make_adb([
            ("devices -l", (0, DEVICES_OUT, "")),
            ("find /sdcard/Movies", (1, "", "find: /sdcard/Movies: No such file")),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            result = adb.backup(Path(tmp), dirs=["Movies"])
        self.assertEqual(result["copied"], 0)
        self.assertEqual(result["failed"], 0)


class ActionTests(unittest.TestCase):
    def test_screenshot_writes_png(self):
        png = b"\x89PNG\r\n\x1a\n" + b"fake"
        adb = make_adb([
            ("devices -l", (0, DEVICES_OUT, "")),
            ("exec-out screencap", (0, png, b"")),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "shot.png"
            adb.screenshot(dest)
            self.assertEqual(dest.read_bytes(), png)

    def test_screenshot_rejects_non_png(self):
        adb = make_adb([
            ("devices -l", (0, DEVICES_OUT, "")),
            ("exec-out screencap", (0, b"error", b"")),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(at.AdbError):
                adb.screenshot(Path(tmp) / "shot.png")

    def test_install_uses_replace_flag(self):
        runner = FakeRunner([
            ("devices -l", (0, DEVICES_OUT, "")),
            ("install -r", (0, "Success", "")),
        ])
        adb = at.Adb(runner=runner)
        self.assertEqual(adb.install(Path("app.apk")), "Success")
        self.assertIn("install", runner.calls[-1])
        self.assertIn("-r", runner.calls[-1])

    def test_apps_parsing(self):
        out = "package:com.example.app\npackage:org.mozilla.firefox\n"
        adb = make_adb([
            ("devices -l", (0, DEVICES_OUT, "")),
            ("pm list packages -3", (0, out, "")),
        ])
        self.assertEqual(adb.apps(), ["com.example.app", "org.mozilla.firefox"])


class FormatTests(unittest.TestCase):
    def test_human_bytes(self):
        self.assertEqual(at.human_bytes(512), "512 B")
        self.assertEqual(at.human_bytes(1536), "1.5 KB")
        self.assertEqual(at.human_bytes(5 * 1024 * 1024), "5.0 MB")


if __name__ == "__main__":
    unittest.main()
