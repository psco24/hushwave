"""Build the app for the computer this runs on.

    python build.py            Windows: dist/<APP_ID>.exe
                               macOS:   dist/<APP_ID>.app and dist/<APP_ID>-macOS-<arch>.zip

The Mac app has to be built on a Mac. An Intel Mac can also build the Apple Silicon
version: set MAC_TARGET_ARCH=arm64, and use python.org's "universal2" Python with
packages that contain code for both processors (.github/workflows/build.yml does this).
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


# How macOS program files ("Mach-O") start: 32/64-bit in either byte order, and
# "fat" files that hold code for more than one processor.
MACHO_MAGIC = {bytes.fromhex(h) for h in (
    "feedface", "cefaedfe", "feedfacf", "cffaedfe", "cafebabe", "bebafeca")}


def check_processor(app, arch):
    """Stop the build if any program file in the app has no code for `arch`."""
    checked, wrong = 0, []
    for folder, _, files in os.walk(app):
        for name in files:
            path = Path(folder) / name
            if path.is_symlink():
                continue
            with open(path, "rb") as f:
                if f.read(4) not in MACHO_MAGIC:
                    continue
            checked += 1
            archs = subprocess.run(["lipo", "-archs", str(path)], capture_output=True,
                                   text=True).stdout.split()
            if arch not in archs:
                wrong.append(f"{path.relative_to(app)}: {' '.join(archs) or 'unknown'}")
    if not checked:
        sys.exit(f"Found no program files in {app} to check")
    if wrong:
        sys.exit(f"These files in {app.name} have no {arch} code:\n  " + "\n  ".join(wrong))
    print(f"Checked {checked} program files in {app.name}: all have {arch} code", flush=True)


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
        "--add-data", f"{HERE / 'ui'}{sep}ui",   # the interface the window shows
        "--collect-binaries", "sounddevice", "--collect-data", "sounddevice",
        # Pillow only draws the icon (make_icon.py) and the app never uses it, but some
        # builds pull it in anyway. When an Intel Mac builds the Apple Silicon version,
        # Pillow's Intel-only files then stop the build, so always leave it out.
        "--exclude-module", "PIL",
        # The window is a web view now (pywebview), so tkinter isn't needed
        "--exclude-module", "tkinter",
    ]

    if sys.platform == "win32":
        run(common + ["--onefile", "--icon", HERE / "assets" / "icon.ico",
                      HERE / "roku_listen.pyw"])
        print(f"\nBuilt {dist / (APP_ID + '.exe')}")
        return

    if sys.platform != "darwin":
        run(common + ["--onefile", HERE / "roku_listen.pyw"])
        return

    # macOS: an .app bundle, for this Mac's processor unless MAC_TARGET_ARCH says
    # otherwise (arm64 = Apple Silicon, x86_64 = Intel).
    target_arch = os.environ.get("MAC_TARGET_ARCH", "")
    arch = target_arch or platform.machine()
    run(common + ["--onedir", "--icon", HERE / "assets" / "icon.icns",
                  "--osx-bundle-identifier", BUNDLE_ID]
        + (["--target-arch", target_arch] if target_arch else [])
        + [HERE / "roku_listen.pyw"])
    app = dist / f"{APP_ID}.app"
    check_processor(app, arch)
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
        # The window shows its interface from a small web server inside the app, at
        # 127.0.0.1: allow that plain-http connection on this computer only.
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
    })
    with open(plist_path, "wb") as f:
        plistlib.dump(plist, f)
    # Editing Info.plist breaks PyInstaller's signature: re-sign "ad hoc" (no Apple
    # account needed). Apple Silicon Macs refuse to run unsigned code at all.
    identity = os.environ.get("MAC_SIGN_IDENTITY", "-")
    run(["codesign", "--force", "--deep", "--sign", identity, app])
    run(["codesign", "--verify", "--deep", "--strict", app])
    zip_path = dist / f"{APP_ID}-macOS-{'AppleSilicon' if arch == 'arm64' else 'Intel'}.zip"
    if zip_path.exists():
        zip_path.unlink()
    run(["ditto", "-c", "-k", "--keepParent", app, zip_path])
    print(f"\nBuilt {app}\nZipped {zip_path}")


if __name__ == "__main__":
    if shutil.which("codesign") is None and sys.platform == "darwin":
        sys.exit("codesign not found (install the Xcode command line tools)")
    main()
