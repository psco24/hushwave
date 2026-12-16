# Hushwave

**Listen to your Roku TV through your computer**, for Windows and macOS.

Hushwave does what "private listening" does in the Roku phone app: the TV goes quiet and its sound plays on your laptop, through headphones, Bluetooth or the speakers. It's handy late at night, or when your phone is already busy with other Bluetooth devices. It's also a remote for the TV, and opens the TV's apps.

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
3. Hushwave's window uses **Microsoft Edge WebView2**, which comes with Windows 11 and up-to-date Windows 10. If a PC doesn't have it, Hushwave offers to open Microsoft's download page; install the *Evergreen Bootstrapper*, then open Hushwave again.

### First run on a Mac

1. Unzip the download and move **Hushwave** to *Applications*.
2. The first time you open it, macOS will say it can't check the app for malicious software. Open *System Settings › Privacy & Security*, scroll down and click **Open Anyway**.
3. When macOS asks to let Hushwave **find devices on your local network**, click **Allow**. If you clicked Don't Allow by mistake, turn it on under *System Settings › Privacy & Security › Local Network*.

## Using it

1. Your computer and the TV must be on **the same Wi-Fi network**.
2. Hushwave finds your Roku by itself. To choose another one, click the Roku's name at the top. If yours isn't listed, click **Add by IP address** and type the address shown on the TV under *Settings › Network › About*.
3. Click the **headphones**. The TV's speakers go quiet and the sound plays on your computer. **Play through** chooses the headphones or speakers.

Three screens, picked at the bottom of the window (or with Ctrl + 1, 2, 3; ⌘ on a Mac):

- **Listen**: private listening, its volume, where it plays, and lip sync.
- **Remote**: the Roku remote, and **Type on the TV** for filling in a search box on the TV. On a Roku TV, the volume buttons and the power button at the top work the TV itself.
  On a Roku TV with an aerial, the **Live TV** card has channel up and down (**CH**), the **TV** button for Live TV, the **Guide**, and **Channel number**, which shows the channel's name as you type its number. Each one switches the TV to Live TV first, and turns it on if it's in standby. The card also shows the channel and programme on now.
- **Apps**: the apps on your Roku. Click one to open it on the TV. The card at the top shows what's on the TV now.

**Lip sync.** If voices don't match lips, move the **Lip sync** slider until they do:

- Move **left** (audio earlier) if the sound is late.
- Move **right** (audio later) if the sound is early.
- The **− / +** buttons and the **[ ]** keys move it 10 ms at a time; **Shift + [ ]** moves 50 ms.
- Click the number to type an exact value.
- Double-click the slider to reset it.

The setting is remembered separately for each pair of headphones or speakers.

**Keyboard.** The remote also works from the keyboard:
- Arrow keys move.
- Enter = OK.
- Backspace (delete on a Mac) = Back.
- Space = Play/Pause.
- On a Roku TV with an aerial: number keys go to a channel, and Page Up / Page Down (fn ↑ / fn ↓ on a Mac) change channel.

**Remote or apps don't respond?** On the Roku, open *Settings › System › Advanced system settings › Control by mobile apps* and choose **Default** (**Enabled** on older Roku software). *Limited* blocks the remote buttons, and *Disabled* blocks Hushwave completely.

## Run from source

Needs Python 3.11 or newer.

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

The remote and the apps use the Roku's published External Control Protocol (ECP). The window is a small web page (`ui/`) that [pywebview](https://pywebview.flowrl.com/) shows in the system's own web view.

The protocol details come from the open-source RPListening project, originally by wseemann (a copy remains at [runz0rd/RPListening](https://github.com/runz0rd/RPListening)).

Things to know:
- It's only been tested on one TCL Roku TV so far, and the Mac version is new.
- Roku could change the protocol in a software update, which would break the app until it's updated.

## Licence

GPL-3.0. See [LICENSE](LICENSE). You're free to use, share and change it; if you share a changed version, share its source code too.
