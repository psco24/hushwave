"""Core logic for Roku private listening on Windows and macOS.

Protocol notes (from the open-source RPListening project):
  * ECP-2 WebSocket at ws://<roku>:8060/ecp-session, subprotocol "ecp-2".
  * Roku sends {"notify":"authenticate","param-challenge":...}; we answer with
    base64(sha1(challenge + KEY)).
  * We then ask the Roku to send audio as RTP datagrams to <our ip>:<port>.
  * Audio is Opus, 48 kHz stereo, RTP payload type 97.
  * We must send RTCP packets to <roku>:5150 from the RTP port to keep it going.
"""

from __future__ import annotations

import base64
import collections
import hashlib
import ipaddress
import json
import logging
import random
import re
import socket
import struct
import sys
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Callable, Optional

import av
import numpy as np
import sounddevice as sd
import websocket

log = logging.getLogger("rokulisten")

if sys.platform == "darwin":
    BLOCKED_HINT = ("No audio arriving - allow Local Network access in System Settings > "
                    "Privacy & Security > Local Network, and check the macOS firewall.")
else:
    BLOCKED_HINT = ("No audio arriving - Windows Firewall may be blocking this app. "
                    "Allow it for Private and Public networks.")

ECP_PORT = 8060
RTCP_PORT = 5150
DEFAULT_RTP_PORT = 6970
PAYLOAD_TYPE = 97
SAMPLE_RATE = 48000
CHANNELS = 2

_AUTH_SECRET = "95E610D0-7C29-44EF-FB0F-97F1FCE4C297"


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------

def _shift_hex(s: str, n: int) -> str:
    out = []
    for c in s:
        v = int(c, 16) if c in "0123456789ABCDEF" else -1
        if v < 0:
            out.append(c)
            continue
        w = ((15 - v) + n) & 15
        out.append(chr(w + 48) if w < 10 else chr(w + 55))
    return "".join(out)


AUTH_KEY = _shift_hex(_AUTH_SECRET, 9)


def auth_response(challenge: str) -> str:
    digest = hashlib.sha1((challenge + AUTH_KEY).encode("utf-8")).digest()
    return base64.b64encode(digest).decode("ascii")


# --------------------------------------------------------------------------
# Network helpers / discovery
# --------------------------------------------------------------------------

def local_ipv4_addresses() -> list[str]:
    addrs = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addrs.add(info[4][0])
    except OSError:
        pass
    # macOS often doesn't resolve its own host name to a LAN address, so also add
    # the address used for the default route (connecting a UDP socket sends nothing).
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.0.2.1", 9))
        addrs.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return [a for a in addrs if not a.startswith(("127.", "169.254.", "0."))]


def local_ip_for(remote_ip: str) -> str:
    """Pick the local address on the same LAN as the Roku (avoids VPN adapters)."""
    try:
        r = ipaddress.ip_address(remote_ip)
        for a in local_ipv4_addresses():
            if ipaddress.ip_address(a) in ipaddress.ip_network(f"{remote_ip}/24", strict=False):
                return a
    except ValueError:
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((remote_ip, ECP_PORT))
        return s.getsockname()[0]
    finally:
        s.close()


@dataclass
class RokuDevice:
    ip: str
    name: str
    model: str = ""
    private_listening: Optional[bool] = None
    room: str = ""         # the location chosen on the Roku, such as "Bedroom"
    is_tv: bool = False    # a Roku TV, as opposed to a stick or box plugged into a TV
    serial: str = ""       # stays the same when the router gives the Roku a new address
    power_mode: str = ""   # "PowerOn" when the screen is on
    live_tv: bool = False  # a Roku TV with an aerial tuner (Live TV)


def _ecp(ip: str, path: str, post: bool = False, timeout: float = 3.0) -> bytes:
    """One request to the Roku's control interface (ECP)."""
    req = urllib.request.Request(f"http://{ip}:{ECP_PORT}{path}",
                                 data=b"" if post else None, method="POST" if post else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _clean(text: Optional[str]) -> str:
    """Names from the Roku can contain no-break spaces: plain ones wrap and search better."""
    return " ".join((text or "").replace("\u00a0", " ").split())


def query_device(ip: str, timeout: float = 3.0) -> RokuDevice:
    root = ET.fromstring(_ecp(ip, "/query/device-info", timeout=timeout))

    def t(tag: str) -> str:
        el = root.find(tag)
        return _clean(el.text) if el is not None else ""

    name = t("user-device-name") or t("friendly-device-name") or t("default-device-name") or ip
    model = t("friendly-model-name") or t("model-name")
    pl = t("supports-private-listening")
    is_tv = t("is-tv") == "true"
    return RokuDevice(ip=ip, name=name, model=model,
                      private_listening=(pl == "true") if pl else None,
                      room=t("user-device-location"), is_tv=is_tv,
                      serial=t("serial-number") or t("device-id"), power_mode=t("power-mode"),
                      live_tv=is_tv and (t("mobile-has-live-tv") == "true" or bool(t("tuner-type"))))


def discover(timeout: float = 2.5) -> list[RokuDevice]:
    msg = ("M-SEARCH * HTTP/1.1\r\nHost: 239.255.255.250:1900\r\n"
           'Man: "ssdp:discover"\r\nST: roku:ecp\r\nMX: 2\r\n\r\n').encode()
    socks = []
    for addr in local_ipv4_addresses() or ["0.0.0.0"]:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            s.bind((addr, 0))
            s.setblocking(False)
            for _ in range(2):
                s.sendto(msg, ("239.255.255.250", 1900))
            socks.append(s)
        except OSError:
            pass
    ips: list[str] = []
    end = time.time() + timeout
    while time.time() < end:
        for s in socks:
            try:
                data, _ = s.recvfrom(2048)
            except (BlockingIOError, OSError):
                continue
            m = re.search(rb"(?im)^location:\s*http://([\d.]+):8060", data)
            if m and m.group(1).decode() not in ips:
                ips.append(m.group(1).decode())
        time.sleep(0.05)
    for s in socks:
        s.close()
    devices = []
    for ip in ips:
        try:
            devices.append(query_device(ip))
        except Exception:
            devices.append(RokuDevice(ip=ip, name="Roku"))
    return devices


def keypress(ip: str, key: str) -> None:
    _ecp(ip, f"/keypress/{urllib.parse.quote(key, safe='')}", post=True)


def type_text(ip: str, text: str, backspaces: int = 0) -> None:
    """Type into the box that has focus on the TV, such as a search box."""
    for _ in range(backspaces):
        keypress(ip, "Backspace")
    for ch in text:
        keypress(ip, "Lit_" + ch)  # keypress() encodes the character for the URL


@dataclass
class RokuApp:
    id: str
    name: str
    version: str = ""


def query_apps(ip: str, timeout: float = 4.0) -> list[RokuApp]:
    """The apps installed on the Roku, in the order of its home screen."""
    root = ET.fromstring(_ecp(ip, "/query/apps", timeout=timeout))
    return [RokuApp(id=a.get("id", ""), name=_clean(a.text), version=a.get("version", ""))
            for a in root.findall("app") if a.get("id")]


def query_active_app(ip: str, timeout: float = 3.0) -> Optional[RokuApp]:
    """The app on screen, or None on the home screen."""
    root = ET.fromstring(_ecp(ip, "/query/active-app", timeout=timeout))
    app = root.find("app")
    # The home screen is an <app> with no id, or since Roku OS 16 one of type "home"
    if app is None or not app.get("id") or app.get("type") == "home":
        return None
    return RokuApp(id=app.get("id", ""), name=_clean(app.text), version=app.get("version", ""))


def query_icon(ip: str, app_id: str, timeout: float = 4.0) -> tuple[bytes, str]:
    """An app's icon: the image's bytes and their type, such as image/png."""
    url = f"http://{ip}:{ECP_PORT}/query/icon/{urllib.parse.quote(app_id, safe='')}"
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read(), r.headers.get_content_type()


def launch(ip: str, app_id: str) -> None:
    _ecp(ip, f"/launch/{urllib.parse.quote(app_id, safe='')}", post=True, timeout=5.0)


# --------------------------------------------------------------------------
# Live TV (Roku TVs with an aerial tuner)
#
# Tested on a UK Roku TV (Roku OS 16): ChannelUp/ChannelDown and InputTuner are in
# Roku's ECP documentation. The digits typed as Lit_<digit> go to that channel, like
# the remote's number keys; "launch/tvinput.dtv?ch=<number>" answered but did not
# change the channel. "Guide", which is not in the documentation, opens the
# programme guide (unknown key names are refused with HTTP 400). InputTuner does
# nothing while the TV is in standby: turn it on first.
# --------------------------------------------------------------------------

LIVE_TV_APP = "tvinput.dtv"  # Live TV's entry in query/apps


@dataclass
class TvChannel:
    number: str     # as the TV shows it: "1", "101", or "14.3" in the US
    name: str
    programme: str = ""  # what's on now (only from query_tv_active_channel)


def query_tv_channels(ip: str, timeout: float = 6.0) -> list[TvChannel]:
    """The TV's Live TV channel list, in its own order (hidden channels left out)."""
    root = ET.fromstring(_ecp(ip, "/query/tv-channels", timeout=timeout))
    channels = []
    for c in root.findall("channel"):
        number = _clean(c.findtext("number"))
        if number and _clean(c.findtext("user-hidden")) != "true":
            channels.append(TvChannel(number=number, name=_clean(c.findtext("name"))))
    return channels


def query_tv_active_channel(ip: str, timeout: float = 3.0) -> Optional[TvChannel]:
    """The channel on screen, or None when the TV isn't showing Live TV."""
    root = ET.fromstring(_ecp(ip, "/query/tv-active-channel", timeout=timeout))
    c = root.find("channel")
    number = _clean(c.findtext("number")) if c is not None else ""
    if not number:
        return None
    return TvChannel(number=number, name=_clean(c.findtext("name")),
                     programme=_clean(c.findtext("program-title")))


def enter_channel_number(ip: str, number: str, gap: float = 0.4) -> None:
    """Go to a Live TV channel by typing its number, as the remote's number keys do."""
    for ch in number:
        keypress(ip, "Lit_" + ch)
        time.sleep(gap)


# --------------------------------------------------------------------------
# Audio output
# --------------------------------------------------------------------------

def output_devices() -> list[tuple[int, str]]:
    """Output devices for the preferred host API (WASAPI on Windows, Core Audio on a Mac)."""
    apis = sd.query_hostapis()
    api_idx = next((i for i, a in enumerate(apis) if "WASAPI" in a["name"]), None)
    if api_idx is None:
        api_idx = sd.default.hostapi
    result = []
    for i, d in enumerate(sd.query_devices()):
        if d["hostapi"] == api_idx and d["max_output_channels"] > 0:
            result.append((i, d["name"]))
    return result


def default_output_device() -> Optional[int]:
    apis = sd.query_hostapis()
    for a in apis:
        if "WASAPI" in a["name"] and a["default_output_device"] >= 0:
            return a["default_output_device"]
    try:  # no WASAPI (macOS / Linux): the host's own default output
        dev = sd.default.device[1]
        if dev is not None and dev >= 0:
            return int(dev)
        return int(sd.query_hostapis(sd.default.hostapi)["default_output_device"])
    except Exception:
        return None


class AudioSink:
    """Jitter/latency buffer feeding a sounddevice output stream."""

    BASE_MS = 60
    SLACK_MS = 220

    def __init__(self, device: Optional[int], extra_delay_ms: int = 0):
        self.target = self.max = 0
        self.volume = 1.0
        self._chunks: collections.deque[np.ndarray] = collections.deque()
        self._buffered = 0
        self._offset = 0
        self._lock = threading.Lock()
        self._primed = False
        self.underruns = 0
        self.trims = 0
        # Lowest buffer level seen recently; used to trim latency that built up
        # from network bursts (the buffer otherwise never drains back to target).
        self._low = None
        self._low_since = time.monotonic()
        self.set_delay(extra_delay_ms)
        self.stream = self._open(device)
        self.stream.start()

    def set_delay(self, extra_ms: int) -> None:
        """Change the extra audio delay (for lip sync) while playing."""
        new_target = SAMPLE_RATE * (self.BASE_MS + max(0, extra_ms)) // 1000
        with self._lock:
            change = new_target - self.target
            self.target = new_target
            self.max = new_target + SAMPLE_RATE * self.SLACK_MS // 1000
            if not self._primed:
                return
            if change > 0:  # later: insert a little silence
                silence = np.zeros((change, CHANNELS), dtype=np.float32)
                self._chunks.insert(1 if self._offset else 0, silence)
                self._buffered += change
            elif change < 0:  # earlier: skip ahead by dropping queued audio
                self._drop(min(-change, max(0, self._buffered - SAMPLE_RATE * 20 // 1000)))

    def _drop(self, n: int) -> None:
        """Discard the oldest n queued samples (caller holds the lock)."""
        while n > 0 and self._chunks:
            avail = len(self._chunks[0]) - self._offset
            if avail <= n:
                self._chunks.popleft()
                self._offset = 0
                self._buffered -= avail
                n -= avail
            else:
                self._offset += n
                self._buffered -= n
                n = 0

    def _open(self, device):
        kwargs = dict(samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="float32",
                      callback=self._callback, latency="low")
        try:
            stream = sd.OutputStream(device=device, **kwargs)
        except Exception:
            # Fall back to the default (MME) device if WASAPI refuses the format.
            log.exception("Could not open output device %s; using default", device)
            stream = sd.OutputStream(**kwargs)
        try:
            log.info("Audio output: %s", sd.query_devices(stream.device)["name"])
        except Exception:
            pass
        return stream

    def push(self, pcm: np.ndarray) -> None:
        with self._lock:
            self._chunks.append(pcm)
            self._buffered += len(pcm)
            # Keep latency bounded: if we've drifted too far behind, skip back to target.
            if self._buffered > self.max:
                self._drop(self._buffered - self.target)
            if not self._primed and self._buffered >= self.target:
                self._primed = True
                self._low, self._low_since = None, time.monotonic()
            # Every ~2 s: if the buffer never dipped near the target, the extra audio
            # is pure added delay. Drop it (it can't cause a gap: it was never needed).
            now = time.monotonic()
            if self._primed and now - self._low_since >= 2.0:
                margin = SAMPLE_RATE * 15 // 1000
                if self._low is not None and self._low > self.target + margin:
                    self._drop(self._low - self.target)
                    self.trims += 1
                self._low, self._low_since = None, now

    def buffered_ms(self) -> int:
        return self._buffered * 1000 // SAMPLE_RATE

    def _callback(self, out, frames, _time, _status):
        out.fill(0)
        with self._lock:
            if not self._primed:
                return
            pos = 0
            while pos < frames and self._chunks:
                chunk = self._chunks[0]
                avail = len(chunk) - self._offset
                n = min(avail, frames - pos)
                out[pos:pos + n] = chunk[self._offset:self._offset + n]
                pos += n
                self._offset += n
                self._buffered -= n
                if self._offset >= len(chunk):
                    self._chunks.popleft()
                    self._offset = 0
            if pos < frames:
                self._primed = False  # re-buffer before resuming
                self.underruns += 1
            elif self._low is None or self._buffered < self._low:
                self._low = self._buffered
        if self.volume != 1.0:
            out *= self.volume

    def close(self) -> None:
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass


# --------------------------------------------------------------------------
# Private listening session
# --------------------------------------------------------------------------

def _rtcp_app(name: bytes, value: int) -> bytes:
    return struct.pack(">BBHI4sI", 0x80, 204, 3, 0, name, value)


_RTCP_RR = bytes.fromhex("81c90007") + bytes(28)


class ListeningSession:
    """Connects to a Roku, authenticates, and plays its audio locally.

    Lip sync is one signed number, sync_ms:
      * negative: audio earlier - the Roku is asked to hold its picture back longer
        (RTCP "VDLY" packet, microseconds), so the sound effectively arrives sooner;
      * positive: audio later - extra local buffering before playback.
    """

    BASE_VIDEO_DELAY_MS = 500  # what the phone-app protocol sends by default

    def __init__(self, roku_ip: str, device: Optional[int] = None,
                 on_status: Callable[[str], None] = print,
                 volume: float = 1.0, sync_ms: int = 0):
        self.ip = roku_ip
        self.device = device
        self.on_status = on_status
        self.sync_ms = int(sync_ms)
        self._vdly_timer: Optional[threading.Timer] = None
        self._initial_volume = volume
        self.local_ip = local_ip_for(roku_ip)
        self.ws: Optional[websocket.WebSocketApp] = None
        self.sock: Optional[socket.socket] = None
        self.sink: Optional[AudioSink] = None
        self._stop = threading.Event()
        self._streaming = threading.Event()
        self._req_id = 0
        self.packets = 0
        self.lost = 0
        self.last_packet = 0.0
        self.error: Optional[str] = None

    # -- public -----------------------------------------------------------

    def start(self) -> None:
        self.sock = self._bind_udp()
        self.port = self.sock.getsockname()[1]
        self.sink = AudioSink(self.device, self.audio_delay_ms)
        self.sink.volume = self._initial_volume
        self.ws = websocket.WebSocketApp(
            f"ws://{self.ip}:{ECP_PORT}/ecp-session",
            header=["Sec-WebSocket-Origin: Android"],
            subprotocols=["ecp-2"],
            on_open=lambda ws: self.on_status("Connected, authenticating..."),
            on_message=self._on_message,
            on_error=self._on_ws_error,
            on_close=self._on_ws_close,
        )
        threading.Thread(target=self.ws.run_forever, daemon=True, name="ecp-ws").start()
        threading.Thread(target=self._rtp_loop, daemon=True, name="rtp").start()
        self.on_status(f"Connecting to {self.ip}...")

    def stop(self) -> None:
        self._stop.set()
        if self._vdly_timer:
            self._vdly_timer.cancel()
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
        if self.sink:
            self.sink.close()

    def set_volume(self, v: float) -> None:
        self._initial_volume = v
        if self.sink:
            self.sink.volume = v

    @property
    def audio_delay_ms(self) -> int:
        return max(0, self.sync_ms)

    @property
    def video_delay_us(self) -> int:
        return (self.BASE_VIDEO_DELAY_MS + max(0, -self.sync_ms)) * 1000

    def set_sync(self, ms: int) -> None:
        """Change lip sync while listening (negative = audio earlier)."""
        old_video = self.video_delay_us
        self.sync_ms = int(ms)
        if self.sink:
            self.sink.set_delay(self.audio_delay_ms)
        if self.video_delay_us != old_video:
            # Debounce: slider drags fire many changes; send the final value once.
            if self._vdly_timer:
                self._vdly_timer.cancel()
            self._vdly_timer = threading.Timer(0.25, self._send_video_delay)
            self._vdly_timer.daemon = True
            self._vdly_timer.start()

    def _send_video_delay(self) -> None:
        if self._stop.is_set() or not self._streaming.is_set() or not self.sock:
            return
        try:
            self.sock.sendto(_rtcp_app(b"VDLY", self.video_delay_us), (self.ip, RTCP_PORT))
            log.info("Sent picture delay %d ms (sync %+d ms)",
                     self.video_delay_us // 1000, self.sync_ms)
        except OSError:
            log.exception("Could not send picture delay")

    @property
    def running(self) -> bool:
        return not self._stop.is_set()

    # -- websocket --------------------------------------------------------

    def _send(self, payload: dict) -> None:
        self._req_id += 1
        payload["request-id"] = str(self._req_id)
        self.ws.send(json.dumps(payload))

    def _on_message(self, _ws, raw) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        if msg.get("notify") == "authenticate":
            self._send({"request": "authenticate",
                        "param-response": auth_response(msg.get("param-challenge", ""))})
        elif msg.get("response") == "authenticate":
            if msg.get("status") == "200":
                self.on_status("Authenticated, requesting audio...")
                self._send({"request": "set-audio-output",
                            "param-audio-output": "datagram",
                            "param-devname": f"{self.local_ip}:{self.port}"})
            else:
                self._fail(f"Roku rejected authentication ({msg.get('status')} {msg.get('status-msg')})")
        elif msg.get("response") == "set-audio-output":
            if msg.get("status") == "200":
                self._streaming.set()
                log.info("Roku accepted audio output to %s:%s", self.local_ip, self.port)
                if not self.packets:
                    self.on_status("Waiting for audio...")
                threading.Thread(target=self._rtcp_loop, daemon=True, name="rtcp").start()
                threading.Timer(6.0, self._check_audio_arrived).start()
            else:
                self._fail(f"Roku refused audio output ({msg.get('status')} {msg.get('status-msg')})")

    def _check_audio_arrived(self) -> None:
        if not self._stop.is_set() and self.packets == 0:
            log.warning("No RTP packets received on port %s", self.port)
            self.on_status(BLOCKED_HINT)

    def _on_ws_error(self, _ws, err) -> None:
        if not self._stop.is_set():
            self._fail(f"Connection error: {err}")

    def _on_ws_close(self, _ws, *_a) -> None:
        if not self._stop.is_set():
            self._fail("The Roku closed the connection.")

    def _fail(self, text: str) -> None:
        log.error("Session failed: %s", text)
        self.error = text
        self.on_status(text)
        self.stop()

    # -- UDP: RTP in, RTCP out -------------------------------------------

    def _bind_udp(self) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        try:
            s.bind(("0.0.0.0", DEFAULT_RTP_PORT))
        except OSError:
            s.bind(("0.0.0.0", 0))
        s.settimeout(0.5)
        return s

    def _rtcp_loop(self) -> None:
        dest = (self.ip, RTCP_PORT)
        try:
            self.sock.sendto(_rtcp_app(b"VDLY", self.video_delay_us), dest)
            self.sock.sendto(_rtcp_app(b"CVER", 0x30303032), dest)
            log.info("Sent picture delay %d ms (sync %+d ms)",
                     self.video_delay_us // 1000, self.sync_ms)
        except OSError:
            return
        while not self._stop.is_set():
            try:
                self.sock.sendto(_RTCP_RR, dest)
            except OSError:
                return
            self._stop.wait(2.0 + random.random())

    def _rtp_loop(self) -> None:
        dec = av.CodecContext.create("opus", "r")
        dec.sample_rate = SAMPLE_RATE
        dec.layout = "stereo"
        last_seq: Optional[int] = None
        announced = False
        decode_errors = 0
        while not self._stop.is_set():
            try:
                data, _addr = self.sock.recvfrom(4096)
            except socket.timeout:
                if announced and time.time() - self.last_packet > 3:
                    self.on_status("No audio from the Roku (is something playing?)")
                    announced = False
                continue
            except OSError:
                break
            payload, seq = _parse_rtp(data)
            if payload is None:
                continue
            if last_seq is not None:
                delta = (seq - last_seq) & 0xFFFF
                if delta == 0 or delta > 0x8000:
                    continue  # duplicate or late packet
                self.lost += delta - 1
            last_seq = seq
            self.packets += 1
            self.last_packet = time.time()
            if not announced:
                self.on_status("Listening")
                announced = True
            try:
                for frame in dec.decode(av.Packet(payload)):
                    self.sink.push(_frame_to_pcm(frame))
            except Exception:
                decode_errors += 1
                if decode_errors <= 5:
                    log.exception("Opus decode failed (packet %d)", self.packets)
                continue


def _parse_rtp(data: bytes) -> tuple[Optional[bytes], int]:
    if len(data) < 12 or (data[0] >> 6) != 2 or (data[1] & 0x7F) != PAYLOAD_TYPE:
        return None, 0
    cc = data[0] & 0x0F
    off = 12 + 4 * cc
    if data[0] & 0x10:  # header extension
        if len(data) < off + 4:
            return None, 0
        off += 4 + 4 * struct.unpack(">H", data[off + 2:off + 4])[0]
    end = len(data)
    if data[0] & 0x20:  # padding
        end -= data[-1]
    if end <= off:
        return None, 0
    seq = struct.unpack(">H", data[2:4])[0]
    return data[off:end], seq


def _frame_to_pcm(frame) -> np.ndarray:
    arr = frame.to_ndarray()
    ch = len(frame.layout.channels)
    if frame.format.is_planar:
        pcm = arr.T
    else:
        pcm = arr.reshape(-1, ch)
    if pcm.dtype != np.float32:
        if np.issubdtype(pcm.dtype, np.integer):
            pcm = pcm.astype(np.float32) / np.iinfo(pcm.dtype).max
        else:
            pcm = pcm.astype(np.float32)
    if ch == 1:
        pcm = np.repeat(pcm, 2, axis=1)
    elif ch > 2:
        pcm = pcm[:, :2]
    return np.ascontiguousarray(pcm)
