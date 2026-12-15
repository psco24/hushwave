# Hushwave

**Listen to your Roku TV through your computer**, for Windows and macOS.

Hushwave does what "private listening" does in the Roku phone app: the TV goes quiet and its sound plays on your laptop, through headphones, Bluetooth or the speakers. It's handy late at night, or when your phone is already busy with other Bluetooth devices. It also has a small remote for the TV.

> Not affiliated with or endorsed by Roku, Inc. Roku is a trademark of Roku, Inc.
> Hushwave is an independent, unofficial app that works *with* Roku TVs and players.

## Download

Get the latest version from the [Releases page](https://github.com/psco24/hushwave/releases):

| Computer | File |
|---|---|
| Windows 10 / 11 | `Hushwave.exe` |
| Mac with Apple silicon (M1 and later) | `Hushwave-macOS-AppleSilicon.zip` |
| Mac with an Intel processor | `Hushwave-macOS-Intel.zip` |

**Apple Silicon Mac, but no Apple Silicon file in the release?** Download the Intel version instead. It runs on Apple Silicon Macs through Apple's Rosetta translation; the first time you open it, your Mac offers to install Rosetta if it isn't already there.

### First run on Windows

1. Windows may say **"Windows protected your PC"**, because the app isn't signed by a paid certificate. Click **More info**, then **Run anyway**.
2. When Windows Firewall asks, **allow Hushwave** (tick both Private and Public). The TV's sound can't reach the app without this.
   If you clicked Cancel by mistake, open *Windows Security › Firewall & network protection › Allow an app through firewall* and allow Hushwave.

### First run on a Mac

1. Unzip the download and move **Hushwave** to *Applications*.
2. The first time you open it, macOS will say it can't check the app for malicious software. Open *System Settings › Privacy & Security*, scroll down and click **Open Anyway**.
3. When macOS asks to let Hushwave **find devices on your local network**, click **Allow**. If you clicked Don't Allow by mistake, turn it on under *System Settings › Privacy & Security › Local Network*.

## Using it

1. Your computer and the TV must be on **the same Wi-Fi network**.
2. Pick your TV from the list. It's found automatically; if it isn't, click **+ IP** and type the address shown on the TV under *Settings › Network › About*.
3. Click **Start listening**. The TV's speakers go quiet and the sound plays on your computer.

**Lip sync.** If voices don't match lips, move the **Lip sync** slider until they do:

- Move **left** (audio earlier) if the sound is late.
- Move **right** (audio later) if the sound is early.
- The **− / +** buttons and the **[ ]** keys move it 10 ms at a time; **Shift + [ ]** moves 50 ms.
- You can also type an exact number.
- Double-click the slider to reset it.

The setting is remembered separately for each pair of headphones or speakers.

**Remote.** Use the on-screen buttons, or the keyboard:
- Arrow keys move.
- Enter = OK.
- Backspace (delete on a Mac) = Back.
- Space = Play/Pause.

## Run from source

Needs Python 3.10 or newer.

```
python -m pip install -r requirements.txt
python roku_listen.pyw
```

## Build it yourself

```
python -m pip install -r requirements-build.txt
python build.py
```

This makes `dist/Hushwave.exe` on Windows, or `dist/Hushwave.app` plus a zip on a Mac. Each system builds its own version; an Intel Mac can also build the Apple Silicon one (see the notes at the top of `build.py`).

GitHub builds all three automatically (see `.github/workflows/build.yml`):

- **Every push:** the files are attached to the workflow run under *Artifacts*.
- **A version tag** (`git tag v1.0.0 && git push --tags`): a draft Release is created with the files attached. Review it on GitHub and press Publish.

## How it works

The app speaks the same network protocol as the Roku phone app's private listening:

1. It finds the TV with SSDP and authenticates over the TV's ECP WebSocket.
2. It asks the TV to send its sound as an Opus RTP stream to this computer.
3. It plays the stream with a small, self-correcting buffer.
4. It asks the TV to hold its picture back slightly so the sound has time to arrive.

The protocol details come from the open-source RPListening project, originally by wseemann (a copy remains at [runz0rd/RPListening](https://github.com/runz0rd/RPListening)).

Things to know:
- It's only been tested on one TCL Roku TV so far, and the Mac version is new.
- Roku could change the protocol in a software update, which would break the app until it's updated.

## Licence

GPL-3.0. See [LICENSE](LICENSE). You're free to use, share and change it; if you share a changed version, share its source code too.
