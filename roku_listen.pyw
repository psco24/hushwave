"""Hushwave: private listening for Roku TVs, on Windows and macOS.

Plays your Roku's sound on this computer (headphones, Bluetooth, speakers), and works
as a remote that can also open the Roku's apps. The window is a web page (the ui
folder) shown by the web view built into the system: Microsoft Edge WebView2 on
Windows, WebKit on a Mac. This file connects that page to the engine in roku_core.py.

Settings live in the per-user settings folder: see settings_dir().
"""

from __future__ import annotations

import base64
import ipaddress
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

import roku_core as rc
from appinfo import APP_ID, APP_NAME, OLD_APP_IDS, VERSION

log = logging.getLogger("hushwave")

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"

# Bundled by PyInstaller under _MEIPASS; next to this file when run from source.
HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))

WINDOW_BG = "#16161c"  # shown while the page loads: the page's own background colour

# Lip sync range and step in milliseconds (negative = audio earlier), as on the page
SYNC_MIN, SYNC_MAX = -1000, 1000
SYSTEM_DEFAULT = "System default"
VIEWS = ("listen", "remote", "apps")
REMOTE_KEYS = {"Home", "Back", "Info", "Up", "Down", "Left", "Right", "Select", "Enter",
               "Backspace", "InstantReplay", "Rev", "Fwd", "Play",
               "VolumeUp", "VolumeDown", "VolumeMute"}
LISTENING = ("connecting", "on", "warn")  # states in which a session is wanted
# Roku OS 14.1 added a "Limited" choice there that blocks remote buttons (HTTP 403)
REFUSED_HINT = ("The Roku refused. On the Roku, set Settings › System › Advanced system "
                "settings › Control by mobile apps to Default.")
WEBVIEW2_URL = "https://developer.microsoft.com/microsoft-edge/webview2/"


def settings_dir(app_id: str = APP_ID) -> Path:
    if IS_WIN:
        return Path(os.environ.get("APPDATA", Path.home())) / app_id
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / app_id
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / app_id


CONFIG_PATH = settings_dir() / "config.json"


def _carry_over_old_settings() -> None:
    """First run under a new name: copy settings saved under an older name."""
    if CONFIG_PATH.exists():
        return
    for old in OLD_APP_IDS:
        old_cfg = settings_dir(old) / "config.json"
        if old_cfg.exists():
            try:
                CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
                CONFIG_PATH.write_bytes(old_cfg.read_bytes())
            except OSError:
                pass
            return


def load_config() -> dict:
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


class Settings:
    """config.json. Changes are written a moment later, so dragging a slider writes once.

    Earlier versions of the app read the same file, so keys are only ever added."""

    def __init__(self, lock: threading.RLock):
        self.data = load_config()
        self._lock = lock
        self._timer: Optional[threading.Timer] = None

    def save_soon(self, delay: float = 0.8) -> None:
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(delay, self.save)
            self._timer.daemon = True
            self._timer.start()

    def save(self) -> None:
        with self._lock:
            if self._timer:
                self._timer.cancel()
                self._timer = None
            text = json.dumps(self.data, indent=2)
        try:
            CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = CONFIG_PATH.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, CONFIG_PATH)  # never leaves a half-written file
        except OSError:
            log.exception("Could not save settings")


class Emitter:
    """Sends changes to the page: window.hushwave.emit(kind, data).

    A change is sent as things are when it goes out, so a burst of changes goes as one.
    Nothing goes until the page has its starting state (Api.get_state, then Api.ready):
    anything older is already in that state."""

    def __init__(self, snapshot: Callable[[str], dict]):
        self._snapshot = snapshot
        self._window = None
        self._kinds: list[str] = []
        self._toasts: list[dict] = []
        self._ready = False
        self._cv = threading.Condition()
        threading.Thread(target=self._loop, name="emit", daemon=True).start()

    def attach(self, window) -> None:
        self._window = window
        window.events.closing += self.close

    def close(self) -> None:
        """The window is closing: it can't take any more changes."""
        with self._cv:
            self._ready = False

    def reset(self) -> None:
        with self._cv:
            self._ready = False
            self._kinds.clear()

    def ready(self) -> None:
        with self._cv:
            self._ready = True
            self._cv.notify()

    def mark(self, *kinds: str) -> None:
        with self._cv:
            for kind in kinds:
                if kind not in self._kinds:
                    self._kinds.append(kind)
            self._cv.notify()

    def toast(self, text: str, bad: bool = False) -> None:
        with self._cv:
            self._toasts.append({"text": text, "bad": bad})
            self._cv.notify()

    def _loop(self) -> None:
        while True:
            with self._cv:
                while not (self._ready and self._window is not None and (self._kinds or self._toasts)):
                    self._cv.wait()
                kinds, self._kinds = self._kinds, []
                toasts, self._toasts = self._toasts, []
            for kind in kinds:
                self._send(kind, self._snapshot(kind))
            for toast in toasts:
                self._send("toast", toast)
            time.sleep(0.03)  # let the next burst of changes collect

    def _send(self, kind: str, data: dict) -> None:
        try:
            self._window.evaluate_js(f"window.hushwave.emit({json.dumps(kind)}, {json.dumps(data)})")
        except Exception:
            log.exception("Could not update the window (%s)", kind)


class Hushwave:
    """Everything the app knows and does. The page reaches it through Api."""

    def __init__(self):
        self.lock = threading.RLock()
        self.cfg = Settings(self.lock)
        c = self.cfg.data
        self.emitter = Emitter(self._snapshot)

        # Rokus: dicts as saved in the settings, plus "online": True, False or None (not
        # checked yet). The selected one is remembered as "last_ip".
        self.devices: list[dict] = []
        for d in c.get("devices", []):
            if isinstance(d, dict) and d.get("ip") and not self._device(str(d["ip"])):
                self.devices.append({
                    "ip": str(d["ip"]), "name": d.get("name") or "Roku", "model": d.get("model", ""),
                    "room": d.get("room", ""), "is_tv": bool(d.get("is_tv", False)),
                    "live_tv": bool(d.get("live_tv", False)),
                    "serial": d.get("serial", ""), "private_listening": d.get("private_listening"),
                    "online": None})
        self.selected: Optional[str] = c.get("last_ip") or None
        if self.selected and not self._device(self.selected):
            self.devices.append({"ip": self.selected, "name": "Roku", "online": None})
        self.searching = False
        self._scanning = False

        # Listening: state is off, connecting, on, warn (on, but no sound arriving) or error
        self.listen = {"state": "off", "status": "Not listening", "stats": ""}
        self.session: Optional[rc.ListeningSession] = None
        self.volume = max(0, min(150, int(c.get("volume", 80))))
        self.outputs: list[str] = []
        self._output_ids: list[tuple[int, str]] = []
        self.output: str = c.get("output", SYSTEM_DEFAULT)
        self.sync = 0
        self._sync_owner: Optional[str] = None  # the output the lip sync value belongs to

        # Apps on the selected Roku. An app's icon is None until fetched, then a data:
        # URL, or "" if the Roku has none.
        self.apps: list[dict] = []
        self._apps_for: Optional[str] = None
        self.active: Optional[str] = None
        self.active_name = ""
        self._active_since = time.monotonic()
        self._icons: dict[tuple[str, str, str], str] = {}

        # Live TV on the selected Roku: its channel list ({number, name}), and the channel
        # on screen ({number, name, programme}), or None when it isn't showing Live TV.
        self.channels: list[dict] = []
        self._channels_for: Optional[str] = None
        self._channels_tried: tuple[Optional[str], float] = (None, 0.0)
        self.channel: Optional[dict] = None
        self._live_apps: set[str] = set()  # ids of apps seen showing a Live TV channel

        self.view = c.get("view") if c.get("view") in VIEWS else "listen"
        self._audio_q: queue.Queue = queue.Queue()
        self._remote_q: queue.Queue = queue.Queue()
        self._poke = threading.Event()  # check the selected Roku now
        self._last_toast = ("", 0.0)

    def start(self, window) -> None:
        self.emitter.attach(window)
        for target, name in ((self._audio_loop, "audio"), (self._remote_loop, "remote"),
                             (self._watch_loop, "watch"), (self._stats_loop, "stats")):
            threading.Thread(target=target, name=name, daemon=True).start()
        self._audio(lambda: (self._scan_outputs(reinit=False), self._load_sync_for_output()))
        self.rescan()

    def shutdown(self) -> None:
        with self.lock:
            s, self.session = self.session, None
        if s:
            s.stop()
        self.cfg.save()

    # -------------------------------------------------------------- page --

    def _public_device(self, d: dict) -> dict:
        return {k: d.get(k) for k in ("ip", "name", "model", "room", "is_tv", "live_tv",
                                      "private_listening", "online")}

    def _snapshot(self, kind: str) -> dict:
        with self.lock:
            if kind == "devices":
                return {"devices": [self._public_device(d) for d in self.devices],
                        "selected": self.selected, "searching": self.searching}
            if kind == "listen":
                return dict(self.listen)
            if kind == "apps":
                return {"apps": [dict(a) for a in self.apps], "active": self.active,
                        "active_name": self.active_name, "channel": self.channel}
            if kind == "icons":
                return {"icons": {a["id"]: a["icon"] for a in self.apps if a["icon"] is not None}}
            if kind == "active":
                return {"active": self.active, "active_name": self.active_name,
                        "channel": self.channel}
            if kind == "channels":
                return {"channels": [dict(c) for c in self.channels]}
            if kind == "outputs":
                return {"outputs": list(self.outputs), "output": self.output}
            if kind == "sync":
                return {"sync": self.sync}
        return {}

    def page_state(self) -> dict:
        self.emitter.reset()  # what is waiting to be sent is in this state too
        state: dict = {}
        for kind in ("devices", "apps", "outputs", "sync", "channels"):
            state.update(self._snapshot(kind))
        with self.lock:
            state.update(listen=dict(self.listen), volume=self.volume, view=self.view,
                         version=f"{APP_NAME} {VERSION}",
                         platform="mac" if IS_MAC else "windows" if IS_WIN else "other")
        return state

    def toast(self, text: str, bad: bool = False) -> None:
        now = time.monotonic()
        if self._last_toast[0] == text and now - self._last_toast[1] < 3:
            return  # the same message again, such as for each key while the Roku is off
        self._last_toast = (text, now)
        self.emitter.toast(text, bad)

    def set_view(self, name: str) -> None:
        if name in VIEWS:
            with self.lock:
                self.view = name
                self.cfg.data["view"] = name
            self.cfg.save_soon()

    # ----------------------------------------------------------- devices --

    def _device(self, ip: Optional[str]) -> Optional[dict]:
        return next((d for d in self.devices if d["ip"] == ip), None)

    def _name(self, ip: Optional[str]) -> str:
        d = self._device(ip)
        return d["name"] if d else "The Roku"

    def _merge(self, found: rc.RokuDevice) -> dict:
        """Add a Roku that answered, or update the saved one (caller holds the lock)."""
        d = None
        if found.serial:
            d = next((x for x in self.devices if x.get("serial") == found.serial), None)
        d = d or self._device(found.ip)
        if d is None:
            d = {"ip": found.ip}
            self.devices.append(d)
        elif d["ip"] != found.ip:  # the same Roku, at a new address from the router
            self.devices = [x for x in self.devices if x is d or x["ip"] != found.ip]
            if self.selected == d["ip"]:
                self.selected = found.ip
                self._apps_for = None
        d["ip"] = found.ip
        for key in ("name", "model", "room", "serial"):
            value = getattr(found, key)
            if value:
                d[key] = value
        if found.serial:  # its details came through, not just its address
            d["is_tv"] = found.is_tv
            # Keep a Live TV found in its app list, should its details not mention it
            d["live_tv"] = found.live_tv or bool(found.is_tv and d.get("live_tv"))
        if found.private_listening is not None:
            d["private_listening"] = found.private_listening
        d["online"] = True
        return d

    def _save_devices(self) -> None:
        with self.lock:
            self.cfg.data["devices"] = [{k: v for k, v in d.items() if k != "online"}
                                        for d in self.devices]
            if self.selected:
                self.cfg.data["last_ip"] = self.selected
            else:
                self.cfg.data.pop("last_ip", None)
        self.cfg.save_soon()

    def rescan(self) -> None:
        with self.lock:
            if self._scanning:
                return
            self._scanning = self.searching = True
        self.emitter.mark("devices")
        threading.Thread(target=self._scan, name="scan", daemon=True).start()

    def _scan(self) -> None:
        try:
            found = rc.discover()
        except Exception:
            log.exception("Searching for Rokus failed")
            found = []
        seen = {f.ip for f in found}
        with self.lock:
            missing = [d["ip"] for d in self.devices if d["ip"] not in seen]

        # Saved Rokus that didn't answer the search: ask them directly, as some networks
        # don't pass the search message on.
        def ask(ip: str) -> Optional[rc.RokuDevice]:
            try:
                return rc.query_device(ip, timeout=2.5)
            except Exception:
                return None
        with ThreadPoolExecutor(4) as pool:
            answers = dict(zip(missing, pool.map(ask, missing)))

        with self.lock:
            for f in found:
                self._merge(f)
            for ip, f in answers.items():
                if f:
                    self._merge(f)
                elif self._device(ip):
                    self._device(ip)["online"] = False
            if not self._device(self.selected):
                online = [d for d in self.devices if d.get("online")]
                pick = next((d for d in online if d.get("private_listening") is not False),
                            online[0] if online else None)
                self.selected = pick["ip"] if pick else None
            self._scanning = self.searching = False
        self._save_devices()
        self.emitter.mark("devices", "apps", "channels")
        self._poke.set()  # load the apps of the selected Roku

    def add_device(self, text: str) -> dict:
        ip = str(text or "").strip()
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            return {"ok": False, "error": "That isn't an IP address. One looks like 192.168.1.20."}
        try:
            found = rc.query_device(ip)
        except Exception:
            return {"ok": False, "error": f"No Roku answered at {ip}. Check the address, and "
                                          "that this computer is on the same network."}
        with self.lock:
            d = self._merge(found)
        self.select_device(d["ip"])
        self._save_devices()
        self.emitter.mark("devices")
        return {"ok": True}

    def _clear_screen_info(self) -> None:
        """Forget the last Roku's apps and what was on its screen (caller holds the lock)."""
        self.apps, self._apps_for, self.active, self.active_name = [], None, None, ""
        self.channels, self._channels_for, self.channel = [], None, None

    def select_device(self, ip: str) -> None:
        with self.lock:
            if not self._device(ip) or ip == self.selected:
                return
            was_listening = self.listen["state"] in LISTENING
            old = self.selected
            self.selected = ip
            self._clear_screen_info()
        if was_listening:
            self.stop_listening()
            self.toast(f"Stopped listening to {self._name(old)}")
        self._save_devices()
        self.emitter.mark("devices", "apps", "channels")
        self._poke.set()

    def forget_device(self, ip: str) -> None:
        with self.lock:
            d = self._device(ip)
            if not d or (ip == self.selected and self.listen["state"] in LISTENING):
                return
            self.devices.remove(d)
            if self.selected == ip:
                self.selected = None
                self._clear_screen_info()
        self._save_devices()
        self.emitter.mark("devices", "apps", "channels")

    def _set_online(self, ip: str, online: bool) -> None:
        with self.lock:
            d = self._device(ip)
            if not d or d.get("online") == online:
                return
            d["online"] = online
        self.emitter.mark("devices", "active")

    def _watch_loop(self) -> None:
        """Every few seconds: is the selected Roku answering, and what's on its screen?"""
        watched, fails = None, 0
        while True:
            ip = self.selected
            if ip != watched:
                watched, fails = ip, 0
            if ip:
                try:
                    app = rc.query_active_app(ip, timeout=2.5)
                except Exception:
                    fails += 1
                    if fails == 2:
                        self._set_online(ip, False)
                else:
                    fails = 0
                    self._set_online(ip, True)
                    with self.lock:
                        here = self.selected == ip
                        new_id = app.id if app else None
                        changed = here and (new_id, app.name if app else "") != (self.active, self.active_name)
                        if changed:
                            self.active, self.active_name = new_id, app.name if app else ""
                            self._active_since = time.monotonic()
                        need_apps = here and self._apps_for != ip
                        live = here and bool((self._device(ip) or {}).get("live_tv"))
                        tried_ip, tried_at = self._channels_tried
                        need_channels = (live and self._channels_for != ip
                                         and (tried_ip != ip or time.monotonic() - tried_at > 60))
                    if changed:
                        self.emitter.mark("active")
                    if live:
                        self._check_channel(ip, app)
                    if need_apps:
                        self._load_apps(ip)
                    if need_channels:
                        self._load_channels(ip)
            self._poke.wait(3.0)
            self._poke.clear()

    def _check_channel(self, ip: str, app: Optional[rc.RokuApp]) -> None:
        """Which Live TV channel is on screen. Asked for a while after the app on screen
        changes (the tuner takes a few seconds to start), then all along while Live TV is
        on, as the TV's own remote changes channel too."""
        channel = None
        if app is not None and (app.id in self._live_apps or app.id.startswith("tvinput")
                                or app.name == "Live TV"
                                or time.monotonic() - self._active_since < 20):
            try:
                found = rc.query_tv_active_channel(ip, timeout=2.5)
            except Exception:
                return  # keep what we had: the next look tries again
            if found:
                self._live_apps.add(app.id)
                channel = {"number": found.number, "name": found.name,
                           "programme": found.programme}
        with self.lock:
            if self.selected != ip or channel == self.channel:
                return
            self.channel = channel
        self.emitter.mark("active")

    def _load_channels(self, ip: str) -> None:
        with self.lock:
            self._channels_tried = (ip, time.monotonic())
        try:
            channels = rc.query_tv_channels(ip)
        except Exception as e:
            log.warning("Could not get the channel list from %s: %s", ip, e)
            return
        with self.lock:
            if self.selected != ip:
                return
            self.channels = [{"number": c.number, "name": c.name} for c in channels]
            self._channels_for = ip
        self.emitter.mark("channels")

    def _poke_after(self, *delays: float) -> None:
        for delay in delays:
            t = threading.Timer(delay, self._poke.set)
            t.daemon = True
            t.start()

    def _load_apps(self, ip: str) -> None:
        try:
            apps = rc.query_apps(ip)
        except Exception:
            log.exception("Could not get the app list from %s", ip)
            return
        with self.lock:
            if self.selected != ip:
                return
            owner = (self._device(ip) or {}).get("serial") or ip
            self.apps = [{"id": a.id, "name": a.name,
                          "icon": self._icons.get((owner, a.id, a.version))} for a in apps]
            self._apps_for = ip
            todo = [a for a in apps if (owner, a.id, a.version) not in self._icons]
            d = self._device(ip)
            newly_live = bool(d and not d.get("live_tv")
                              and any(a.id == rc.LIVE_TV_APP for a in apps))
            if newly_live:
                d["live_tv"] = True
        self.emitter.mark("apps")
        if newly_live:
            self._save_devices()
            self.emitter.mark("devices")
        if not todo:
            return

        def fetch(app: rc.RokuApp) -> tuple[str, str]:
            try:
                data, kind = rc.query_icon(ip, app.id)
            except Exception:
                return app.id, ""
            if not kind.startswith("image/") or not data:
                return app.id, ""
            uri = f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}"
            self._icons[(owner, app.id, app.version)] = uri
            return app.id, uri
        with ThreadPoolExecutor(6) as pool:
            icons = dict(pool.map(fetch, todo))
        with self.lock:
            if self._apps_for != ip:
                return
            for a in self.apps:
                if a["icon"] is None:
                    a["icon"] = icons.get(a["id"], "")
        self.emitter.mark("icons")

    # ------------------------------------------------------------ remote --

    def remote(self, kind: str, *args) -> None:
        if kind == "key" and args[0] not in REMOTE_KEYS:
            return
        if not self.selected:
            self.toast("Choose your Roku first")
            return
        self._remote_q.put((kind, args))

    def _remote_loop(self) -> None:
        """Remote commands, one at a time and in order (typing needs that)."""
        while True:
            kind, args = self._remote_q.get()
            ip = self.selected
            if not ip:
                continue
            try:
                if kind == "key":
                    rc.keypress(ip, args[0])
                elif kind == "text":
                    rc.type_text(ip, args[0], args[1])
                elif kind == "launch":
                    rc.launch(ip, args[0])
                elif kind == "power":
                    mode = rc.query_device(ip, timeout=2.5).power_mode
                    rc.keypress(ip, "PowerOff" if mode == "PowerOn" else "PowerOn")
                elif kind == "live":
                    self._to_live_tv(ip)
                elif kind == "channel":
                    if not self._to_live_tv(ip):  # away from Live TV: going back is enough
                        rc.keypress(ip, args[0])
                elif kind == "guide":
                    if self._to_live_tv(ip):
                        time.sleep(1.0)  # let Live TV settle before the next key
                    rc.keypress(ip, "Guide")
                elif kind == "tune":
                    if self._to_live_tv(ip):
                        time.sleep(1.0)
                    rc.enter_channel_number(ip, args[0])
            except urllib.error.HTTPError as e:
                log.warning("Roku answered %s to %s %s", e.code, kind, args)
                self.toast(REFUSED_HINT if e.code == 403 else "The Roku didn't accept that", bad=True)
            except Exception as e:
                log.warning("Remote %s %s failed: %s", kind, args, e)
                while not self._remote_q.empty():  # don't make the next ones wait for it too
                    try:
                        self._remote_q.get_nowait()
                    except queue.Empty:
                        break
                self.toast(f"{self._name(ip)} isn't answering", bad=True)
            else:
                if kind in ("channel", "tune"):
                    self._poke_after(1.0, 2.5, 5.0)  # see the channel change
                elif kind in ("launch", "live", "guide"):
                    self._poke_after(1.5, 4.0)  # see the app open
                elif kind == "key" and args[0] in ("Home", "Back", "Select"):
                    self._poke_after(1.5)

    @staticmethod
    def _wait_until(test: Callable[[], bool], seconds: float) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                if test():
                    return True
            except urllib.error.HTTPError as e:
                if e.code == 403:
                    raise  # refused: waiting won't change that
            except Exception:
                pass  # not answering while it wakes up
            time.sleep(0.5)
        return False

    def _wake(self, ip: str) -> None:
        """Turn the TV on if it's in standby, where it ignores the Live TV key."""
        mode = rc.query_device(ip, timeout=2.5).power_mode
        if mode and mode != "PowerOn":
            rc.keypress(ip, "PowerOn")
            self._wait_until(lambda: rc.query_device(ip, timeout=2.5).power_mode == "PowerOn", 10)

    def _to_live_tv(self, ip: str) -> bool:
        """Get Live TV on screen and showing a channel, so the keys that follow reach it.
        True if it wasn't on already."""
        if rc.query_tv_active_channel(ip, timeout=2.5):
            return False
        self.toast("Opening Live TV…")
        self._wake(ip)
        showing = lambda: rc.query_tv_active_channel(ip, timeout=2.5) is not None
        for seconds in (5, 7):  # press it again if the TV was still waking up
            rc.keypress(ip, "InputTuner")
            if self._wait_until(showing, seconds):
                break
        return True

    # --------------------------------------------------------- listening --

    def _audio(self, job: Callable[[], object]) -> None:
        """Run on the audio thread, which does everything that touches the sound system."""
        self._audio_q.put(job)

    def _audio_loop(self) -> None:
        while True:
            job = self._audio_q.get()
            try:
                job()
            except Exception:
                log.exception("Audio task failed")

    def _set_listen(self, state: str, status: str, stats: str = "") -> None:
        with self.lock:
            self.listen = {"state": state, "status": status, "stats": stats}
        self.emitter.mark("listen")

    def toggle_listening(self) -> dict:
        with self.lock:
            busy = self.listen["state"] in LISTENING
            dev = self._device(self.selected)
        if busy:
            self.stop_listening()
            return {}
        if not dev:
            return {"need_device": True}
        if dev.get("private_listening") is False:
            self._set_listen("error", f"{dev['name']} doesn't offer private listening")
            return {}
        self._set_listen("connecting", f"Connecting to {dev['name']}…")
        ip = dev["ip"]
        self._audio(lambda: self._start_listening(ip))
        return {}

    def stop_listening(self) -> None:
        self._set_listen("off", "Not listening")
        self._audio(self._stop_session)

    def _stop_session(self) -> None:
        with self.lock:
            s, self.session = self.session, None
        if s:
            s.stop()

    def _start_listening(self, ip: str) -> None:
        with self.lock:
            if self.selected != ip or self.listen["state"] != "connecting":
                return  # stopped again before it began
            name = self._name(ip)
        try:
            device = self._output_index()
            self._load_sync_for_output()
            holder: list[rc.ListeningSession] = []
            s = rc.ListeningSession(
                ip, device=device, volume=self.volume / 100.0, sync_ms=self.sync,
                on_status=lambda text: self._on_status(holder[0] if holder else None, text, name))
            holder.append(s)
            with self.lock:
                self.session = s
            s.start()
        except Exception as e:
            log.exception("Could not start listening")
            with self.lock:
                self.session = None
            self._set_listen("error", f"Couldn't start: {e}")

    def _on_status(self, s: Optional[rc.ListeningSession], text: str, name: str) -> None:
        """Messages from the listening session, on its own threads."""
        with self.lock:
            if s is None or s is not self.session:
                return  # from a session that has since been stopped
            stats = self.listen["stats"]
            if s.error:
                self.session = None
                self.listen = {"state": "error", "status": text, "stats": ""}
            elif text == "Listening":
                self.listen = {"state": "on", "status": text, "stats": stats}
            elif text.startswith("No audio"):
                self.listen = {"state": "warn", "status": text, "stats": stats}
            elif self.listen["state"] == "connecting":
                if text.startswith("Connecting to"):
                    text = f"Connecting to {name}…"
                self.listen = {"state": "connecting", "status": text.replace("...", "…"),
                               "stats": ""}
        self.emitter.mark("listen")

    def _stats_loop(self) -> None:
        while True:
            time.sleep(1.0)
            with self.lock:
                s = self.session
                if not s or self.listen["state"] not in ("on", "warn"):
                    continue
            if not (s.packets and s.sink):
                continue
            stats = (f"{s.local_ip} · buffer {s.sink.buffered_ms()} ms · lost {s.lost} · "
                     f"glitches {s.sink.underruns}")
            with self.lock:
                if s is not self.session or self.listen["stats"] == stats:
                    continue
                self.listen = dict(self.listen, stats=stats)
            self.emitter.mark("listen")

    def set_volume(self, value) -> None:
        v = max(0, min(150, int(round(float(value)))))
        with self.lock:
            self.volume = v
            self.cfg.data["volume"] = v
            s = self.session
        if s:
            s.set_volume(v / 100.0)
        self.cfg.save_soon()

    # ------------------------------------------------- output, lip sync --

    def refresh_outputs(self) -> None:
        self._audio(lambda: self._scan_outputs(reinit=True))

    def _scan_outputs(self, reinit: bool) -> None:
        with self.lock:
            playing = self.session is not None
        try:
            if reinit and not playing:
                rc.sd._terminate()
                rc.sd._initialize()  # finds headphones connected since the last look
            ids = rc.output_devices()
        except Exception:
            log.exception("Could not list the audio outputs")
            ids = []
        with self.lock:
            before = self.output
            self._output_ids = ids
            self.outputs = list(dict.fromkeys(name for _, name in ids))
            # The chosen output stays saved while it's away (unplugged headphones, say)
            want = self.cfg.data.get("output", SYSTEM_DEFAULT)
            self.output = want if want in self.outputs else SYSTEM_DEFAULT
            moved = self.output != before
        self.emitter.mark("outputs")
        if moved:
            self._load_sync_for_output()

    def _output_index(self) -> Optional[int]:
        if self.output == SYSTEM_DEFAULT:
            self._scan_outputs(reinit=True)  # the default may now be other headphones
            return rc.default_output_device()
        for i, name in self._output_ids:
            if name == self.output:
                return i
        return rc.default_output_device()

    def set_output(self, name: str) -> None:
        with self.lock:
            if name != SYSTEM_DEFAULT and name not in self.outputs:
                return
            self.output = name
            self.cfg.data["output"] = name
            restart = self.listen["state"] in LISTENING
            ip = self.selected
        self.cfg.save_soon(0.1)
        self.emitter.mark("outputs")

        def switch():
            self._load_sync_for_output()
            if restart and ip:
                self._stop_session()
                self._set_listen("connecting", "Switching to the new output…")
                self._start_listening(ip)
        self._audio(switch)

    def _sync_key(self) -> str:
        """Lip sync is remembered per output (headphones and speakers differ)."""
        name = self.output
        if name == SYSTEM_DEFAULT:
            try:
                idx = rc.default_output_device()
                if idx is not None:
                    return rc.sd.query_devices(idx)["name"]
            except Exception:
                pass
        return name

    def _load_sync_for_output(self) -> None:
        key = self._sync_key()
        with self.lock:
            c = self.cfg.data
            table = c.setdefault("sync_by_output", {})
            if "audio_delay_ms" in c:  # settings from the older "audio delay" slider
                table.setdefault(key, int(c.pop("audio_delay_ms")))
                self.cfg.save_soon()
            self._sync_owner = key
            self.sync = int(table.get(key, 0))
            s = self.session
        if s:
            s.set_sync(self.sync)
        self.emitter.mark("sync")

    def set_sync(self, ms) -> None:
        try:  # any whole number of ms, as v1.0 allowed when typed
            ms = int(max(SYNC_MIN, min(SYNC_MAX, round(float(ms)))))
        except (TypeError, ValueError, OverflowError):
            return
        with self.lock:
            self.sync = ms
            if self._sync_owner is not None:
                self.cfg.data.setdefault("sync_by_output", {})[self._sync_owner] = ms
            s = self.session
        if s:
            s.set_sync(ms)
        self.cfg.save_soon()


class Api:
    """What the page can call, as window.pywebview.api.<name>(...): each call returns a
    Promise, and runs on a thread of its own. (Only the methods are visible to the page.)"""

    def __init__(self, app: Hushwave):
        self._app = app

    def get_state(self):
        return self._app.page_state()

    def ready(self):
        self._app.emitter.ready()

    def rescan(self):
        self._app.rescan()

    def add_device(self, ip):
        return self._app.add_device(ip)

    def select_device(self, ip):
        self._app.select_device(str(ip))

    def forget_device(self, ip):
        self._app.forget_device(str(ip))

    def toggle_listening(self):
        return self._app.toggle_listening()

    def set_volume(self, value):
        self._app.set_volume(value)

    def refresh_outputs(self):
        self._app.refresh_outputs()

    def set_output(self, name):
        self._app.set_output(str(name))

    def set_sync(self, ms):
        self._app.set_sync(ms)

    def press(self, key):
        self._app.remote("key", str(key))

    def type_text(self, text, backspaces=0):
        self._app.remote("text", str(text)[:200], max(0, min(200, int(backspaces))))

    def launch(self, app_id):
        self._app.remote("launch", str(app_id))

    def power(self):
        self._app.remote("power")

    def live_tv(self):
        self._app.remote("live")

    def channel(self, up):
        self._app.remote("channel", "ChannelUp" if up else "ChannelDown")

    def guide(self):
        self._app.remote("guide")

    def tune(self, number):
        number = str(number).strip()
        if 0 < len(number) <= 6 and all(c.isdigit() or c == "." for c in number):
            self._app.remote("tune", number)

    def set_view(self, name):
        self._app.set_view(str(name))


# ------------------------------------------------------------------ window --

def run_window() -> None:
    import webview

    app = Hushwave()
    window = webview.create_window(
        APP_NAME, url=str(HERE / "ui" / "index.html"), js_api=Api(app),
        width=430, height=_fit_height(800), min_size=(360, 560), background_color=WINDOW_BG)
    window.events.shown += lambda: _style_window(window)
    app.start(window)
    try:
        webview.start(private_mode=True, debug=bool(os.environ.get("HUSHWAVE_DEBUG")))
    finally:
        app.shutdown()


def _fit_height(height: int) -> int:
    """The window's height, made shorter if the screen (less the taskbar or the Dock and
    menu bar) is not that tall. Sizes are in the screen's scaled points, as the window's."""
    try:
        if IS_WIN:
            import ctypes
            from ctypes import wintypes
            area = wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)  # SPI_GETWORKAREA
            # In pixels if this process already handles display scaling itself; 96 if not
            dpi = ctypes.windll.user32.GetDpiForSystem()
            usable = (area.bottom - area.top) * 96 // max(dpi, 96)
        elif IS_MAC:
            import AppKit
            usable = int(AppKit.NSScreen.mainScreen().visibleFrame().size.height)
        else:
            return height
    except Exception:
        log.exception("Could not measure the screen")
        return height
    return max(560, min(height, usable - 40))


def _style_window(window) -> None:
    try:
        if IS_WIN:
            hwnd = _find_own_window()
            if hwnd:
                _style_windows_title_bar(hwnd)
                _set_window_icons(hwnd)
        elif IS_MAC:
            import AppKit
            from PyObjCTools import AppHelper
            dark = AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua)
            AppHelper.callAfter(lambda: window.native.setAppearance_(dark))  # dark title bar
    except Exception:
        log.exception("Could not style the window")


def _find_own_window() -> int:
    """This app's main window, found without reaching into another thread's objects."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    pid, found = os.getpid(), []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title, 256)
            if title.value == APP_NAME:
                found.append(hwnd)
                return False
        return True
    user32.EnumWindows(each, 0)
    return found[0] if found else 0


def _style_windows_title_bar(hwnd: int) -> None:
    """A dark title bar in the page's own colour (the colour needs Windows 11)."""
    import ctypes
    dwm = ctypes.windll.dwmapi
    for attribute, value in ((20, 1),             # DWMWA_USE_IMMERSIVE_DARK_MODE
                             (35, 0x001C1616)):   # DWMWA_CAPTION_COLOR: #16161c as 0x00BBGGRR
        v = ctypes.c_int(value)
        dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attribute, ctypes.byref(v),
                                  ctypes.sizeof(v))


_ICON_HANDLES: list = []  # icons given to the window must stay loaded


def _set_window_icons(hwnd: int) -> None:
    """Windows otherwise gets a 32 px icon from the .exe, which looks blurry on the
    taskbar of a high-DPI screen: load the right sizes from the .ico."""
    import ctypes
    ico = HERE / "assets" / "icon.ico"
    if not ico.exists():
        return
    user32 = ctypes.windll.user32
    user32.LoadImageW.restype = ctypes.c_void_p
    user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                    ctypes.c_void_p, ctypes.c_void_p]
    for which, metric in ((1, 11), (0, 49)):  # ICON_BIG/SM_CXICON, ICON_SMALL/SM_CXSMICON
        px = user32.GetSystemMetrics(metric)
        h = user32.LoadImageW(None, str(ico), 1, px, px, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
        if h:
            _ICON_HANDLES.append(h)
            user32.SendMessageW(hwnd, 0x80, which, h)  # WM_SETICON


def _check_webview2() -> bool:
    """The window needs Microsoft Edge WebView2 Runtime, which comes with Windows 11 and
    almost every Windows 10 PC. Without it the web view library would use Internet
    Explorer's engine, which can't show the page: say what's missing instead."""
    try:
        from webview.platforms import winforms
        if winforms.renderer == "edgechromium":
            return True
        log.error("WebView2 Runtime not found (renderer %s)", winforms.renderer)
    except Exception:
        log.exception("Could not check for WebView2")
        return True  # something else is wrong: let the window try, and report that
    if _ask(f"{APP_NAME} needs Microsoft Edge WebView2 Runtime, a free part of Windows "
            "that this PC doesn't have yet.\n\nOpen Microsoft's page to download it?"):
        webbrowser.open(WEBVIEW2_URL)
    return False


def _ask(text: str) -> bool:
    """A yes/no question in a system dialog, for when the window can't open."""
    if IS_WIN:
        import ctypes
        return ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x4 | 0x30) == 6  # IDYES
    return False


def _show_error(text: str) -> None:
    try:
        if IS_WIN:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x10)  # MB_ICONERROR
        elif IS_MAC:
            subprocess.run(["osascript", "-e", "on run argv", "-e",
                            "display alert (item 1 of argv) message (item 2 of argv) as critical",
                            "-e", "end run", APP_NAME, text], timeout=600)
    except Exception:
        pass


def main():
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        _carry_over_old_settings()
        logging.basicConfig(
            handlers=[logging.FileHandler(CONFIG_PATH.parent / "log.txt", mode="w", encoding="utf-8")],
            level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    except Exception:
        pass
    log.info("%s %s starting", APP_NAME, VERSION)
    if "--selftest" in sys.argv:  # muted 8 s session, results go to log.txt
        cfg = load_config()
        s = rc.ListeningSession(cfg.get("last_ip", ""), device=rc.default_output_device(),
                                on_status=lambda t: log.info("status: %s", t), volume=0.0)
        s.start()
        time.sleep(8)
        log.info("selftest packets=%d lost=%d buffered=%dms underruns=%d",
                 s.packets, s.lost, s.sink.buffered_ms() if s.sink else -1,
                 s.sink.underruns if s.sink else -1)
        s.stop()
        return
    if IS_WIN:
        try:
            import ctypes
            # Its own taskbar button and icon, rather than Python's
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except Exception:
            pass
        if not _check_webview2():
            return
    try:
        run_window()
    except Exception as e:
        log.exception("The window failed")
        _show_error(f"{APP_NAME} couldn't open its window: {e}\n\n"
                    f"Details are in {CONFIG_PATH.parent / 'log.txt'}")


if __name__ == "__main__":
    main()
