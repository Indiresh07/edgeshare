#!/usr/bin/env python3
"""edgeshare: one mouse + keyboard for this laptop (X11) and an Android tablet.

Move the cursor off the laptop's RIGHT edge -> it continues on the tablet.
Push off the tablet's LEFT edge -> back to the laptop at the same height.
Emergency return: Ctrl+Alt+Esc.
Zoom (pinch) on the tablet: Ctrl + scroll wheel.

Nothing is installed on the tablet: a virtual USB mouse/keyboard is created
through /dev/uhid over the Wireless-debugging adb shell, and removed on exit.
"""
from contextlib import ExitStack

import ctypes as C, ctypes.util, os, queue, re, select, struct, subprocess, sys, threading, time

SPEED = float(os.environ.get("EDGE_SPEED", "0.45"))   # tablet counts per laptop pixel
GAIN = 2.2            # tablet pixels per count; starting guess, learned while running
DEAD_TOP = 40         # px at top/bottom of laptop's right edge that never cross
DEAD_BOTTOM = 20
RETURN_PUSH = 12      # tablet px of push past the left edge before returning
PINCH_STEP = 160      # tablet px the fingers spread/close per scroll notch

# ---------------------------------------------------------------- tablet side
TABLET_SH = r'''
P=/data/local/tmp/edgeshare.pid; F=/data/local/tmp/edgeshare_on; S=/data/local/tmp/edgeshare_slow
[ -f $P ] && kill $(cat $P) 2>/dev/null; rm -f $F $S
( while :; do
    if [ -e $F ] || [ -e $S ]; then
      dumpsys input | grep -o -E 'port=[0-9]+, orientation=[0-9]|MOUSE\) at \([0-9.]+, [0-9.]+\)'
      echo E; if [ -e $F ]; then sleep 0.12; else sleep 0.45; fi
    else sleep 0.2; echo H || exit; fi
  done ) &
echo "$$ $!" > $P
exec 3>/dev/uhid 5>/dev/uhid 6>/dev/uhid
while IFS= read -r l; do
  case $l in
    M*) print -nu3 "${l#M}";;
    C*) print -nu5 "${l#C}";;
    T*) print -nu6 "${l#T}";;
    ON) touch $F; rm -f $S;;
    SLOW) touch $S; rm -f $F;;
    OFF) rm -f $F $S;;
    ACK\ *) echo "$l";;
    PING) echo PONG;;
  esac
done
rm -f $F $S $P
'''

MOUSE_RD = bytes.fromhex(
    "05010902a1010901a100" "05091901290515002501950575018102" "950175038101"
    "05010930093116018026ff7f751095028106" "09381581257f750895018106" "c0c0")
# 2-finger touchscreen (hid-multitouch), no feature reports so it binds instantly
_FINGER = ("0922a102" "0942150025017501950181027507950181 03" "09512 57f750895018102"
           "0501093015 0026ff7f7510950181020931 8102" "c0").replace(" ", "")
TOUCH_RD = bytes.fromhex("050d0904a101" + _FINGER + "050d" + _FINGER +
                         "050d0954150025027508950181 02c0".replace(" ", ""))
KBD_RD = bytes.fromhex(
    "05010906a101050719e029e71500250175019508810295017508810195067508"
    "150026ff00050719002aff008100c0")

# Linux evdev keycode -> USB HID keyboard usage
EV2HID = {30:4,48:5,46:6,32:7,18:8,33:9,34:10,35:11,23:12,36:13,37:14,38:15,50:16,49:17,24:18,
  25:19,16:20,19:21,31:22,20:23,22:24,47:25,17:26,45:27,21:28,44:29,
  2:30,3:31,4:32,5:33,6:34,7:35,8:36,9:37,10:38,11:39,
  28:40,1:41,14:42,15:43,57:44,12:45,13:46,26:47,27:48,43:49,39:51,40:52,41:53,51:54,52:55,53:56,58:57,
  59:58,60:59,61:60,62:61,63:62,64:63,65:64,66:65,67:66,68:67,87:68,88:69,
  99:70,70:71,119:72,110:73,102:74,104:75,111:76,107:77,109:78,106:79,105:80,108:81,103:82,
  69:83,98:84,55:85,74:86,78:87,96:88,79:89,80:90,81:91,75:92,76:93,77:94,71:95,72:96,73:97,82:98,83:99,
  86:100,127:101,113:127,115:128,114:129}
MODS = {29:1,42:2,56:4,125:8,97:16,54:32,100:64,126:128}

def esc(b): return "".join("\\0%03o" % x for x in b)

def uhid_create(name, rd, pid):
    body = name.encode().ljust(128, b"\0") + b"\0" * 128 + \
        struct.pack("<HHIIII", len(rd), 3, 0x1209, pid, 1, 0) + rd
    return struct.pack("<I", 11) + body

class Tablet:
    def __init__(self, serial):
        self.serial = serial
        self.p = subprocess.Popen(["adb", "-s", serial, "shell", "-T", TABLET_SH],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, bufsize=1)
        self.lock = threading.Lock()
        self.pong = threading.Event()
        self.last_input = 0.0
        self.next_sample = 0.0
        self.input_ack = (0.0, float("inf"))
        self.on_pos = None
        self.mods = 0; self.held = []
        threading.Thread(target=self._reader, daemon=True).start()
        self.line("M" + esc(uhid_create("edgeshare-mouse", MOUSE_RD, 0x7ab1)))
        self.line("C" + esc(uhid_create("edgeshare-kbd", KBD_RD, 0x7ab2)))
        self.line("T" + esc(uhid_create("edgeshare-touch", TOUCH_RD, 0x7ab3)))

    def line(self, s, input_report=False):
        try:
            with self.lock:
                if input_report:
                    now = time.monotonic()
                    self.last_input = now
                    if now >= self.next_sample:
                        # The echo follows the HID write on the same ordered shell.
                        s += f"\nACK {now}"
                        self.next_sample = now + 0.15
                self.p.stdin.write(s + "\n"); self.p.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            print("edgeshare: lost connection to the tablet", file=sys.stderr)
            os._exit(1)

    def _reader(self):
        orient, pos = None, None
        for l in self.p.stdout:
            l = l.strip()
            if l == "PONG": self.pong.set()
            elif l.startswith("ACK "):
                sent = float(l[4:])
                self.input_ack = (sent, time.monotonic() - sent)
            elif l.startswith("port="): orient = int(l[-1])
            elif l.startswith("MOUSE") and pos is None:
                m = re.search(r"\(([\d.]+), ([\d.]+)\)", l)
                pos = (float(m.group(1)), float(m.group(2)))
            elif l == "E":
                if pos and orient is not None and self.on_pos: self.on_pos(orient, pos)
                pos = None
        print("edgeshare: tablet connection closed", file=sys.stderr)
        os._exit(1)

    def mouse(self, dx=0, dy=0, buttons=0, wheel=0):
        dx = max(-32767, min(32767, int(dx))); dy = max(-32767, min(32767, int(dy)))
        self.line("M" + esc(struct.pack("<IHBhhb", 12, 6, buttons, dx, dy, wheel)), input_report=True)

    def key(self, code, down):
        if code in MODS:
            bit = MODS[code]
            self.mods = (self.mods | bit) if down else (self.mods & ~bit)
        else:
            u = EV2HID.get(code)
            if u is None: return
            if down and u not in self.held and len(self.held) < 6: self.held.append(u)
            elif not down and u in self.held: self.held.remove(u)
        rep = bytes([self.mods, 0] + self.held + [0] * (6 - len(self.held)))
        self.line("C" + esc(struct.pack("<IH", 12, 8) + rep), input_report=True)

    def touch(self, fingers):
        """fingers: list of up to 2 (x, y) in 0..32767 device units; [] = all lifted"""
        rep = b""
        for i in range(2):
            if i < len(fingers):
                x, y = fingers[i]
                rep += struct.pack("<BBHH", 1, i, max(0, min(32767, int(x))), max(0, min(32767, int(y))))
            else:
                rep += struct.pack("<BBHH", 0, i, 0, 0)
        rep += bytes([len(fingers)])
        self.line("T" + esc(struct.pack("<IH", 12, len(rep)) + rep), input_report=True)

    def ping_ms(self):
        self.pong.clear(); t = time.perf_counter(); self.line("PING")
        return (time.perf_counter() - t) * 1000 if self.pong.wait(2) else -1

# ---------------------------------------------------------------- X11 side
X = C.cdll.LoadLibrary(ctypes.util.find_library("X11"))
class XEv(C.Structure):  # common prefix of XKeyEvent / XButtonEvent / XMotionEvent
    _fields_ = [("type", C.c_int), ("serial", C.c_ulong), ("send_event", C.c_int),
                ("display", C.c_void_p), ("window", C.c_ulong), ("root", C.c_ulong),
                ("subwindow", C.c_ulong), ("time", C.c_ulong), ("x", C.c_int), ("y", C.c_int),
                ("x_root", C.c_int), ("y_root", C.c_int), ("state", C.c_uint), ("code", C.c_uint)]
class XEvent(C.Union):
    _fields_ = [("e", XEv), ("pad", C.c_long * 24)]
class XColor(C.Structure):
    _fields_ = [("pixel", C.c_ulong), ("r", C.c_ushort), ("g", C.c_ushort), ("b", C.c_ushort),
                ("flags", C.c_char), ("pad", C.c_char)]
X.XOpenDisplay.restype = C.c_void_p
X.XOpenDisplay.argtypes = [C.c_char_p]
for fn, args in [("XDefaultRootWindow", [C.c_void_p]), ("XCreatePixmap", [C.c_void_p, C.c_ulong, C.c_uint, C.c_uint, C.c_uint]),
                 ("XCreatePixmapCursor", [C.c_void_p, C.c_ulong, C.c_ulong, C.c_void_p, C.c_void_p, C.c_uint, C.c_uint])]:
    getattr(X, fn).restype = C.c_ulong; getattr(X, fn).argtypes = args
X.XInternAtom.argtypes = [C.c_void_p, C.c_char_p, C.c_int]
X.XInternAtom.restype = C.c_ulong
X.XGetSelectionOwner.argtypes = [C.c_void_p, C.c_ulong]
X.XGetSelectionOwner.restype = C.c_ulong
X.XQueryPointer.argtypes = [C.c_void_p, C.c_ulong] + [C.c_void_p] * 7
X.XWarpPointer.argtypes = [C.c_void_p, C.c_ulong, C.c_ulong, C.c_int, C.c_int, C.c_uint, C.c_uint, C.c_int, C.c_int]
X.XGrabPointer.argtypes = [C.c_void_p, C.c_ulong, C.c_int, C.c_uint, C.c_int, C.c_int, C.c_ulong, C.c_ulong, C.c_ulong]
X.XGrabKeyboard.argtypes = [C.c_void_p, C.c_ulong, C.c_int, C.c_int, C.c_int, C.c_ulong]
X.XUngrabPointer.argtypes = X.XUngrabKeyboard.argtypes = [C.c_void_p, C.c_ulong]
X.XFlush.argtypes = X.XPending.argtypes = X.XConnectionNumber.argtypes = [C.c_void_p]
X.XNextEvent.argtypes = [C.c_void_p, C.c_void_p]
X.XDisplayWidth.argtypes = X.XDisplayHeight.argtypes = [C.c_void_p, C.c_int]
X.XkbSetDetectableAutoRepeat.argtypes = [C.c_void_p, C.c_int, C.c_void_p]

KeyPress, KeyRelease, ButtonPress, ButtonRelease, MotionNotify = 2, 3, 4, 5, 6
BTN_BIT = {1: 1, 3: 2, 2: 4, 8: 8, 9: 16}

class Share:
    def __init__(self, tab, phys):
        self.t = tab; self.pw, self.ph = phys
        self.d = X.XOpenDisplay(None)
        if not self.d: sys.exit("edgeshare: cannot open X display (are you on 'Ubuntu on Xorg'?)")
        self.root = X.XDefaultRootWindow(self.d)
        self.W, self.H = X.XDisplayWidth(self.d, 0), X.XDisplayHeight(self.d, 0)
        X.XkbSetDetectableAutoRepeat(self.d, 1, None)
        pix = X.XCreatePixmap(self.d, self.root, 1, 1, 1); col = XColor()
        self.blank = X.XCreatePixmapCursor(self.d, pix, pix, C.byref(col), C.byref(col), 0, 0)
        self.on_tablet = False
        self.orient = 1
        self.lx = self.ly = 0.0                  # predicted tablet cursor (logical px)
        self.overshoot = 0.0
        self.ax = self.ay = 0.0                  # fractional count accumulators
        self.buttons = 0; self.keys = set()
        self.recent = []                         # (time, dx_px, dy_px) sent, for prediction
        self.polling = 0
        self.real = (0.0, 1e9)   # (time, lx) of last real reading
        self.prev_read = None; self.skip_until = 0.0
        self.plock = threading.Lock()
        threading.Thread(target=self._keepalive, daemon=True).start()
        self.pinches = queue.Queue()
        threading.Thread(target=self._pincher, daemon=True).start()
        tab.on_pos = self.on_pos
        # start from a known spot: tablet cursor to top-left
        tab.mouse(-32767, -32767)

    def _keepalive(self):                        # keep tablet Wi-Fi radio awake while in use
        while True:
            time.sleep(0.02)
            if self.on_tablet and time.monotonic() - self.t.last_input > 0.02:
                self.t.line("H")

    def to_touch(self, lx, ly):                  # tablet logical px -> touchscreen units
        pw, ph = self.pw, self.ph
        px, py = {0: (lx, ly), 1: (pw - ly, lx), 2: (pw - lx, ph - ly), 3: (ly, ph - lx)}[self.orient]
        return px / pw * 32767, py / ph * 32767

    def _pincher(self):                          # two-finger pinch at the cursor, per scroll notch
        while True:
            zoom_in = self.pinches.get()
            LW, LH = self.lsize()
            cx = max(PINCH_STEP + 60, min(LW - PINCH_STEP - 60, self.lx))
            cy = max(60, min(LH - 60, self.ly))
            a, b = (40, 40 + PINCH_STEP) if zoom_in else (40 + PINCH_STEP, 40)
            steps = 6
            for i in range(steps + 1):
                d = a + (b - a) * i / steps
                self.t.touch([self.to_touch(cx - d, cy), self.to_touch(cx + d, cy)])
                time.sleep(0.008)
            self.t.touch([])
            time.sleep(0.03)

    def set_polling(self, mode):                 # 0 off, 1 slow (far from edge), 2 fast
        if mode != self.polling:
            self.polling = mode; self.t.line(("OFF", "SLOW", "ON")[mode])

    # tablet logical size for current rotation
    def lsize(self):
        return (self.ph, self.pw) if self.orient % 2 else (self.pw, self.ph)

    def on_pos(self, orient, p):                 # called from reader thread
        with self.plock: self._on_pos(orient, p)

    def _on_pos(self, orient, p):
        if not self.on_tablet: return
        px, py = p
        self.orient = orient
        lx, ly = {0: (px, py), 1: (py, self.pw - px),
                  2: (self.pw - px, self.ph - py), 3: (self.ph - py, px)}[orient]
        # add what we sent after this sample was probably taken (~40 ms ago)
        global GAIN
        now = time.monotonic(); cut = now - 0.04
        if self.prev_read and 0 < lx < self.lsize()[0] - 1 and 0 < self.prev_read[1] < self.lsize()[0] - 1:
            t0, x0 = self.prev_read        # counts sent between the two samples -> real gain
            cnt = sum(d[1] for d in self.recent if t0 - 0.04 < d[0] <= cut)
            if abs(cnt) > 40 and (lx - x0) * cnt > 0:
                GAIN = max(1.5, min(4.0, 0.85 * GAIN + 0.15 * (lx - x0) / cnt))
        self.prev_read = (now, lx); self.real = (now, lx)
        rdx = GAIN * sum(d[1] for d in self.recent if d[0] > cut)
        rdy = GAIN * sum(d[2] for d in self.recent if d[0] > cut)
        LW, LH = self.lsize()
        self.lx = max(0, min(LW - 1, lx + rdx)); self.ly = max(0, min(LH - 1, ly + rdy))
        if self.lx > 1: self.overshoot = 0

    def query(self):
        r, c, wx, wy, m = C.c_ulong(), C.c_ulong(), C.c_int(), C.c_int(), C.c_uint()
        x, y = C.c_int(), C.c_int()
        X.XQueryPointer(self.d, self.root, C.byref(r), C.byref(c), C.byref(x), C.byref(y),
                        C.byref(wx), C.byref(wy), C.byref(m))
        return x.value, y.value, bool(m.value & (1 << 8))  # X11 Button1Mask

    def enter(self, y):
        mask = (1 << 2) | (1 << 3) | (1 << 6)
        if X.XGrabPointer(self.d, self.root, 0, mask, 1, 1, 0, self.blank, 0) != 0: return
        if X.XGrabKeyboard(self.d, self.root, 0, 1, 1, 0) != 0:
            X.XUngrabPointer(self.d, 0); return
        self.cx, self.cy = self.W // 2, self.H // 2
        X.XWarpPointer(self.d, 0, self.root, 0, 0, 0, 0, self.cx, self.cy); X.XFlush(self.d)
        self.on_tablet = True; self.overshoot = 0; self.recent = []; self.prev_read = None
        self.real = (time.monotonic(), 0.0)          # we just placed it at the left edge
        self.skip_until = time.monotonic() + 0.1   # drop motion until the recenter lands
        LW, LH = self.lsize()
        target = y / self.H * LH
        self.t.mouse(-32767, (target - self.ly) / GAIN)   # to left edge, at matching height
        self.lx, self.ly = 0.0, target
        self.set_polling(2)

    def leave(self):
        if self.buttons: self.buttons = 0; self.t.mouse()
        for k in list(self.keys): self.t.key(k, False)
        self.keys.clear(); self.set_polling(0)
        X.XUngrabKeyboard(self.d, 0); X.XUngrabPointer(self.d, 0)
        LW, LH = self.lsize()
        X.XWarpPointer(self.d, 0, self.root, 0, 0, 0, 0, self.W - 3, int(self.ly / LH * self.H))
        X.XFlush(self.d)
        self.on_tablet = False

    def motion(self, x, y):
        if self.skip_until:
            if (x, y) == (self.cx, self.cy) or time.monotonic() > self.skip_until:
                self.skip_until = 0.0
            if (x, y) != (self.cx, self.cy):
                X.XWarpPointer(self.d, 0, self.root, 0, 0, 0, 0, self.cx, self.cy)
            return
        dx, dy = x - self.cx, y - self.cy
        if not dx and not dy: return
        X.XWarpPointer(self.d, 0, self.root, 0, 0, 0, 0, self.cx, self.cy)
        self.ax += dx * SPEED; self.ay += dy * SPEED
        sx, sy = int(self.ax), int(self.ay)
        self.ax -= sx; self.ay -= sy
        if sx or sy:
            self.t.mouse(sx, sy, self.buttons)
            with self.plock: back = self._predict(sx, sy)
            if back: self.leave()
            else: self.set_polling(2 if self.lx < 500 else 1)   # read real position often near the edge

    def _predict(self, sx, sy):                  # returns True when we should go back to the laptop
        gx, gy = sx * GAIN, sy * GAIN
        now = time.monotonic()
        self.recent = [r for r in self.recent if r[0] > now - 1.0] + [(now, sx, sy)]
        LW, LH = self.lsize()
        nx = self.lx + gx
        if nx < 0 and gx < 0: self.overshoot += -nx
        elif gx > 0: self.overshoot = 0
        self.lx = max(0, min(LW - 1, nx)); self.ly = max(0, min(LH - 1, self.ly + gy))
        rt, rlx = self.real
        confirmed = time.monotonic() - rt < 0.5 and rlx < 400
        return not self.buttons and ((self.overshoot > RETURN_PUSH and confirmed) or self.overshoot > 600)

    def tablet_input_state(self):
        return (self.t.last_input, self.t.input_ack) if self.on_tablet else None

    def run(self):
        fd = X.XConnectionNumber(self.d); ev = XEvent(); prev_x = 0
        print("edgeshare: running. Push the cursor off the RIGHT edge to use the tablet."
              " Ctrl+Alt+Esc = come back. Ctrl+C here = quit.", flush=True)
        try:
            from drop_target import DropTarget
            target = DropTarget(self.t.serial, self.W, self.H, DEAD_TOP, DEAD_BOTTOM,
                                self.tablet_input_state)
            drag_selection = X.XInternAtom(self.d, b"XdndSelection", 0)
        except (ImportError, ValueError) as exc:
            target = None
            print(f"edgeshare: file drops unavailable ({exc}). Mouse and keyboard sharing is active.",
                  file=sys.stderr, flush=True)
        while True:
            if not self.on_tablet:
                x, y, held = self.query()
                if target is not None:
                    dragging = held and bool(X.XGetSelectionOwner(self.d, drag_selection))
                    target.update(x, y, dragging)
                if (not held and prev_x < self.W - 1 <= x
                        and DEAD_TOP <= y < self.H - DEAD_BOTTOM):
                    self.enter(y)
                prev_x = x
                if not self.on_tablet: time.sleep(0.003); continue
            elif target is not None:
                target.update(-1, -1, False)
            # Xlib may already have read a batch of events from the socket.
            if not X.XPending(self.d):
                select.select([fd], [], [], 0.05)
            while self.on_tablet and X.XPending(self.d):
                X.XNextEvent(self.d, C.byref(ev)); e = ev.e
                if e.type == MotionNotify: self.motion(e.x_root, e.y_root)
                elif e.type in (ButtonPress, ButtonRelease):
                    b = e.code
                    if b in (4, 5):
                        if e.type == ButtonPress and (e.state & 0x04) and self.pinches.qsize() < 4:
                            self.pinches.put(b == 4)           # Ctrl+scroll = pinch zoom
                        elif e.type == ButtonPress: self.t.mouse(0, 0, self.buttons, 1 if b == 4 else -1)
                    elif b in BTN_BIT:
                        if e.type == ButtonPress: self.buttons |= BTN_BIT[b]
                        else: self.buttons &= ~BTN_BIT[b]
                        self.t.mouse(0, 0, self.buttons)
                elif e.type in (KeyPress, KeyRelease):
                    code = e.code - 8
                    if e.type == KeyPress and code == 1 and (e.state & 0x04) and (e.state & 0x08):
                        self.leave(); break          # Ctrl+Alt+Esc
                    if e.type == KeyPress and code not in self.keys:
                        self.keys.add(code); self.t.key(code, True)
                    elif e.type == KeyRelease and code in self.keys:
                        self.keys.discard(code); self.t.key(code, False)
            X.XFlush(self.d)

def find_serial():
    def devs():
        out = subprocess.run(["adb", "devices"], capture_output=True, text=True).stdout
        return [l.split()[0] for l in out.splitlines()[1:] if l.endswith("\tdevice")]
    for l in subprocess.run(["adb", "devices"], capture_output=True, text=True).stdout.splitlines()[1:]:
        if l.endswith("\toffline"): subprocess.run(["adb", "disconnect", l.split()[0]], capture_output=True)
    if not devs():
        out = subprocess.run(["adb", "mdns", "services"], capture_output=True, text=True).stdout
        m = re.search(r"_adb-tls-connect\._tcp\s+(\S+)", out)
        if m: subprocess.run(["adb", "connect", m.group(1)], capture_output=True)
    d = devs()
    if not d: sys.exit("Tablet not found. On the tablet: Developer options -> Wireless debugging ON (same Wi-Fi).")
    return d[0]

def main():
    serial = find_serial()
    out = subprocess.run(["adb", "-s", serial, "shell", "wm size"], capture_output=True, text=True).stdout
    pw, ph = map(int, re.search(r"Physical size: (\d+)x(\d+)", out).groups())
    tab = Tablet(serial)
    if "--ping" in sys.argv:
        r = [tab.ping_ms() for _ in range(20) if not time.sleep(0.1)]
        print("idle link (ping every 100ms): ", " ".join("%.0f" % x for x in r))
        r = [tab.ping_ms() for _ in range(200)]
        r.sort(); print("busy link: median %.0f ms, 90%% under %.0f ms, worst %.0f ms" % (r[100], r[180], r[-1]))
        return
    share = Share(tab, (pw, ph))
    try:
        from receive import receive_from_tablet
        with ExitStack() as session:
            try:
                session.enter_context(receive_from_tablet(serial, share.tablet_input_state))
            except (OSError, ValueError) as error:
                print(f"edgeshare: tablet-to-laptop receiver unavailable: {error}", file=sys.stderr)
            share.run()
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
