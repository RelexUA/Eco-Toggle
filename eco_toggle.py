"""Eco Toggle: one click on the tray icon switches Windows between ECO and PERFORMANCE.

ECO          -> "Power saver" plan   + low refresh rate (60 Hz by default)
PERFORMANCE  -> "Ultimate Performance" plan (falls back to High performance / Balanced)
                + highest refresh rate of the primary monitor

Optional config.json next to the script:  {"eco_hz": 60, "perf_hz": 240}
"""
import ctypes
import json
import math
import os
import re
import subprocess
import struct
import sys
import threading
import time
import winreg
from ctypes import wintypes

import pystray
from PIL import Image, ImageDraw

GUID_SAVER = "a1841308-3541-4fab-bc81-f71556f20b4a"
GUID_BALANCED = "381b4222-f694-41f0-9685-ff5bb260df2e"
GUID_HIGH = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
GUID_ULTIMATE = "e9a42b02-d5df-448d-aa00-03f14749eb61"
ULTIMATE_RE = r"e9a42b02|ultimat|ultime|максимал"  # plan name differs between Windows languages
GUID_RE = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"

FROZEN = getattr(sys, "frozen", False)
# In the built .exe the app name follows the exe file name, so renaming needs no code changes.
APP_NAME = os.path.splitext(os.path.basename(sys.executable))[0] if FROZEN else "EcoToggle"
# An installed .exe sits in a read-only folder, so its config and log live in %LOCALAPPDATA%\<name>.
_appdata = os.environ.get("LOCALAPPDATA")
BASE_DIR = os.path.join(_appdata, APP_NAME) if FROZEN and _appdata else os.path.dirname(os.path.abspath(__file__))
try:
    os.makedirs(BASE_DIR, exist_ok=True)
except OSError:
    pass
LOG_FILE = os.path.join(BASE_DIR, "eco_toggle.log")
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")

user32 = ctypes.windll.user32
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW

# ---------- single instance ----------
_mutex = kernel32.CreateMutexW(None, False, f"{APP_NAME}SingleInstance")
if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
    sys.exit(0)


# ---------- logging ----------
def step(name, fn):
    """Run one step; never let a failure stop the others. Result goes to the log."""
    import traceback
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 100_000:
            os.remove(LOG_FILE)
        try:
            res, line = fn(), None
        except Exception:
            res, line = None, traceback.format_exc()
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {name}: " + (f"ok ({res})\n" if line is None else f"ERROR\n{line}\n"))
    except OSError:
        pass


# ---------- refresh rate ----------
class DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
        ("dmPositionX", ctypes.c_long), ("dmPositionY", ctypes.c_long),
        ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
        ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
        ("dmDisplayFlags", wintypes.DWORD), ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD), ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD), ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD), ("dmPanningHeight", wintypes.DWORD),
    ]


def _devmode(index=-1):  # -1 = current mode
    dm = DEVMODEW()
    dm.dmSize = ctypes.sizeof(DEVMODEW)
    ok = user32.EnumDisplaySettingsW(None, index, ctypes.byref(dm))
    return dm if ok else None


def current_hz():
    return _devmode().dmDisplayFrequency


def available_hz():
    """Refresh rates the primary monitor supports at the current resolution."""
    cur = _devmode()
    rates, i = set(), 0
    while True:
        dm = _devmode(i)
        if dm is None:
            break
        if (dm.dmPelsWidth, dm.dmPelsHeight, dm.dmBitsPerPel) == (cur.dmPelsWidth, cur.dmPelsHeight, cur.dmBitsPerPel):
            rates.add(dm.dmDisplayFrequency)
        i += 1
    return sorted(r for r in rates if r >= 24)


class _LUID(ctypes.Structure):
    _fields_ = [("lo", wintypes.DWORD), ("hi", ctypes.c_long)]


class _RAT(ctypes.Structure):
    _fields_ = [("n", wintypes.UINT), ("d", wintypes.UINT)]


class _SRC(ctypes.Structure):
    _fields_ = [("adapter", _LUID), ("id", wintypes.UINT), ("modeIdx", wintypes.UINT), ("flags", wintypes.UINT)]


class _TGT(ctypes.Structure):
    _fields_ = [("adapter", _LUID), ("id", wintypes.UINT), ("modeIdx", wintypes.UINT),
                ("tech", wintypes.UINT), ("rot", wintypes.UINT), ("scaling", wintypes.UINT),
                ("rate", _RAT), ("order", wintypes.UINT), ("avail", wintypes.BOOL), ("flags", wintypes.UINT)]


class _PATH(ctypes.Structure):
    _fields_ = [("src", _SRC), ("tgt", _TGT), ("flags", wintypes.UINT)]


class _MODE(ctypes.Structure):
    _fields_ = [("type", wintypes.UINT), ("id", wintypes.UINT), ("adapter", _LUID), ("data", ctypes.c_ubyte * 48)]


def _set_hz_ccd(hz):
    """Same method as Windows Settings (SetDisplayConfig); often switches without a black screen."""
    npth, nmod = wintypes.UINT(), wintypes.UINT()
    if user32.GetDisplayConfigBufferSizes(2, ctypes.byref(npth), ctypes.byref(nmod)):  # 2 = active paths only
        return "sizes failed"
    paths, modes = (_PATH * npth.value)(), (_MODE * nmod.value)()
    r = user32.QueryDisplayConfig(2, ctypes.byref(npth), paths, ctypes.byref(nmod), modes, None)
    if r:
        return f"query={r}"
    for p in paths[:npth.value]:
        if p.src.modeIdx < nmod.value:  # primary monitor only: its source sits at (0, 0)
            x, y = struct.unpack_from("ii", bytes(modes[p.src.modeIdx].data), 12)
            if (x, y) != (0, 0):
                continue
        p.tgt.modeIdx = 0xFFFFFFFF  # let Windows pick the timing
        p.tgt.rate = _RAT(hz * 1000, 1000)
    # APPLY | USE_SUPPLIED_DISPLAY_CONFIG | ALLOW_CHANGES | SAVE_TO_DATABASE
    return user32.SetDisplayConfig(npth, paths, nmod, modes, 0x80 | 0x20 | 0x400 | 0x200)


def _set_hz_legacy(hz):
    dm = _devmode()
    dm.dmDisplayFrequency = hz
    dm.dmFields = 0x5C0000  # width | height | bits | frequency
    user32.ChangeDisplaySettingsExW(None, ctypes.byref(dm), None, 1, None)  # 1 = save


def set_hz(hz):
    try:
        r = _set_hz_ccd(hz)
    except Exception as e:
        r = repr(e)
    time.sleep(0.8)
    if current_hz() == hz:
        return f"{hz} Hz via SetDisplayConfig ({r})"
    _set_hz_legacy(hz)
    return f"{hz} Hz via fallback (SetDisplayConfig={r})"


# ---------- power plans ----------
def _powercfg(*args):
    r = subprocess.run(["powercfg", *args], creationflags=NO_WINDOW, capture_output=True)
    return r.returncode, r.stdout.decode("oem", "ignore")


def _find_scheme(pattern):
    _, out = _powercfg("/list")
    for m in re.finditer(rf"({GUID_RE})\s+\((.*?)\)", out, re.I):
        if re.search(pattern, m.group(1) + m.group(2), re.I):
            return m.group(1)


def _duplicate_ultimate():
    _, out = _powercfg("-duplicatescheme", GUID_ULTIMATE)
    m = re.search(GUID_RE, out, re.I)
    return m.group(0) if m else None


def _activate(guid):
    return bool(guid) and _powercfg("/setactive", guid)[0] == 0


def set_power(eco):
    if eco:
        candidates = [lambda: GUID_SAVER, lambda: GUID_BALANCED]
    else:
        candidates = [lambda: _find_scheme(ULTIMATE_RE), _duplicate_ultimate,
                      lambda: GUID_HIGH, lambda: GUID_BALANCED]
    for get in candidates:
        guid = get()
        if _activate(guid):
            return guid
    return "no plan could be activated"


def power_is_eco():
    return GUID_SAVER in _powercfg("/getactivescheme")[1].lower()


# ---------- autostart ----------
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _autostart_cmd():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return f'"{pythonw}" "{os.path.abspath(__file__)}"'


def autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
        return True
    except OSError:
        return False


def toggle_autostart(icon, item):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if autostart_enabled():
            winreg.DeleteValue(k, APP_NAME)
        else:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, _autostart_cmd())


# ---------- tray ----------
def load_config():
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


cfg = load_config()
_rates = available_hz() or [current_hz()]
PERF_HZ = int(cfg.get("perf_hz") or max(_rates))
ECO_HZ = int(cfg.get("eco_hz") or (60 if 60 in _rates else min(_rates)))


def _leaf(a, b, w):
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    ln = math.hypot(dx, dy)
    nx, ny = -dy / ln, dx / ln
    l, r = [], []
    for i in range(31):
        t = i / 30
        k = math.sin(math.pi * t) ** 0.8 * w / 2
        l.append((ax + dx * t + nx * k, ay + dy * t + ny * k))
        r.append((ax + dx * t - nx * k, ay + dy * t - ny * k))
    return l + r[::-1]


def make_icon(eco):
    """Tray icon in the same style as the app icon: green leaf = ECO, orange bolt = PERFORMANCE."""
    s = 256
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((8, 8, 248, 248), radius=70, fill=(40, 200, 120, 255) if eco else (255, 120, 55, 255))
    if eco:
        d.polygon(_leaf((62, 198), (196, 58), 118), fill=(255, 255, 255, 255))
    else:
        bolt = [(36, 8), (16, 36), (30, 36), (26, 58), (48, 26), (34, 26)]
        d.polygon([(128 + (x - 32) * 3.5, 128 + (y - 33) * 3.5) for x, y in bolt], fill=(255, 255, 255, 255))
    return img.resize((64, 64), Image.LANCZOS)


state = {"eco": power_is_eco()}
busy = threading.Lock()


def refresh(icon):
    icon.icon = make_icon(state["eco"])
    icon.title = f"ECO: {ECO_HZ} Hz" if state["eco"] else f"PERFORMANCE: {PERF_HZ} Hz"


def toggle(icon, item=None):
    if not busy.acquire(blocking=False):
        return
    try:
        eco = not state["eco"]
        step("power", lambda: set_power(eco))
        step("refresh", lambda: set_hz(ECO_HZ if eco else PERF_HZ))
        state["eco"] = eco
        refresh(icon)
    finally:
        busy.release()


menu = pystray.Menu(
    pystray.MenuItem("Toggle", toggle, default=True),  # left click
    pystray.MenuItem("Start with Windows", toggle_autostart, checked=lambda item: autostart_enabled()),
    pystray.MenuItem("Quit", lambda icon, item: icon.stop()),
)
tray = pystray.Icon(APP_NAME, make_icon(state["eco"]), APP_NAME, menu)
refresh(tray)
tray.run()
