"""Private listening for Roku TVs - small desktop app for Windows and macOS.

Listen to your Roku's audio on this computer (headphones, Bluetooth, speakers),
plus a basic remote. Settings live in the per-user settings folder: see settings_dir().
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk, simpledialog, messagebox

import roku_core as rc
from appinfo import APP_ID, APP_NAME, OLD_APP_IDS, VERSION

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"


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


# Fonts: Segoe UI on Windows; the system font on a Mac (Tk sizes run smaller there).
FONT = "Segoe UI" if IS_WIN else ("Helvetica Neue" if IS_MAC else "TkDefaultFont")
SYMBOL_FONT = "Segoe UI Symbol" if IS_WIN else FONT
SIZE = 2 if IS_MAC else 0

# Lip sync range and steps, in milliseconds (negative = audio earlier)
SYNC_MIN, SYNC_MAX = -1000, 1000
SYNC_STEP, SYNC_BIG_STEP = 10, 50

BG = "#16161c"
PANEL = "#202029"
FG = "#e6e6ee"
MUTED = "#8c8ca0"
ACCENT = "#7c4dff"
ACCENT_HI = "#9a75ff"
GOOD = "#4fd18b"
BAD = "#ff6b6b"


def load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_config(cfg: dict) -> None:
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except Exception:
        pass


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.cfg = load_config()
        self.devices: list[rc.RokuDevice] = []
        self.session: rc.ListeningSession | None = None
        self.events: queue.Queue = queue.Queue()

        root.title(APP_NAME)
        self._set_icon()
        root.configure(bg=BG)
        root.resizable(False, False)
        self._style()
        self._build()
        self._bind_keys()

        for d in self.cfg.get("devices", []):
            self.devices.append(rc.RokuDevice(ip=d["ip"], name=d.get("name", "Roku"),
                                              model=d.get("model", "")))
        self._refresh_device_list(select_ip=self.cfg.get("last_ip"))
        self._refresh_outputs()
        self._load_sync_for_output()
        self.rescan()
        root.after(100, self._pump)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ------------------------------------------------------------ layout --

    def _set_icon(self):
        # Bundled by PyInstaller under _MEIPASS; next to this file when run from source.
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        if IS_MAC:
            return  # the .app bundle's icon is used for the Dock and window
        if not IS_WIN:
            try:
                self._icon_img = tk.PhotoImage(file=str(base / "assets" / "icon.png"))
                self.root.iconphoto(True, self._icon_img)
            except Exception:
                pass
            return
        ico = base / "assets" / "icon.ico"
        try:
            self.root.iconbitmap(default=str(ico))  # also applies to dialogs
        except Exception:
            return
        # Tk hands Windows a 32 px taskbar icon regardless of display scaling, which
        # looks blurry on high-DPI screens. Load the right sizes from the .ico ourselves.
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.LoadImageW.restype = ctypes.c_void_p
            user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                            ctypes.c_void_p, ctypes.c_void_p]
            self.root.update_idletasks()
            hwnd = int(self.root.wm_frame(), 16)
            self._icons = []
            for which, metric in ((1, 11), (0, 49)):  # ICON_BIG/SM_CXICON, ICON_SMALL/SM_CXSMICON
                px = user32.GetSystemMetrics(metric)
                h = user32.LoadImageW(None, str(ico), 1, px, px, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
                if h:
                    self._icons.append(h)  # keep the handles alive for the app's lifetime
                    user32.SendMessageW(hwnd, 0x80, which, h)  # WM_SETICON
        except Exception:
            pass

    def _style(self):
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure(".", background=BG, foreground=FG, fieldbackground=PANEL,
                    bordercolor=PANEL, lightcolor=PANEL, darkcolor=PANEL,
                    troughcolor=PANEL, font=(FONT, 10 + SIZE))
        s.configure("TLabel", background=BG, foreground=FG)
        s.configure("Muted.TLabel", foreground=MUTED, font=(FONT, 9 + SIZE))
        s.configure("Small.TLabel", foreground="#5c5c70", font=(FONT, 8 + SIZE))
        s.configure("Status.TLabel", font=(FONT, 10 + SIZE, "bold"))
        s.configure("TFrame", background=BG)
        s.configure("Panel.TFrame", background=PANEL)
        s.configure("TButton", background=PANEL, foreground=FG, padding=6, borderwidth=0)
        s.map("TButton", background=[("active", "#2d2d3a"), ("pressed", "#383848")])
        s.configure("Remote.TButton", font=(SYMBOL_FONT, 12 + SIZE), padding=(10, 8))
        s.configure("Big.TButton", background=ACCENT, foreground="white",
                    font=(FONT, 12 + SIZE, "bold"), padding=(10, 12))
        s.map("Big.TButton", background=[("active", ACCENT_HI), ("disabled", "#3a3a48")])
        s.configure("TCombobox", arrowcolor=FG, foreground=FG, padding=4)
        s.map("TCombobox", fieldbackground=[("readonly", PANEL)],
              foreground=[("readonly", FG)], selectbackground=[("readonly", PANEL)],
              selectforeground=[("readonly", FG)])
        self.root.option_add("*TCombobox*Listbox.background", PANEL)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        # Slider handle in the accent colour so its position is easy to read
        s.configure("Horizontal.TScale", background=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT,
                    bordercolor=BG, troughcolor=PANEL, gripcount=0)
        s.map("Horizontal.TScale", background=[("active", ACCENT_HI)],
              lightcolor=[("active", ACCENT_HI)], darkcolor=[("active", ACCENT_HI)])
        s.configure("TEntry", foreground=FG, fieldbackground=PANEL, insertcolor=FG, padding=3)
        s.map("TEntry", bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)])

    def _build(self):
        pad = dict(padx=16)
        outer = ttk.Frame(self.root, padding=(0, 14, 0, 14))
        outer.pack(fill="both", expand=True)

        ttk.Label(outer, text="Roku", style="Muted.TLabel").pack(anchor="w", **pad)
        row = ttk.Frame(outer)
        row.pack(fill="x", pady=(2, 10), **pad)
        self.device_var = tk.StringVar()
        self.device_box = ttk.Combobox(row, textvariable=self.device_var, state="readonly", width=40)
        self.device_box.pack(side="left", fill="x", expand=True)
        self.device_box.bind("<<ComboboxSelected>>", lambda e: self._on_device_selected())
        ttk.Button(row, text="⟳", width=3, command=self.rescan).pack(side="left", padx=(6, 0))
        ttk.Button(row, text="+ IP", width=5, command=self.add_ip).pack(side="left", padx=(6, 0))

        self.listen_btn = ttk.Button(outer, text="🎧  Start listening", style="Big.TButton",
                                     command=self.toggle)
        self.listen_btn.pack(fill="x", pady=(0, 8), **pad)

        self.status_var = tk.StringVar(value="Not listening")
        self.status_lbl = ttk.Label(outer, textvariable=self.status_var, style="Status.TLabel",
                                    wraplength=330)
        self.status_lbl.pack(anchor="w", **pad)
        self.stats_var = tk.StringVar(value="")
        ttk.Label(outer, textvariable=self.stats_var, style="Muted.TLabel").pack(anchor="w", **pad)

        # Volume
        ttk.Label(outer, text="Volume", style="Muted.TLabel").pack(anchor="w", pady=(12, 0), **pad)
        vrow = ttk.Frame(outer)
        vrow.pack(fill="x", **pad)
        self.vol_var = tk.DoubleVar(value=self.cfg.get("volume", 80))
        ttk.Scale(vrow, from_=0, to=150, variable=self.vol_var,
                  command=lambda v: self._on_volume()).pack(side="left", fill="x", expand=True)
        self.vol_lbl = ttk.Label(vrow, width=5, anchor="e")
        self.vol_lbl.pack(side="left")

        # Output device
        ttk.Label(outer, text="Play through", style="Muted.TLabel").pack(anchor="w", pady=(10, 0), **pad)
        self.out_var = tk.StringVar()
        self.out_box = ttk.Combobox(outer, textvariable=self.out_var, state="readonly")
        self.out_box.pack(fill="x", **pad)
        self.out_box.bind("<<ComboboxSelected>>", lambda e: self._on_output_selected())
        self.out_box.bind("<Button-1>", lambda e: self._refresh_outputs(keep=True), add="+")

        # Lip sync: one signed value, negative = audio earlier, positive = audio later
        self.sync_ms = 0
        self._sync_save_job = None
        self._sync_owner = None  # output device the current value belongs to
        self._trough_job = None
        srow = ttk.Frame(outer)
        srow.pack(fill="x", pady=(10, 2), **pad)
        ttk.Label(srow, text="Lip sync", style="Muted.TLabel").pack(side="left")
        ttk.Label(srow, text="ms", style="Muted.TLabel").pack(side="right")
        self.sync_text = tk.StringVar(value="0")
        self.sync_entry = ttk.Entry(srow, textvariable=self.sync_text, width=6, justify="right")
        self.sync_entry.pack(side="right", padx=(0, 4))
        for seq in ("<Return>", "<KP_Enter>", "<FocusOut>"):
            self.sync_entry.bind(seq, self._on_sync_typed)
        self.sync_entry.bind("<Escape>", lambda e: (self._show_sync(), self.root.focus_set()))
        drow = ttk.Frame(outer)
        drow.pack(fill="x", **pad)
        ttk.Button(drow, text="−", width=3,
                   command=lambda: self.nudge_sync(-SYNC_STEP)).pack(side="left")
        self.sync_var = tk.DoubleVar(value=0)
        self.sync_scale = ttk.Scale(drow, from_=SYNC_MIN, to=SYNC_MAX, variable=self.sync_var,
                                    command=lambda v: self._on_sync_slider())
        self.sync_scale.pack(side="left", fill="x", expand=True, padx=6)
        self.sync_scale.bind("<Button-1>", self._sync_trough_press)
        self.sync_scale.bind("<ButtonRelease-1>", self._sync_trough_release)
        self.sync_scale.bind("<Double-Button-1>", lambda e: (self._set_sync(0), "break")[1])
        ttk.Button(drow, text="+", width=3,
                   command=lambda: self.nudge_sync(SYNC_STEP)).pack(side="left")
        lrow = ttk.Frame(outer)
        lrow.pack(fill="x", **pad)
        ttk.Label(lrow, text="◀ audio earlier", style="Muted.TLabel").pack(side="left")
        ttk.Label(lrow, text="audio later ▶", style="Muted.TLabel").pack(side="right")
        ttk.Label(lrow, text="0", style="Muted.TLabel").place(relx=0.5, rely=0, anchor="n")
        self.sync_desc = ttk.Label(outer, style="Muted.TLabel")
        self.sync_desc.pack(anchor="w", **pad)

        # Remote
        ttk.Label(outer, text="Remote", style="Muted.TLabel").pack(anchor="w", pady=(14, 4), **pad)
        remote = ttk.Frame(outer)
        remote.pack(**pad)
        b = lambda parent, txt, key, **kw: ttk.Button(
            parent, text=txt, style="Remote.TButton", width=kw.pop("width", 4),
            command=lambda: self.press(key))
        top = ttk.Frame(remote)
        top.pack(pady=(0, 6))
        b(top, "↩", "Back").pack(side="left", padx=3)
        b(top, "⌂", "Home").pack(side="left", padx=3)
        b(top, "✱", "Info").pack(side="left", padx=3)
        pad_ = ttk.Frame(remote)
        pad_.pack()
        b(pad_, "▲", "Up").grid(row=0, column=1, padx=3, pady=3)
        b(pad_, "◀", "Left").grid(row=1, column=0, padx=3, pady=3)
        b(pad_, "OK", "Select").grid(row=1, column=1, padx=3, pady=3)
        b(pad_, "▶", "Right").grid(row=1, column=2, padx=3, pady=3)
        b(pad_, "▼", "Down").grid(row=2, column=1, padx=3, pady=3)
        media = ttk.Frame(remote)
        media.pack(pady=(6, 0))
        b(media, "↺", "InstantReplay").pack(side="left", padx=3)
        b(media, "⏪", "Rev").pack(side="left", padx=3)
        b(media, "⏯", "Play").pack(side="left", padx=3)
        b(media, "⏩", "Fwd").pack(side="left", padx=3)

        back_key = "delete" if IS_MAC else "Backspace"
        ttk.Label(outer, text=f"Keys: arrows, Enter = OK, {back_key} = Back, Space = Play/Pause\n"
                              "Lip sync: [ and ] = ±10 ms, Shift ±50 ms, double-click slider = 0",
                  style="Muted.TLabel", justify="center").pack(pady=(12, 0), **pad)
        ttk.Label(outer, text=f"{APP_NAME} {VERSION} · Not affiliated with Roku, Inc.",
                  style="Small.TLabel").pack(pady=(8, 0), **pad)

        self._on_volume(save=False)
        self._show_sync()

        # Keep keyboard focus on the window so arrow/space keys drive the remote
        # instead of a focused button or slider.
        def walk(w):
            for c in w.winfo_children():
                if isinstance(c, (ttk.Button, ttk.Scale)):
                    c.configure(takefocus=0)
                walk(c)
        walk(self.root)
        for box in (self.device_box, self.out_box):
            box.bind("<<ComboboxSelected>>", lambda e: self.root.focus_set(), add="+")

    def _bind_keys(self):
        keymap = {"<Up>": "Up", "<Down>": "Down", "<Left>": "Left", "<Right>": "Right",
                  "<Return>": "Select", "<BackSpace>": "Back", "<space>": "Play"}
        for seq, key in keymap.items():
            self.root.bind(seq, lambda e, k=key: self._key_event(e, k))
        nudges = {"<bracketleft>": -SYNC_STEP, "<bracketright>": SYNC_STEP,
                  "<braceleft>": -SYNC_BIG_STEP, "<braceright>": SYNC_BIG_STEP}
        for seq, delta in nudges.items():
            self.root.bind(seq, lambda e, d=delta: self._nudge_key(e, d))

    def _typing(self, event) -> bool:
        return isinstance(event.widget, (tk.Entry, ttk.Entry))

    def _key_event(self, event, key):
        if self._typing(event):
            return None  # let the lip-sync box handle its own keys
        if isinstance(event.widget, (ttk.Combobox, ttk.Scale)) and key in ("Up", "Down", "Left", "Right"):
            self.root.focus_set()  # don't let combobox/slider eat arrow keys
        self.press(key)
        return "break"

    def _nudge_key(self, event, delta):
        if self._typing(event):
            return None
        self.nudge_sync(delta)
        return "break"

    # ----------------------------------------------------------- devices --

    def _selected_device(self) -> rc.RokuDevice | None:
        i = self.device_box.current()
        return self.devices[i] if 0 <= i < len(self.devices) else None

    def _refresh_device_list(self, select_ip: str | None = None):
        self.device_box["values"] = [d.label() for d in self.devices]
        idx = next((i for i, d in enumerate(self.devices) if d.ip == select_ip), None)
        if idx is None and self.devices and self.device_box.current() < 0:
            idx = 0
        if idx is not None:
            self.device_box.current(idx)
        if not self.devices:
            self.device_var.set("Searching for Rokus...")

    def _remember_devices(self):
        self.cfg["devices"] = [dict(ip=d.ip, name=d.name, model=d.model) for d in self.devices]
        sel = self._selected_device()
        if sel:
            self.cfg["last_ip"] = sel.ip
        save_config(self.cfg)

    def _on_device_selected(self):
        self._remember_devices()

    def rescan(self):
        self.set_status("Searching for Rokus on your network...", MUTED)

        def work():
            try:
                found = rc.discover()
            except Exception as e:
                found = []
            self.events.put(("discovered", found))
        threading.Thread(target=work, daemon=True).start()

    def _merge_devices(self, found: list[rc.RokuDevice]):
        current = self._selected_device()
        by_ip = {d.ip: d for d in self.devices}
        for d in found:
            by_ip[d.ip] = d
        self.devices = list(by_ip.values())
        self._refresh_device_list(select_ip=current.ip if current else self.cfg.get("last_ip"))
        self._remember_devices()

    def add_ip(self):
        ip = simpledialog.askstring(APP_NAME, "Roku IP address\n(Roku: Settings > Network > About)",
                                    parent=self.root)
        if not ip:
            return
        ip = ip.strip()

        def work():
            try:
                self.events.put(("discovered", [rc.query_device(ip)]))
                self.events.put(("select", ip))
            except Exception:
                self.events.put(("status", (f"No Roku answered at {ip}", BAD)))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ output --

    def _refresh_outputs(self, keep: bool = False):
        try:
            if not (self.session and self.session.running):
                rc.sd._terminate()
                rc.sd._initialize()  # pick up newly connected headphones
            self.outputs = rc.output_devices()
        except Exception:
            self.outputs = []
        names = ["System default"] + [n for _, n in self.outputs]
        self.out_box["values"] = names
        want = self.out_var.get() if keep else self.cfg.get("output", "System default")
        self.out_var.set(want if want in names else "System default")

    def _output_index(self):
        name = self.out_var.get()
        if name == "System default":
            self._refresh_outputs(keep=True)
            return rc.default_output_device()
        for i, n in self.outputs:
            if n == name:
                return i
        return rc.default_output_device()

    def _on_output_selected(self):
        self.cfg["output"] = self.out_var.get()
        save_config(self.cfg)
        self._load_sync_for_output()
        if self.session and self.session.running:
            self.stop()
            self.start()

    # -------------------------------------------------------- listening --

    def toggle(self):
        if self.session and self.session.running:
            self.stop()
        else:
            self.start()

    def start(self):
        dev = self._selected_device()
        if not dev:
            messagebox.showinfo(APP_NAME, "No Roku selected yet. Click ⟳ to search, or + IP to add one.")
            return
        self._remember_devices()
        try:
            device = self._output_index()
            self._load_sync_for_output()  # "System default" may now be different headphones
            self.session = rc.ListeningSession(
                dev.ip, device=device,
                on_status=lambda t: self.events.put(("session", t)),
                volume=self.vol_var.get() / 100.0,
                sync_ms=self.sync_ms)
            self.session.start()
        except Exception as e:
            self.session = None
            self.set_status(f"Couldn't start: {e}", BAD)
            return
        self.listen_btn.configure(text="■  Stop listening")
        self.root.after(1000, self._tick)

    def stop(self):
        if self.session:
            self.session.stop()
        self.session = None
        self.listen_btn.configure(text="🎧  Start listening")
        self.set_status("Not listening", FG)
        self.stats_var.set("")

    def _tick(self):
        s = self.session
        if not s or not s.running:
            return
        if s.packets and s.sink:
            self.stats_var.set(f"{s.local_ip} · buffer {s.sink.buffered_ms()} ms · "
                               f"lost {s.lost} · glitches {s.sink.underruns}")
        self.root.after(1000, self._tick)

    def _on_volume(self, save: bool = True):
        v = self.vol_var.get()
        self.vol_lbl.configure(text=f"{int(v)}%")
        if self.session:
            self.session.set_volume(v / 100.0)
        if save:
            self.cfg["volume"] = int(v)
            save_config(self.cfg)

    # --------------------------------------------------------- lip sync --

    def _set_sync(self, ms, save: bool = True, from_slider: bool = False):
        ms = int(max(SYNC_MIN, min(SYNC_MAX, ms)))
        self.sync_ms = ms
        if not from_slider:
            self.sync_var.set(ms)
        self._show_sync()
        if self.session:
            self.session.set_sync(ms)
        if save:
            # Debounced: slider drags would otherwise rewrite the config constantly
            if self._sync_save_job:
                self.root.after_cancel(self._sync_save_job)
            self._sync_save_job = self.root.after(500, self._save_sync)

    def _save_sync(self):
        self._sync_save_job = None
        if self._sync_owner is None:
            return
        self.cfg.setdefault("sync_by_output", {})[self._sync_owner] = self.sync_ms
        save_config(self.cfg)

    def _flush_sync_save(self):
        if self._sync_save_job:
            self.root.after_cancel(self._sync_save_job)
            self._save_sync()

    def _on_sync_slider(self):
        ms = int(round(self.sync_var.get() / SYNC_STEP) * SYNC_STEP)
        if ms != self.sync_ms:
            self._set_sync(ms, from_slider=True)

    def nudge_sync(self, delta: int):
        self._set_sync(self.sync_ms + delta)

    def _sync_trough_press(self, event):
        """Clicking beside the handle moves 10 ms toward the click, repeating while held."""
        part = str(self.sync_scale.identify(event.x, event.y))
        if "slider" in part or not ("trough" in part or "track" in part):
            return None  # dragging the handle works as usual
        goal = float(self.sync_scale.get(event.x, event.y))
        step = SYNC_STEP if goal > self.sync_ms else -SYNC_STEP

        def repeat(delay):
            if abs(goal - self.sync_ms) >= SYNC_STEP / 2:
                self.nudge_sync(step)
                self._trough_job = self.root.after(delay, repeat, 50)
        repeat(400)
        return "break"

    def _sync_trough_release(self, _event):
        if self._trough_job:
            self.root.after_cancel(self._trough_job)
            self._trough_job = None

    def _on_sync_typed(self, event=None):
        text = self.sync_text.get().strip().lower().replace("ms", "").replace("−", "-").strip()
        try:
            ms = int(round(float(text)))
        except ValueError:
            self._show_sync()  # not a number: put the current value back
        else:
            if ms != self.sync_ms:
                self._set_sync(ms)
            else:
                self._show_sync()
        if event is not None and event.keysym in ("Return", "KP_Enter"):
            self.root.focus_set()
        return "break" if event is not None and event.keysym in ("Return", "KP_Enter") else None

    def _show_sync(self):
        ms = self.sync_ms
        self.sync_text.set(f"{ms:+d}" if ms else "0")
        if ms < 0:
            text = f"Audio {-ms} ms earlier (TV picture held back)"
        elif ms > 0:
            text = f"Audio {ms} ms later"
        else:
            text = "No adjustment"
        self.sync_desc.configure(text=text)

    def _sync_key(self) -> str:
        """Lip sync is remembered per output (headphones and speakers differ)."""
        name = self.out_var.get()
        if name == "System default":
            try:
                idx = rc.default_output_device()
                if idx is not None:
                    return rc.sd.query_devices(idx)["name"]
            except Exception:
                pass
        return name

    def _load_sync_for_output(self):
        self._flush_sync_save()  # a recent change still belongs to the previous output
        table = self.cfg.setdefault("sync_by_output", {})
        key = self._sync_key()
        if "audio_delay_ms" in self.cfg:  # settings from the older "audio delay" slider
            table.setdefault(key, int(self.cfg.pop("audio_delay_ms")))
            save_config(self.cfg)
        self._sync_owner = key
        self._set_sync(table.get(key, 0), save=False)

    # ------------------------------------------------------------ remote --

    def press(self, key: str):
        dev = self._selected_device()
        if not dev:
            return

        def work():
            try:
                rc.keypress(dev.ip, key)
            except Exception:
                self.events.put(("status", ("Remote command didn't reach the Roku", BAD)))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------- misc --

    def set_status(self, text: str, color: str = FG):
        self.status_var.set(text)
        self.status_lbl.configure(foreground=color)

    def _pump(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "discovered":
                    self._merge_devices(payload)
                    if not self.session:
                        if self.devices:
                            self.set_status("Not listening", FG)
                        else:
                            self.set_status("No Roku found. Same Wi-Fi? Try + IP.", BAD)
                elif kind == "select":
                    self._refresh_device_list(select_ip=payload)
                    self._remember_devices()
                elif kind == "status":
                    self.set_status(*payload)
                elif kind == "session":
                    s = self.session
                    if s and s.error:
                        self.set_status(payload, BAD)
                        self.session = None
                        self.listen_btn.configure(text="🎧  Start listening")
                        self.stats_var.set("")
                    elif s:
                        color = (GOOD if payload == "Listening"
                                 else BAD if payload.startswith("No audio") else FG)
                        self.set_status(payload, color)
        except queue.Empty:
            pass
        self.root.after(100, self._pump)

    def on_close(self):
        self._flush_sync_save()
        if self.session:
            self.session.stop()
        self.root.destroy()


def main():
    try:
        import logging
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        _carry_over_old_settings()
        logging.basicConfig(
            handlers=[logging.FileHandler(CONFIG_PATH.parent / "log.txt", mode="w", encoding="utf-8")],
            level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    except Exception:
        pass
    if "--selftest" in sys.argv:  # muted 8 s session, results go to log.txt
        import logging, time
        cfg = load_config()
        s = rc.ListeningSession(cfg.get("last_ip", ""), device=rc.default_output_device(),
                                on_status=lambda t: logging.info("status: %s", t), volume=0.0)
        s.start()
        time.sleep(8)
        logging.info("selftest packets=%d lost=%d buffered=%dms underruns=%d",
                     s.packets, s.lost, s.sink.buffered_ms() if s.sink else -1,
                     s.sink.underruns if s.sink else -1)
        s.stop()
        return
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
