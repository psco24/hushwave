/* Hushwave window.

   In the app, Python (pywebview) provides window.pywebview.api with the calls below,
   each returning a Promise, and sends changes through window.hushwave.emit(kind, data).
   Opened in an ordinary browser with ?preview at the end of the address, the page runs
   on sample data instead, for working on the design.

   Calls:  get_state() ready() rescan() add_device(ip) select_device(ip) forget_device(ip)
           toggle_listening() set_volume(v) refresh_outputs() set_output(name) set_sync(ms)
           press(key) type_text(text, backspaces) launch(app_id) power() set_view(name)
           live_tv() channel(up) guide() tune(number)
   Events: devices {devices, selected, searching}   listen {state, status, stats}
           apps {apps, active, active_name, channel}   icons {icons}
           active {active, active_name, channel}   channels {channels}
           outputs {outputs, output}   sync {sync}   toast {text, bad}

   A Roku's "online" is true, false (not answering) or null (not checked yet). An app's
   "icon" is null while it loads, "" if there is none, or an image address. Listening
   "state" is off, connecting, on, warn (on, but no sound arriving) or error.
   On a Roku TV with an aerial tuner ("live_tv"), "channels" lists its Live TV channels as
   {number, name}, and "channel" is the one on screen, {number, name, programme}, or null
   when the TV isn't showing Live TV. */
"use strict";

const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];

const PREVIEW = new URLSearchParams(location.search).has("preview");
const SYNC_MIN = -1000, SYNC_MAX = 1000, SYNC_STEP = 10, SYNC_BIG_STEP = 50;
const KEY_NAMES = {
  Back: "Back", Home: "Home", Info: "Options", Up: "Up", Down: "Down", Left: "Left",
  Right: "Right", Select: "OK", InstantReplay: "Replay", Rev: "Rewind", Play: "Play/Pause",
  Fwd: "Fast forward", VolumeDown: "TV volume down", VolumeUp: "TV volume up",
  VolumeMute: "Mute", Enter: "Enter",
};

let api = null;
let S = {
  devices: [], selected: null, searching: true,
  listen: { state: "off", status: "Not listening", stats: "" },
  volume: 80, outputs: [], output: "System default", sync: 0,
  apps: [], active: null, active_name: "", view: "listen", version: "", platform: "",
  channels: [], channel: null,
};

/* ------------------------------------------------------------- events -- */

let pickerOffered = false;

window.hushwave = {
  emit(kind, data) {
    switch (kind) {
      case "devices":
        Object.assign(S, data);
        renderDevices(); renderHeader(); renderListen(); renderActive(); renderLive();
        if (!S.apps.length) renderApps();
        // Nothing found on the first search: open the picker, which can add one by address
        if (!S.searching && !S.devices.length && !pickerOffered) {
          pickerOffered = true;
          openSheet(true);
        }
        break;
      case "listen": S.listen = data; renderListen(); renderHeader(); break;
      case "apps": Object.assign(S, data); renderApps(); renderHeader(); renderLive(); break;
      case "icons": updateIcons(data.icons); break;
      case "active": Object.assign(S, data); renderActive(); renderHeader(); renderLive(); break;
      case "channels": S.channels = data.channels; renderNum(); break;
      case "outputs": Object.assign(S, data); renderOutputs(); break;
      case "sync": S.sync = data.sync; renderSync(); break;
      case "toast": toast(data.text, data.bad); break;
    }
  },
};

/* --------------------------------------------------------------- tabs -- */

function showView(name, save = true) {
  const tabs = $$(".tab");
  const index = Math.max(0, tabs.findIndex(t => t.dataset.view === name));
  tabs.forEach((t, i) => t.classList.toggle("active", i === index));
  const view = tabs[index].dataset.view;
  $$(".view").forEach(v => v.classList.toggle("active", v.dataset.view === view));
  $("#tabIndicator").style.translate = `${tabs[index].offsetLeft - 6}px 0`;
  if (save && view !== S.view) {
    S.view = view;
    api.set_view(view);
  }
}

/* ------------------------------------------------------------- header -- */

function selectedDevice() {
  return S.devices.find(d => d.ip === S.selected) || null;
}

function activeApp() {
  // Live TV is on screen under an id of its own (595596), not its id in the app list
  if (!S.active) return null;
  return S.apps.find(a => a.id === S.active) ||
         (S.active_name && S.apps.find(a => a.name === S.active_name)) || null;
}

function activeAppName() {
  if (!S.active) return null;
  const app = activeApp();
  return app ? app.name : S.active_name || null;
}

function isListening() {
  return S.listen.state === "on" || S.listen.state === "warn";
}

function renderHeader() {
  const dev = selectedDevice();
  const dot = $("#chipDot");
  dot.className = "dot";
  document.body.classList.toggle("is-tv", !!(dev && dev.is_tv));
  document.body.classList.toggle("live-tv", !!(dev && dev.live_tv));
  renderKeysNote();
  if (!dev) {
    $("#deviceName").textContent = S.searching ? "Looking for your Roku…" : "Choose your Roku";
    $("#deviceSub").textContent = S.searching ? "Searching your network" :
      S.devices.length ? "Tap to choose one" : "None found yet: tap to add one";
    return;
  }
  $("#deviceName").textContent = dev.name;
  const parts = [dev.room || dev.model];
  if (isListening()) parts.push("Listening");
  else if (dev.online === false) parts.push("Not answering");
  else if (dev.online && activeAppName()) parts.push(activeAppName());
  else if (dev.online && S.apps.length) parts.push("Home screen");
  $("#deviceSub").textContent = parts.filter(Boolean).join(" · ");
  dot.classList.add(isListening() ? "listening" : dev.online === false ? "offline" : "online");
}

/* ------------------------------------------------------------- listen -- */

function renderListen() {
  const { state, status, stats } = S.listen;
  document.body.classList.toggle("listening", isListening());
  document.body.classList.toggle("connecting", state === "connecting");
  const el = $("#listenStatus");
  el.className = "hero-status" + (state === "on" ? " good" : state === "error" || state === "warn" ? " bad" : "");
  el.innerHTML = '<span class="eq"><i></i><i></i><i></i></span>';
  el.append(status || "Not listening");
  $("#listenStats").textContent = stats ||
    (state === "off" ? (selectedDevice() ? "Tap the headphones to start" : "Choose your Roku first") : "");
  $("#listenBtn").title = state === "off" || state === "error" ? "Start listening" : "Stop listening";
}

function setFill(slider) {
  const min = +slider.min, max = +slider.max, v = +slider.value;
  const pct = ((v - min) / (max - min)) * 100;
  if (slider.classList.contains("centered")) {
    const mid = ((0 - min) / (max - min)) * 100;
    slider.style.setProperty("--lo", Math.min(mid, pct) + "%");
    slider.style.setProperty("--hi", Math.max(mid, pct) + "%");
  } else {
    slider.style.setProperty("--lo", "0%");
    slider.style.setProperty("--hi", pct + "%");
  }
}

function renderVolume() {
  const s = $("#volume");
  s.value = S.volume;
  setFill(s);
  $("#volValue").textContent = `${Math.round(S.volume)}%`;
}

function renderSync() {
  const ms = S.sync;
  const s = $("#sync");
  s.value = ms;
  setFill(s);
  $("#syncValue").textContent = ms ? `${ms > 0 ? "+" : "−"}${Math.abs(ms)} ms` : "0 ms";
  $("#syncDesc").textContent =
    ms < 0 ? `Audio ${-ms} ms earlier (the TV picture is held back)` :
    ms > 0 ? `Audio ${ms} ms later` : "No adjustment";
}

let syncTimer = null;
function setSync(ms) {
  // Any whole number of ms: the slider moves in 10s, but a typed value stays exact
  if (!Number.isFinite(ms)) return;
  ms = Math.max(SYNC_MIN, Math.min(SYNC_MAX, Math.round(ms)));
  if (ms === S.sync) return;
  S.sync = ms;
  renderSync();
  clearTimeout(syncTimer);
  syncTimer = setTimeout(() => api.set_sync(S.sync), 60);
}

function renderOutputs() {
  $("#outputName").textContent = S.output;
  const inner = document.createElement("div");
  inner.className = "menu-inner";
  for (const name of ["System default", ...S.outputs]) {
    const b = document.createElement("button");
    b.className = "menu-item" + (name === S.output ? " selected" : "");
    b.innerHTML = '<span></span><svg class="i"><use href="#i-check"/></svg>';
    b.firstChild.textContent = name;
    b.onclick = () => {
      S.output = name;
      api.set_output(name);
      toggleOutputMenu(false);
      renderOutputs();
    };
    inner.append(b);
  }
  $("#outputMenu").replaceChildren(inner);
}

function toggleOutputMenu(open) {
  const btn = $("#outputSelect");
  open = open ?? btn.getAttribute("aria-expanded") !== "true";
  btn.setAttribute("aria-expanded", String(open));
  $("#outputMenu").classList.toggle("open", open);
  if (open) api.refresh_outputs(); // finds headphones connected since the app started
}

/* ------------------------------------------------------------- remote -- */

// Remote commands go one after another, in the order given: typing depends on it.
let remoteChain = Promise.resolve();
function remote(call) {
  remoteChain = remoteChain.then(call).catch(() => {});
}

function flashAll(selector) {
  for (const b of $$(selector)) {
    b.classList.add("flash");
    setTimeout(() => b.classList.remove("flash"), 160);
  }
}

function flash(key) {
  flashAll(`#view-remote [data-key="${key}"]`);
}

function press(key) {
  flash(key);
  remote(() => api.press(key));
}

let typed = "";
function onTyped() {
  const now = $("#typeBox").value;
  let same = 0;
  while (same < typed.length && same < now.length && typed[same] === now[same]) same++;
  const backspaces = typed.length - same, text = now.slice(same);
  typed = now;
  if (backspaces || text) remote(() => api.type_text(text, backspaces));
}

function renderKeysNote() {
  const mac = S.platform === "mac";
  let text = `Keys: arrows · Enter = OK · ${mac ? "delete" : "Backspace"} = Back · Space = Play/Pause`;
  if (liveTv()) text += ` · 0–9 = channel number · ${mac ? "fn ↑ / fn ↓" : "Page Up / Down"} = change channel`;
  $("#keysNote").textContent = text;
}

/* ------------------------------------------------------------ Live TV -- */

const NUM_MAX = 4; // digits in a channel number
let numTyped = "";

function liveTv() {
  const dev = selectedDevice();
  return !!(dev && dev.live_tv);
}

// Channel up/down, the TV button and the guide. Each one switches the TV to Live TV
// first if it's showing something else (Python does that).
function liveCmd(what) {
  flashAll(`[data-live="${what}"]`);
  if (what === "ChannelUp" || what === "ChannelDown") remote(() => api.channel(what === "ChannelUp"));
  else if (what === "guide") remote(() => api.guide());
  else if (what === "live") remote(() => api.live_tv());
}

function renderLive() {
  const dev = selectedDevice();
  const away = dev && dev.online === false;
  const c = away ? null : S.channel;
  const num = $("#liveNum");
  num.classList.toggle("off", !c);
  if (c) {
    num.textContent = c.number;
    $("#liveName").textContent = c.name || `Channel ${c.number}`;
    $("#liveProg").textContent = c.programme || "";
  } else {
    num.innerHTML = '<svg class="i"><use href="#i-live"/></svg>';
    $("#liveName").textContent = away ? `${dev.name} isn't answering` : "Not watching Live TV";
    $("#liveProg").textContent = away ? "" : "These buttons switch the TV to it";
  }
}

function channelName(number) {
  const c = S.channels.find(x => x.number === number);
  return c ? c.name || `Channel ${number}` : null;
}

function openNumSheet(open) {
  const sheet = $("#numSheet");
  if (open && !sheet.classList.contains("open")) {
    numTyped = "";
    renderNum();
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
  }
  sheet.classList.toggle("open", open);
  $("#numBackdrop").classList.toggle("open", open);
}

function renderNum() {
  $("#numDigits").textContent = numTyped;
  $("#numGo").disabled = !numTyped;
  const match = $("#numMatch");
  match.className = "num-match";
  const name = numTyped ? channelName(numTyped) : null;
  if (!numTyped) {
    match.textContent = "Type a channel number";
  } else if (name) {
    match.textContent = name;
    match.classList.add("found");
  } else if (!S.channels.length) {
    match.textContent = ""; // no channel list (yet): the TV will know
  } else if (numTyped.length < NUM_MAX && S.channels.some(x => x.number.startsWith(numTyped))) {
    match.textContent = `No channel ${numTyped} · keep typing`;
  } else {
    match.textContent = `No channel ${numTyped} on this TV`;
    match.classList.add("none");
  }
}

function typeDigit(d) {
  flashAll(`.keypad [data-digit="${d}"]`);
  if (numTyped.length >= NUM_MAX) return;
  numTyped += d;
  renderNum();
}

function deleteDigit() {
  flashAll("#numDel");
  numTyped = numTyped.slice(0, -1);
  renderNum();
}

function goToChannel() {
  if (!numTyped) return;
  const number = numTyped, name = channelName(number);
  openNumSheet(false);
  toast(name ? `Going to ${number} ${name}` : `Going to channel ${number}`);
  remote(() => api.tune(number));
}

/* --------------------------------------------------------------- apps -- */

function iconInto(holder, app) {
  holder.classList.toggle("loading", !!app && app.icon === null);
  holder.replaceChildren();
  if (app && app.icon === null) return; // still loading: a shimmer
  const letter = () => {
    const span = document.createElement("span");
    span.className = "letter";
    span.textContent = (app && app.name ? app.name.trim()[0] : "?").toUpperCase();
    holder.replaceChildren(span);
  };
  if (!app || !app.icon) return letter();
  const img = new Image();
  img.alt = "";
  img.decoding = "async";
  img.onerror = letter;
  img.src = app.icon;
  holder.append(img);
}

function renderApps() {
  const grid = $("#appGrid");
  const q = $("#appSearch").value.trim().toLowerCase();
  const list = S.apps.filter(a => !q || a.name.toLowerCase().includes(q));
  grid.replaceChildren();
  const current = activeApp();
  list.forEach((app, i) => {
    const b = document.createElement("button");
    b.className = "app-tile" + (app === current ? " current" : "");
    b.dataset.id = app.id;
    b.style.animationDelay = `${Math.min(i, 16) * 22}ms`;
    b.title = `Open ${app.name}`;
    const icon = document.createElement("span");
    icon.className = "app-icon";
    iconInto(icon, app);
    const name = document.createElement("span");
    name.className = "app-name";
    name.textContent = app.name;
    b.append(icon, name);
    b.onclick = () => {
      remote(() => api.launch(app.id));
      toast(`Opening ${app.name}…`);
    };
    grid.append(b);
  });
  if (!list.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    const dev = selectedDevice();
    empty.textContent = S.apps.length ? "No apps match that search." :
      !dev ? "Choose a Roku to see its apps." :
      dev.online === false ? `${dev.name} isn't answering.` : "Loading your apps…";
    grid.append(empty);
  }
  renderActive();
}

function updateIcons(icons) {
  for (const app of S.apps) {
    if (icons[app.id] !== undefined) app.icon = icons[app.id];
  }
  for (const tile of $$(".app-tile")) {
    const app = S.apps.find(a => a.id === tile.dataset.id);
    if (app) iconInto($(".app-icon", tile), app);
  }
  renderActive();
}

function renderActive() {
  const dev = selectedDevice();
  const app = activeApp();
  const holder = $("#nowIcon");
  const symbol = id => {
    holder.classList.remove("loading");
    holder.innerHTML = `<svg class="i now-symbol"><use href="#${id}"/></svg>`;
  };
  if (!dev || dev.online === false) {
    $("#nowName").textContent = !dev ? "No Roku chosen" : `${dev.name} isn't answering`;
    symbol("i-tv");
  } else if (S.active) {
    const name = activeAppName() || (S.channel ? "Live TV" : "An app");
    $("#nowName").textContent = S.channel ? `${name} · ${S.channel.number} ${S.channel.name}` : name;
    if (app) iconInto(holder, app); else symbol("i-tv");
  } else {
    $("#nowName").textContent = "Home screen";
    symbol("i-home");
  }
  $$(".app-tile").forEach(t => t.classList.toggle("current", !!app && t.dataset.id === app.id));
}

/* --------------------------------------------------------- Roku picker -- */

function openSheet(open) {
  $("#deviceSheet").classList.toggle("open", open);
  $("#sheetBackdrop").classList.toggle("open", open);
  if (!open) $("#addIpForm").hidden = true;
}

function chooseDevice(d) {
  if (d.ip !== S.selected) {
    S.selected = d.ip;
    S.apps = [];
    S.active = null;
    S.channels = [];
    S.channel = null;
    api.select_device(d.ip);
    renderDevices(); renderHeader(); renderApps(); renderListen(); renderLive();
  }
  setTimeout(() => openSheet(false), 260);
}

function renderDevices() {
  const list = $("#deviceList");
  list.replaceChildren();
  S.devices.forEach((d, i) => {
    const card = document.createElement("div");
    card.className = "device-card" + (d.ip === S.selected ? " selected" : "") +
      (d.online === false ? " offline" : "");
    card.setAttribute("role", "button");
    card.tabIndex = 0;
    card.style.animationDelay = `${i * 40}ms`;
    card.innerHTML = `
      <span class="dc-art"><svg class="i"><use href="#${d.is_tv ? "i-tv" : "i-stick"}"/></svg><span class="dot"></span></span>
      <span class="dc-text"><span class="dc-name"></span><span class="dc-meta"></span><span class="dc-badges"></span></span>
      <span class="dc-check"><svg class="i"><use href="#i-check"/></svg></span>`;
    $(".dot", card).classList.add(d.online === false ? "offline" : d.online ? "online" : "unknown");
    $(".dc-name", card).textContent = d.name;
    $(".dc-meta", card).textContent = [d.room, d.model].filter(Boolean).join(" · ");
    const badges = $(".dc-badges", card);
    const badge = (text, cls = "") => {
      const s = document.createElement("span");
      s.className = "badge " + cls;
      s.textContent = text;
      badges.append(s);
    };
    if (d.online === false) badge("Not answering", "bad");
    if (d.private_listening === true) badge("Private listening", "good");
    else if (d.private_listening === false) badge("No private listening", "bad");
    badge(d.ip);
    if (d.online === false && !(d.ip === S.selected && isListening())) {
      const forget = document.createElement("button");
      forget.className = "dc-forget";
      forget.title = `Forget ${d.name}`;
      forget.innerHTML = '<svg class="i"><use href="#i-close"/></svg>';
      forget.onclick = e => {
        e.stopPropagation();
        S.devices = S.devices.filter(x => x.ip !== d.ip);
        if (S.selected === d.ip) S.selected = null;
        api.forget_device(d.ip);
        renderDevices(); renderHeader();
      };
      card.append(forget);
    }
    card.onclick = () => chooseDevice(d);
    card.onkeydown = e => {
      if (e.target === card && (e.key === "Enter" || e.key === " ")) {
        e.preventDefault();
        chooseDevice(d);
      }
    };
    list.append(card);
  });
  if (!S.devices.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = S.searching ? "Searching your network…" :
      "No Roku found. Is it on the same Wi-Fi as this computer? You can also add it by its IP address.";
    list.append(empty);
  }
  $("#rescanBtn").classList.toggle("busy", !!S.searching);
}

/* -------------------------------------------------------------- toast -- */

let toastTimer = null;
function toast(text, bad = false) {
  const t = $("#toast");
  t.textContent = text;
  t.classList.toggle("bad", !!bad);
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), bad ? 4500 : 2200);
}

/* ------------------------------------------------------------ wiring -- */

function wire() {
  $$(".tab").forEach(t => t.onclick = () => showView(t.dataset.view));
  $("#deviceChip").onclick = () => openSheet(true);
  $("#sheetClose").onclick = () => openSheet(false);
  $("#sheetBackdrop").onclick = () => openSheet(false);
  $("#rescanBtn").onclick = () => {
    S.searching = true;
    renderDevices();
    api.rescan();
  };
  $("#addIpBtn").onclick = () => {
    const f = $("#addIpForm");
    f.hidden = !f.hidden;
    if (!f.hidden) $("#ipInput").focus();
  };
  $("#addIpForm").onsubmit = async e => {
    e.preventDefault();
    const ip = $("#ipInput").value.trim();
    if (!ip) return;
    const button = $("#addIpForm button");
    button.disabled = true;
    try {
      const r = await api.add_device(ip);
      if (r && r.ok) {
        $("#ipInput").value = "";
        $("#addIpForm").hidden = true;
        setTimeout(() => openSheet(false), 300);
      } else {
        toast((r && r.error) || `No Roku answered at ${ip}`, true);
      }
    } finally {
      button.disabled = false;
    }
  };
  $("#powerBtn").onclick = () => remote(() => api.power());

  $("#listenBtn").onclick = async () => {
    const r = await api.toggle_listening();
    if (r && r.need_device) openSheet(true);
  };
  $("#volume").oninput = e => {
    S.volume = +e.target.value;
    renderVolume();
    api.set_volume(S.volume);
  };
  $("#outputSelect").onclick = () => toggleOutputMenu();
  $("#sync").oninput = e => setSync(+e.target.value);
  $("#sync").ondblclick = () => setSync(0);
  $("#syncMinus").onclick = () => setSync(S.sync - SYNC_STEP);
  $("#syncPlus").onclick = () => setSync(S.sync + SYNC_STEP);
  $("#syncValue").onclick = () => {
    const box = $("#syncInput");
    box.value = S.sync;
    $("#syncValue").hidden = true;
    box.hidden = false;
    box.focus();
    box.select();
  };
  const closeSyncInput = keep => {
    const box = $("#syncInput");
    if (box.hidden) return;
    const typed = box.value.trim().replace("\u2212", "-");
    if (keep && typed !== "") setSync(+typed);
    box.hidden = true;
    $("#syncValue").hidden = false;
  };
  $("#syncInput").addEventListener("keydown", e => {
    if (e.key === "Enter") { e.preventDefault(); closeSyncInput(true); }
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeSyncInput(false); }
  });
  $("#syncInput").addEventListener("blur", () => closeSyncInput(true));

  $$("[data-key]").forEach(b => b.addEventListener("click", () => press(b.dataset.key)));
  $("#typeBox").addEventListener("input", onTyped);
  $("#typeBox").addEventListener("keydown", e => {
    if (e.key === "Enter") {
      e.preventDefault();
      remote(() => api.press("Enter"));
    }
  });
  $("#appSearch").addEventListener("input", renderApps);

  $$("[data-live]").forEach(b => b.addEventListener("click", () => liveCmd(b.dataset.live)));
  $("#numBtn").onclick = () => openNumSheet(true);
  $("#numClose").onclick = () => openNumSheet(false);
  $("#numBackdrop").onclick = () => openNumSheet(false);
  $$("[data-digit]").forEach(b => b.addEventListener("click", () => typeDigit(b.dataset.digit)));
  $("#numDel").onclick = deleteDigit;
  $("#numGo").onclick = goToChannel;

  document.addEventListener("keydown", e => {
    if (e.key === "Escape") { openSheet(false); openNumSheet(false); toggleOutputMenu(false); return; }
    const t = e.target;
    if (t instanceof HTMLInputElement && t.type !== "range") return; // typing in a box
    if ($("#deviceSheet").classList.contains("open")) return;
    const plain = !e.ctrlKey && !e.metaKey && !e.altKey;
    if ($("#numSheet").classList.contains("open")) {
      if (/^[0-9]$/.test(e.key) && plain) typeDigit(e.key);
      else if (e.key === "Backspace") deleteDigit();
      else if (e.key === "Enter") goToChannel();
      else if (e.key !== " ") return; // (Space would press the button last clicked)
      e.preventDefault();
      return;
    }
    if (plain && liveTv()) {
      if (/^[0-9]$/.test(e.key)) {
        e.preventDefault();
        openNumSheet(true);
        typeDigit(e.key);
        return;
      }
      if (e.key === "PageUp" || e.key === "PageDown") {
        e.preventDefault();
        liveCmd(e.key === "PageUp" ? "ChannelUp" : "ChannelDown");
        return;
      }
    }
    const keys = { ArrowUp: "Up", ArrowDown: "Down", ArrowLeft: "Left", ArrowRight: "Right",
                   Enter: "Select", Backspace: "Back", " ": "Play" };
    if (keys[e.key] && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      if (t instanceof HTMLElement) t.blur();
      press(keys[e.key]);
      return;
    }
    const nudge = { "[": -SYNC_STEP, "]": SYNC_STEP, "{": -SYNC_BIG_STEP, "}": SYNC_BIG_STEP }[e.key];
    if (nudge) { e.preventDefault(); setSync(S.sync + nudge); return; }
    if ((e.ctrlKey || e.metaKey) && ["1", "2", "3"].includes(e.key)) {
      e.preventDefault();
      showView(["listen", "remote", "apps"][+e.key - 1]);
    }
  });
  window.addEventListener("resize", () => showView(S.view, false));
}

/* ------------------------------------------------- preview (no Python) -- */

class PreviewBackend {
  constructor(data) {
    this.d = data;
    this.stats = null;
    const live = data.apps.find(a => a.name === "Live TV");
    this.liveId = live ? live.id : LIVE_ID;
  }
  emit(kind, data) { window.hushwave.emit(kind, data); }
  later(ms, fn) { setTimeout(fn, ms); }

  async get_state() {
    const d = this.d;
    this.later(800, () => this.emit("devices", { devices: d.devices, selected: d.selected, searching: false }));
    this.later(1100, () => this.emit("apps", {
      apps: d.apps.map(a => ({ ...a, icon: null })), active: d.active, active_name: d.active_name || "",
      channel: d.channel || null }));
    this.later(1700, () => this.emit("icons", {
      icons: Object.fromEntries(d.apps.map(a => [a.id, a.icon || ""])) }));
    this.later(1300, () => this.emit("channels", { channels: d.channels || [] }));
    return {
      devices: [], selected: null, searching: true,
      listen: { state: "off", status: "Not listening", stats: "" },
      volume: d.volume, outputs: d.outputs, output: d.output, sync: d.sync,
      apps: [], active: null, active_name: "", channels: [], channel: null, view: "listen",
      version: "Hushwave (preview)", platform: /Mac/.test(navigator.platform) ? "mac" : "windows",
    };
  }
  async ready() {}
  async rescan() {
    this.later(1500, () => this.emit("devices", { devices: this.d.devices, selected: S.selected, searching: false }));
  }
  async add_device(ip) {
    await new Promise(r => setTimeout(r, 700));
    if (this.d.devices.some(x => x.ip === ip)) {
      this.emit("devices", { devices: this.d.devices, selected: ip, searching: false });
      return { ok: true };
    }
    return { ok: false, error: `No Roku answered at ${ip}. Check the address, and that this computer is on the same network.` };
  }
  async select_device(ip) { this.d.selected = ip; }
  async forget_device(ip) { this.d.devices = this.d.devices.filter(x => x.ip !== ip); }
  async toggle_listening() {
    if (S.listen.state !== "off" && S.listen.state !== "error") {
      clearInterval(this.stats);
      this.emit("listen", { state: "off", status: "Not listening", stats: "" });
      return {};
    }
    const dev = selectedDevice();
    if (!dev) return { need_device: true };
    if (dev.online === false) {
      this.emit("listen", { state: "error", status: "Connection error: timed out", stats: "" });
      return {};
    }
    this.emit("listen", { state: "connecting", status: `Connecting to ${dev.name}…`, stats: "" });
    this.later(700, () => this.emit("listen", { state: "connecting", status: "Authenticated, requesting audio…", stats: "" }));
    this.later(1500, () => {
      let lost = 0;
      const tick = () => {
        if (Math.random() < 0.05) lost++;
        const buf = 58 + Math.round(Math.random() * 9) + Math.max(0, S.sync);
        this.emit("listen", { state: "on", status: "Listening",
                              stats: `192.168.0.20 · buffer ${buf} ms · lost ${lost} · glitches 0` });
      };
      tick();
      this.stats = setInterval(tick, 1000);
    });
    return {};
  }
  async set_volume(v) {}
  async refresh_outputs() {}
  async set_output(name) {}
  async set_sync(ms) {}
  async press(key) { toast(`Remote: ${KEY_NAMES[key] || key}`); }
  async type_text(text, backspaces) {}
  async launch(id) {
    if (id === this.liveId) return this.live_tv();
    if (S.channel) this.d.lastChannel = S.channel;
    this.d.channel = null;
    this.later(900, () => this.emit("active", { active: id, active_name: "", channel: null }));
  }
  async power() { toast("TV power"); }
  showChannel(c) {
    const shows = SAMPLE_PROGRAMMES;
    this.d.channel = { ...c, programme: shows[parseInt(c.number, 10) % shows.length] };
    this.later(700, () => this.emit("active", { active: this.liveId, active_name: "Live TV",
                                                channel: this.d.channel }));
  }
  async live_tv() {
    const list = this.d.channels || [];
    if (!S.channel && list.length) this.showChannel(this.d.lastChannel || list[0]);
  }
  async channel(up) {
    const list = this.d.channels || [];
    if (!S.channel) return this.live_tv();
    const i = list.findIndex(c => c.number === S.channel.number);
    this.showChannel(list[(i + (up ? 1 : list.length - 1)) % list.length]);
  }
  async guide() { await this.live_tv(); toast("Remote: Guide"); }
  async tune(number) {
    const c = (this.d.channels || []).find(x => x.number === number);
    if (c) this.showChannel(c);
  }
  async set_view(name) {}
}

const LIVE_ID = "1"; // Live TV in the sample apps
const SAMPLE_PROGRAMMES = ["Evening News", "Quiz Night", "Wildlife Hour", "Kitchen Rescue",
                           "The Late Film", "Weekend Football", "Garden Makeover"];
const SAMPLE = {
  devices: [
    { ip: "192.168.0.10", name: "Living Room TV", room: "Living room", model: "Roku TV",
      online: true, private_listening: true, is_tv: true, live_tv: true },
  ],
  selected: "192.168.0.10",
  apps: ["Live TV", "Netflix", "YouTube", "Prime Video", "Disney Plus", "Spotify Music"]
    .map((name, i) => ({ id: String(i + 1), name, icon: "" })),
  active: LIVE_ID,
  channels: [["1", "One HD"], ["2", "Two HD"], ["3", "Three"], ["4", "Four"], ["5", "Five"],
             ["6", "Six"], ["8", "City TV"], ["9", "Arts HD"], ["10", "Drama Plus"],
             ["11", "Mix"], ["12", "Real Lives"], ["13", "Comedy Gold"], ["16", "Shopping"],
             ["20", "History"], ["23", "Food"], ["26", "Travel"], ["101", "One HD"],
             ["201", "Kids Club"], ["231", "News Now"]].map(([number, name]) => ({ number, name })),
  channel: { number: "12", name: "Real Lives", programme: "Kitchen Rescue" },
  outputs: ["Speakers", "Headphones"], output: "Speakers", volume: 80, sync: 0,
};

/* -------------------------------------------------------------- start -- */

function waitForPython() {
  return new Promise(resolve => {
    const api = window.pywebview && window.pywebview.api;
    if (api && api.get_state) return resolve(api);
    window.addEventListener("pywebviewready", () => resolve(window.pywebview.api), { once: true });
  });
}

async function previewBackend() {
  let data = SAMPLE;
  try {
    const r = await fetch("preview-data.json", { cache: "no-store" });
    if (r.ok) data = await r.json();
  } catch (_) {}
  return new PreviewBackend(data);
}

async function start() {
  wire();
  api = PREVIEW ? await previewBackend() : await waitForPython();
  Object.assign(S, await api.get_state());
  $("#footnote").textContent = `${S.version || "Hushwave"} · Not affiliated with Roku, Inc.`;
  renderHeader(); // and the keys note
  renderListen();
  renderVolume();
  renderSync();
  renderOutputs();
  renderDevices();
  renderApps();
  renderLive();
  renderNum();
  showView(S.view, false);
  document.body.classList.add("ready");
  api.ready(); // changes from now on arrive as events
}

document.addEventListener("DOMContentLoaded", start);
