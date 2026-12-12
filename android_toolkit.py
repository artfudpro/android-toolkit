#!/usr/bin/env python3
"""android-toolkit — a friendly Python CLI for your own Android phone.

Wraps `adb` (Android Debug Bridge) with the commands you actually use:
device info, photo/file backup, screenshots, screen recording, APK
install, app listing, logcat, and screen mirroring via scrcpy.

Works with a phone you own, with USB debugging enabled and this
computer authorized on the device. Standard library only.

Examples:
    python3 android_toolkit.py devices
    python3 android_toolkit.py info
    python3 android_toolkit.py backup ~/phone-backup
    python3 android_toolkit.py screenshot shot.png
    python3 android_toolkit.py install app.apk
    python3 android_toolkit.py mirror
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# Folders backed up by default, relative to /sdcard on the device.
DEFAULT_BACKUP_DIRS = ["DCIM", "Pictures", "Movies", "Download", "Documents"]


class AdbError(RuntimeError):
    pass


@dataclass
class Device:
    serial: str
    state: str  # device | unauthorized | offline | ...
    model: str = ""
    product: str = ""


def parse_devices(output: str) -> list[Device]:
    """Parse `adb devices -l` output."""
    devices = []
    for line in output.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        props = dict(p.split(":", 1) for p in parts[2:] if ":" in p)
        devices.append(Device(
            serial=serial,
            state=state,
            model=props.get("model", "").replace("_", " "),
            product=props.get("product", ""),
        ))
    return devices


def parse_battery(output: str) -> dict:
    """Parse the interesting fields out of `dumpsys battery`."""
    fields = {}
    for line in output.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key in ("level", "status", "health", "temperature", "voltage",
                   "AC powered", "USB powered", "Wireless powered"):
            fields[key] = value
    level = fields.get("level", "?")
    temp = fields.get("temperature")
    return {
        "level_percent": int(level) if level.isdigit() else None,
        "temperature_c": round(int(temp) / 10, 1) if temp and temp.lstrip("-").isdigit() else None,
        "charging": any(fields.get(k) == "true"
                        for k in ("AC powered", "USB powered", "Wireless powered")),
        "status_code": fields.get("status"),
    }


def parse_storage(output: str) -> dict | None:
    """Parse the /data line of `df -h /data` (or plain `df`)."""
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 6 and parts[-1] in ("/data", "/storage/emulated/0"):
            return {
                "size": parts[1],
                "used": parts[2],
                "available": parts[3],
                "use_percent": parts[4],
            }
    return None


class Adb:
    """Thin wrapper around the adb binary. `runner` is injectable for tests."""

    def __init__(self, serial: str | None = None, runner=None):
        self.serial = serial
        self._runner = runner or self._subprocess_runner

    @staticmethod
    def _subprocess_runner(cmd: list[str], binary: bool = False):
        result = subprocess.run(cmd, capture_output=True)
        if binary:
            return result.returncode, result.stdout, result.stderr
        return (result.returncode,
                result.stdout.decode("utf-8", "replace"),
                result.stderr.decode("utf-8", "replace"))

    def _cmd(self, *args: str) -> list[str]:
        cmd = ["adb"]
        if self.serial:
            cmd += ["-s", self.serial]
        return cmd + list(args)

    def run(self, *args: str) -> str:
        code, out, err = self._runner(self._cmd(*args))
        if code != 0:
            raise AdbError(err.strip() or out.strip() or f"adb {' '.join(args)} failed")
        return out

    def run_binary(self, *args: str) -> bytes:
        code, out, err = self._runner(self._cmd(*args), binary=True)
        if code != 0:
            raise AdbError(err.decode("utf-8", "replace").strip()
                           or f"adb {' '.join(args)} failed")
        return out

    # -- device queries ----------------------------------------------------
    def devices(self) -> list[Device]:
        return parse_devices(self.run("devices", "-l"))

    def require_device(self) -> Device:
        devices = [d for d in self.devices() if d.state == "device"]
        if self.serial:
            match = [d for d in devices if d.serial == self.serial]
            if not match:
                raise AdbError(f"Device {self.serial} is not connected/authorized.")
            return match[0]
        if not devices:
            raise AdbError(
                "No authorized device found. Connect your phone by USB, "
                "enable USB debugging, and tap Allow on the phone.")
        if len(devices) > 1:
            names = ", ".join(d.serial for d in devices)
            raise AdbError(f"Multiple devices connected ({names}). Pick one with --serial.")
        self.serial = devices[0].serial
        return devices[0]

    def prop(self, name: str) -> str:
        return self.run("shell", "getprop", name).strip()

    def info(self) -> dict:
        device = self.require_device()
        battery = parse_battery(self.run("shell", "dumpsys", "battery"))
        storage = parse_storage(self.run("shell", "df", "-h", "/data"))
        return {
            "serial": device.serial,
            "model": self.prop("ro.product.model"),
            "brand": self.prop("ro.product.brand"),
            "android": self.prop("ro.build.version.release"),
            "sdk": self.prop("ro.build.version.sdk"),
            "battery": battery,
            "storage": storage,
        }

    # -- file transfer ------------------------------------------------------
    def list_remote_files(self, remote_dir: str) -> list[tuple[str, int]]:
        """Return [(path, size)] for files under /sdcard/<remote_dir>."""
        out = self.run("shell", "find", f"/sdcard/{remote_dir}",
                       "-type", "f", "-exec", "stat", "-c", "%s %n", "{}", "+")
        files = []
        for line in out.splitlines():
            match = re.match(r"(\d+)\s+(.+)", line.strip())
            if match:
                files.append((match.group(2), int(match.group(1))))
        return files

    def backup(self, dest: Path, dirs: list[str] | None = None) -> dict:
        """Pull media/document folders, skipping files already backed up."""
        self.require_device()
        copied = skipped = failed = 0
        total_bytes = 0
        for folder in dirs or DEFAULT_BACKUP_DIRS:
            try:
                files = self.list_remote_files(folder)
            except AdbError:
                continue  # folder may not exist on this device
            for remote, size in files:
                rel = Path(remote).relative_to("/sdcard")
                local = dest / rel
                if local.exists() and local.stat().st_size == size:
                    skipped += 1
                    continue
                local.parent.mkdir(parents=True, exist_ok=True)
                try:
                    self.run("pull", remote, str(local))
                    copied += 1
                    total_bytes += size
                except AdbError:
                    failed += 1
        return {"copied": copied, "skipped": skipped, "failed": failed,
                "bytes": total_bytes}

    def screenshot(self, dest: Path) -> Path:
        self.require_device()
        png = self.run_binary("exec-out", "screencap", "-p")
        if not png.startswith(b"\x89PNG"):
            raise AdbError("Screenshot did not return a PNG image.")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(png)
        return dest

    def record(self, dest: Path, seconds: int = 30) -> Path:
        self.require_device()
        remote = "/sdcard/android-toolkit-recording.mp4"
        self.run("shell", "screenrecord", "--time-limit", str(seconds), remote)
        dest.parent.mkdir(parents=True, exist_ok=True)
        self.run("pull", remote, str(dest))
        self.run("shell", "rm", remote)
        return dest

    def install(self, apk: Path) -> str:
        self.require_device()
        return self.run("install", "-r", str(apk)).strip()

    def apps(self, third_party_only: bool = True) -> list[str]:
        self.require_device()
        args = ["shell", "pm", "list", "packages"]
        if third_party_only:
            args.append("-3")
        out = self.run(*args)
        return sorted(line.removeprefix("package:").strip()
                      for line in out.splitlines() if line.startswith("package:"))


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def human_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def cmd_devices(adb: Adb, args) -> int:
    devices = adb.devices()
    if not devices:
        print("No devices. Connect your phone by USB with USB debugging on.")
        return 0
    for d in devices:
        label = d.model or d.product or "unknown"
        print(f"{d.serial:<24} {d.state:<14} {label}")
        if d.state == "unauthorized":
            print("  -> Unlock the phone and tap Allow for USB debugging.")
    return 0


def cmd_info(adb: Adb, args) -> int:
    info = adb.info()
    battery = info["battery"]
    print(f"Device    {info['brand']} {info['model']}  ({info['serial']})")
    print(f"Android   {info['android']} (SDK {info['sdk']})")
    if battery["level_percent"] is not None:
        charging = "charging" if battery["charging"] else "not charging"
        temp = f", {battery['temperature_c']}°C" if battery["temperature_c"] else ""
        print(f"Battery   {battery['level_percent']}% ({charging}{temp})")
    if info["storage"]:
        s = info["storage"]
        print(f"Storage   {s['used']} used of {s['size']} "
              f"({s['use_percent']}), {s['available']} free")
    return 0


def cmd_backup(adb: Adb, args) -> int:
    dest = Path(args.dest).expanduser()
    dirs = args.dirs.split(",") if args.dirs else None
    print(f"Backing up to {dest} ...")
    result = adb.backup(dest, dirs)
    print(f"Done: {result['copied']} copied ({human_bytes(result['bytes'])}), "
          f"{result['skipped']} already backed up, {result['failed']} failed.")
    return 0 if result["failed"] == 0 else 1


def cmd_screenshot(adb: Adb, args) -> int:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = Path(args.file or f"screenshot-{stamp}.png").expanduser()
    adb.screenshot(dest)
    print(f"Saved {dest} ({human_bytes(dest.stat().st_size)})")
    return 0


def cmd_record(adb: Adb, args) -> int:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = Path(args.file or f"recording-{stamp}.mp4").expanduser()
    print(f"Recording {args.seconds}s — use your phone now...")
    adb.record(dest, args.seconds)
    print(f"Saved {dest} ({human_bytes(dest.stat().st_size)})")
    return 0


def cmd_install(adb: Adb, args) -> int:
    print(adb.install(Path(args.apk).expanduser()))
    return 0


def cmd_apps(adb: Adb, args) -> int:
    packages = adb.apps(third_party_only=not args.all)
    for pkg in packages:
        print(pkg)
    print(f"\n{len(packages)} packages")
    return 0


def cmd_logcat(adb: Adb, args) -> int:
    adb.require_device()
    cmd = ["adb"]
    if adb.serial:
        cmd += ["-s", adb.serial]
    cmd += ["logcat"]
    if args.filter:
        cmd += ["-s", args.filter]
    print("Streaming logcat — Ctrl+C to stop.")
    try:
        return subprocess.run(cmd).returncode
    except KeyboardInterrupt:
        return 0


def cmd_mirror(adb: Adb, args) -> int:
    adb.require_device()
    if not shutil.which("scrcpy"):
        print("scrcpy is not installed. Get it from https://github.com/Genymobile/scrcpy",
              file=sys.stderr)
        return 1
    cmd = ["scrcpy"]
    if adb.serial:
        cmd += ["-s", adb.serial]
    return subprocess.run(cmd).returncode


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="android-toolkit",
        description="Friendly CLI for your own Android phone, powered by adb.")
    parser.add_argument("--serial", help="device serial (when several are connected)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("devices", help="list connected devices").set_defaults(func=cmd_devices)
    sub.add_parser("info", help="model, Android version, battery, storage").set_defaults(func=cmd_info)

    p = sub.add_parser("backup", help="back up photos/videos/documents, skipping existing files")
    p.add_argument("dest", help="local folder to back up into")
    p.add_argument("--dirs", help="comma-separated /sdcard folders (default: DCIM,Pictures,Movies,Download,Documents)")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("screenshot", help="capture the phone screen as PNG")
    p.add_argument("file", nargs="?", help="output file (default: screenshot-<time>.png)")
    p.set_defaults(func=cmd_screenshot)

    p = sub.add_parser("record", help="record the phone screen as MP4")
    p.add_argument("file", nargs="?", help="output file (default: recording-<time>.mp4)")
    p.add_argument("--seconds", type=int, default=30)
    p.set_defaults(func=cmd_record)

    p = sub.add_parser("install", help="install (or update) an APK")
    p.add_argument("apk")
    p.set_defaults(func=cmd_install)

    p = sub.add_parser("apps", help="list installed packages")
    p.add_argument("--all", action="store_true", help="include system packages")
    p.set_defaults(func=cmd_apps)

    p = sub.add_parser("logcat", help="stream device logs")
    p.add_argument("--filter", help="only show this tag, e.g. ActivityManager")
    p.set_defaults(func=cmd_logcat)

    sub.add_parser("mirror", help="mirror/control the screen with scrcpy").set_defaults(func=cmd_mirror)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not shutil.which("adb"):
        print("adb not found. Install Android platform-tools first:\n"
              "  https://developer.android.com/tools/releases/platform-tools",
              file=sys.stderr)
        return 1
    adb = Adb(serial=args.serial)
    try:
        return args.func(adb, args)
    except AdbError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
