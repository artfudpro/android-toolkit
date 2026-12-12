# android-toolkit

A friendly Python CLI for **your own** Android phone, powered by
`adb` (Android Debug Bridge). Device info, photo/file backup,
screenshots, screen recording, APK install, app listing, logcat, and
screen mirroring — without memorizing adb flags.

Pure Python standard library. The only requirement is `adb` itself.

## Setup

1. Install Android platform-tools (provides `adb`):
   https://developer.android.com/tools/releases/platform-tools
2. On your phone: Settings → About phone → tap **Build number** 7 times
   to unlock Developer options, then enable **USB debugging**.
3. Connect the phone by USB and tap **Allow** on the authorization
   prompt. (This toolkit only works with a device you own and have
   authorized — that's how adb is designed.)

Optional: install [scrcpy](https://github.com/Genymobile/scrcpy) for
the `mirror` command.

## Usage

```bash
git clone https://github.com/artfudpro/android-toolkit.git
cd android-toolkit

python3 android_toolkit.py devices     # what's connected?
python3 android_toolkit.py info        # model, Android, battery, storage
python3 android_toolkit.py backup ~/phone-backup
python3 android_toolkit.py screenshot
python3 android_toolkit.py record --seconds 15
python3 android_toolkit.py install app.apk
python3 android_toolkit.py apps
python3 android_toolkit.py logcat --filter ActivityManager
python3 android_toolkit.py mirror      # scrcpy screen mirroring/control
```

```text
$ python3 android_toolkit.py info
Device    google Pixel 7  (R5CR30ABCDE)
Android   14 (SDK 34)
Battery   87% (charging, 29.5°C)
Storage   64G used of 107G (60%), 43G free
```

### Backup

`backup` pulls `DCIM`, `Pictures`, `Movies`, `Download`, and
`Documents` from the phone into a local folder, **skipping files that
are already backed up** (same path and size), so re-running it is a
fast incremental sync:

```bash
python3 android_toolkit.py backup ~/phone-backup
# Done: 128 copied (1.4 GB), 3421 already backed up, 0 failed.

python3 android_toolkit.py backup ~/phone-backup --dirs DCIM,Download
```

### Multiple devices

Pass `--serial` to pick one:

```bash
python3 android_toolkit.py --serial R5CR30ABCDE info
```

## Commands

| Command | What it does |
| --- | --- |
| `devices` | List connected devices and their state |
| `info` | Model, Android version, battery, storage |
| `backup DEST [--dirs A,B]` | Incremental backup of media/document folders |
| `screenshot [FILE]` | Capture the screen as PNG |
| `record [FILE] [--seconds N]` | Record the screen as MP4 |
| `install APK` | Install or update an APK |
| `apps [--all]` | List installed packages (third-party by default) |
| `logcat [--filter TAG]` | Stream device logs |
| `mirror` | Mirror/control the screen via scrcpy |

## Broken screen, phone still alive?

If USB debugging was already enabled and this computer already
authorized before the screen broke, everything above still works —
`backup` to rescue your files, `mirror` to see and control the phone
from your computer. If debugging was never enabled, the authorization
prompt needs a working screen; a repair shop or the manufacturer is
the honest route.

## Tests

No phone needed — adb is faked in the test suite:

```bash
python3 -m unittest -v
```

## Requirements

Python 3.10+, `adb` on PATH. Optional: `scrcpy` for mirroring.

## License

MIT — see [LICENSE](LICENSE).
