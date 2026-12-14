"""Build the app for the computer this runs on.

    python build.py            Windows: dist/<APP_ID>.exe
                               macOS:   dist/<APP_ID>.app and dist/<APP_ID>-macOS-<arch>.zip

PyInstaller can't cross-compile: build the Mac app on a Mac (or let the GitHub
workflow in .github/workflows/build.yml do it).
"""

import os
import platform
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from appinfo import APP_ID, APP_NAME, BUNDLE_ID, VERSION  # noqa: E402


def run(cmd):
    print(">", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True)


def main():
    work = Path(os.environ.get("BUILD_WORK_DIR", HERE / "build"))
    dist = HERE / "dist"
    sep = ";" if sys.platform == "win32" else ":"
    common = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed",
        "--name", APP_ID,
        "--workpath", work, "--specpath", work, "--distpath", dist,
        "--paths", HERE,
        "--add-data", f"{HERE / 'assets'}{sep}assets",
        "--collect-binaries", "sounddevice", "--collect-data", "sounddevice",
    ]

    if sys.platform == "win32":
        run(common + ["--onefile", "--icon", HERE / "assets" / "icon.ico",
                      HERE / "roku_listen.pyw"])
        print(f"\nBuilt {dist / (APP_ID + '.exe')}")
        return

    if sys.platform != "darwin":
        run(common + ["--onefile", HERE / "roku_listen.pyw"])
        return

    # macOS: an .app bundle
    run(common + ["--onedir", "--icon", HERE / "assets" / "icon.icns",
                  "--osx-bundle-identifier", BUNDLE_ID, HERE / "roku_listen.pyw"])
    app = dist / f"{APP_ID}.app"
    plist_path = app / "Contents" / "Info.plist"
    with open(plist_path, "rb") as f:
        plist = plistlib.load(f)
    plist.update({
        "CFBundleDisplayName": APP_NAME,
        "CFBundleName": APP_NAME,
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "NSHighResolutionCapable": True,
        # Without this, macOS 15+ silently blocks finding the TV on the network.
        "NSLocalNetworkUsageDescription":
            f"{APP_NAME} finds your Roku TV on your home network and receives its sound.",
        "LSApplicationCategoryType": "public.app-category.entertainment",
    })
    with open(plist_path, "wb") as f:
        plistlib.dump(plist, f)
    # Editing Info.plist breaks PyInstaller's signature: re-sign "ad hoc" (no Apple
    # account needed). Apple Silicon Macs refuse to run unsigned code at all.
    identity = os.environ.get("MAC_SIGN_IDENTITY", "-")
    run(["codesign", "--force", "--deep", "--sign", identity, app])
    arch = platform.machine()  # arm64 or x86_64
    zip_path = dist / f"{APP_ID}-macOS-{'AppleSilicon' if arch == 'arm64' else 'Intel'}.zip"
    if zip_path.exists():
        zip_path.unlink()
    run(["ditto", "-c", "-k", "--keepParent", app, zip_path])
    print(f"\nBuilt {app}\nZipped {zip_path}")


if __name__ == "__main__":
    if shutil.which("codesign") is None and sys.platform == "darwin":
        sys.exit("codesign not found (install the Xcode command line tools)")
    main()
