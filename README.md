# edgeshare

**One mouse and keyboard for your Linux laptop and your Android tablet, over Wi-Fi.**

Push the cursor off the right edge of the laptop screen and it continues on the tablet.
Push it off the tablet's left edge and it comes back to the laptop at the same height.
Your keyboard follows the cursor, and **Ctrl + scroll wheel** pinch-zooms on the tablet
(maps, photos, games like Clash of Clans).

Windows has this (Xiaomi Interconnectivity, Samsung Multi Control), and Linux has
Barrier / Deskflow / Input Leap for PC-to-PC, but none of those can drive an Android
tablet from Linux. edgeshare does.

- **Nothing to install on the tablet:** it uses Android's built-in *Wireless debugging*.
- **No cable:** everything goes over Wi-Fi.
- **Low latency:** about 5–7 ms one way on a good network; the tablet spends about 0.1 ms per event.
- **Send files to the tablet:** drag local files from your Linux file manager and drop them on the **Send to tablet** target at the right edge.

Developed and tested on a Xiaomi Pad 7 (Android 16, HyperOS) with Ubuntu 22.04 on Xorg.
It should work on most Android 11+ tablets.

## How it works

1. A shell running on the tablet through Wireless debugging (`adb shell`) opens `/dev/uhid`, which
   the shell user is allowed to write, and creates a virtual USB mouse, USB keyboard and 2-finger touchscreen. Android
   treats them like real plugged-in devices, and they disappear when edgeshare exits.
2. On the laptop, edgeshare watches the cursor. When it hits the right edge, edgeshare grabs the
   mouse and keyboard (X11) and streams movement, clicks, scrolling and keys to the virtual devices.
3. To know when you reach the tablet's left edge, edgeshare predicts the tablet cursor position
   from the movements it sent, and corrects it with the real position that Android reports in
   `dumpsys input` (about twice a second, faster near the edge). It only switches back when a recent
   real reading confirms you are at the edge, and it learns the tablet's pointer gain as it goes.
4. Ctrl + scroll sends a real two-finger pinch at the cursor through the virtual touchscreen,
   so zoom works in any app that supports pinch.
5. A small keepalive every 20 ms stops the tablet's Wi-Fi from dozing while you use it, which
   halves the latency spikes.

## Requirements

- Linux with an **Xorg** session. On Ubuntu: log out, click your name, use the gear icon and
  choose **"Ubuntu on Xorg"**. Wayland doesn't let programs see or move the cursor at the screen edge.
- Python 3 (preinstalled on Ubuntu)
- For file drops, GTK 3 and its Python bindings (Ubuntu packages `python3-gi` and `gir1.2-gtk-3.0`)
- `adb` 30+ (Android platform-tools; the copy that ships with scrcpy also works)
- An Android 11+ tablet on the **same Wi-Fi** as the laptop

## Setup

### On the tablet, once

1. **Settings → About** → tap the build/OS version 7 times to unlock Developer options.
2. **Developer options** → turn on **Wireless debugging**.
   On Xiaomi/HyperOS, also turn on **USB debugging (Security settings)**, which is needed for input.
3. Tap **Wireless debugging → Pair device with pairing code**.

### On the laptop, once

```bash
adb pair <IP:PORT shown in the pairing popup> <6-digit code>
git clone https://github.com/Indiresh07/edgeshare && cd edgeshare
./install.sh            # copies edgeshare to ~/.local/bin/share
```

## Usage

```bash
share
```

| Action | How |
|---|---|
| Go to the tablet | Move the cursor off the laptop's **right** edge |
| Come back | Push off the tablet's **left** edge |
| Zoom in / out | **Ctrl + scroll** up / down |
| Copy files to the tablet | Drag files from Ubuntu Files to **Send to tablet** on the laptop’s right edge and release |
| Force the mouse back | **Ctrl+Alt+Esc** |
| Quit | **Ctrl+C** in the terminal |
| Change tablet speed | `EDGE_SPEED=0.6 share` (default 0.45, higher is faster) |

To send a photo, PDF, or several files together, start dragging the selection toward the right edge. Release over **Send to tablet** to copy, or move away to cancel the edge drop. Open **Download/EdgeShare** in the tablet’s file manager to find the files. After a photo or video is copied, EdgeShare asks Android to index it for gallery apps. The terminal reports progress during long uploads. This gesture accepts local files and leaves the originals in place.

While you move, click, scroll, zoom, or type on the tablet, the file worker yields to input. EdgeShare periodically asks the tablet to acknowledge an input report. During continuous input the uploader allows up to 4 KiB every 40 ms when a recent acknowledgment came back within 20 ms. A slow or missing acknowledgment reduces that budget to 2 KiB every 250 ms. After 180 ms of inactivity it resumes 8 KiB chunks. Returning to the laptop enables 64 KiB chunks. Only one file chunk awaits acknowledgment at a time.

The top 40 px and bottom 20 px of the laptop's right edge never cross, so close buttons and the
top bar stay reachable.

You only pair once. Android switches Wireless debugging off after a reboot or a Wi-Fi change;
turn it back on (tip: add the *Wireless debugging* quick-settings tile under Developer options)
and run `share` again. edgeshare finds the tablet's new port by itself.

### Drag from the tablet to the laptop

Running `share` also opens **Send to laptop** in the tablet browser through the paired ADB connection. Keep EdgeShare running.

1. Put Files and the browser beside each other in tablet split screen.
2. Press and hold a local file in Files, drag it onto **Drop files here**, and release. Cross-app dragging depends on the source app and browser. You can also tap **Choose tablet files**, select files, then tap **Send to laptop** to send the selection or drag an individual filename onto the target.
3. The page confirms the saved name. Find it in `~/Downloads/EdgeShare/` on the laptop. Duplicate names receive a numbered suffix.

## Known limitations

- The tablet is assumed to be to the **right** of the laptop, and only one laptop screen is supported.
- After a pinch, Android hides the mouse cursor until you move the mouse again.
- While edgeshare runs, Android sees a hardware keyboard, so the on-screen keyboard may not pop up.
- Laptop media and brightness keys aren't forwarded to the tablet.
- Phone hotspots add latency spikes; a normal router (5 GHz) works best.
- On some phones `dumpsys input` may report the cursor in a different format. Then returning to
  the laptop relies on the prediction alone, which is less exact.

## License

MIT
