"""The app's name and identity, kept in one place.

To rename the app, change APP_NAME and APP_ID here; the build scripts read them
from this file. (Settings from an older name are carried over automatically: see
OLD_APP_IDS.)
"""

APP_NAME = "Hushwave"   # shown to people: window title, dialogs
APP_ID = "Hushwave"     # used for file names: the .exe / .app, the settings folder
BUNDLE_ID = "io.github.psco24.hushwave"  # macOS bundle identifier
VERSION = "1.1.0"
REPO_URL = "https://github.com/psco24/hushwave"

# Earlier names whose settings folder should be picked up on first run.
OLD_APP_IDS = ["RokuListen"]

DISCLAIMER = ("Not affiliated with or endorsed by Roku, Inc. "
              "Roku is a trademark of Roku, Inc.")
