#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
import winreg
from ctypes import wintypes
from io import BytesIO
from pathlib import Path
from typing import Any

# Emit UTF-8 on stdio no matter how this process was launched. Python encodes a
# piped stdout with the locale code page (cp936 on a Chinese Windows install),
# while `json_output` writes with `ensure_ascii=False` — so every non-ASCII
# character (the "·" in display labels, Chinese app display names, clipboard
# text) would leave as GBK bytes and be mis-decoded by a UTF-8 reader on the
# other end. The TypeScript bridge also pins PYTHONIOENCODING; this reconfigure
# keeps the helper correct for any other launcher too.
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None:
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

# Per-monitor DPI awareness v2 (Win10 1703+) — MUST run before importing
# pyautogui/pyscreeze: pyautogui calls SetProcessDPIAware() at import time,
# and the first awareness call wins. PMv2 unifies GetWindowRect,
# SetCursorPos, WindowFromPoint and GetMonitorInfo rects into the same true
# per-monitor coordinate space; PMv1 (shcore level 2) virtualizes coordinates
# on monitors whose DPI differs from the system DPI, which breaks mixed-DPI
# setups: screenshot rects and click targets stop agreeing.
user32_early = ctypes.windll.user32
user32_early.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32_early.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
if not user32_early.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
    # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 unavailable (pre-1703)
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

import math
import mss
import psutil
import pythoncom
import pyautogui
import win32api
import win32com.client
import win32con
import win32gui
import win32process
import win32ui
from PIL import Image, ImageDraw, ImageFont

os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
os.environ.setdefault("PYAUTOGUI_HIDE_SUPPORT_PROMPT", "1")

pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0

KEY_MAP = {
    **{chr(i): chr(i) for i in range(ord("a"), ord("z") + 1)},
    **{str(i): str(i) for i in range(10)},
    "cmd": "winleft",
    "command": "winleft",
    "meta": "winleft",
    "super": "winleft",
    "win": "winleft",
    "windows": "winleft",
    "ctrl": "ctrl",
    "control": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "option": "alt",
    "opt": "alt",
    "escape": "esc",
    "esc": "esc",
    "enter": "enter",
    "return": "enter",
    "tab": "tab",
    "space": "space",
    "backspace": "backspace",
    "delete": "delete",
    "del": "delete",
    "insert": "insert",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "home": "home",
    "end": "end",
    "pageup": "pageup",
    "pagedown": "pagedown",
    "capslock": "capslock",
    "printscreen": "printscreen",
    "prtsc": "printscreen",
    "apps": "apps",
    "menu": "apps",
    "f1": "f1",
    "f2": "f2",
    "f3": "f3",
    "f4": "f4",
    "f5": "f5",
    "f6": "f6",
    "f7": "f7",
    "f8": "f8",
    "f9": "f9",
    "f10": "f10",
    "f11": "f11",
    "f12": "f12",
    "-": "minus",
    "=": "equals",
    "[": "[",
    "]": "]",
    "\\": "\\",
    ";": ";",
    "'": "'",
    ",": ",",
    ".": ".",
    "/": "/",
    "`": "`",
}

MONITOR_DEFAULTTONEAREST = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SW_RESTORE = 9
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION = 20
WHEEL_DELTA = 120  # one wheel notch, in mouse_event dwData units

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
advapi32 = ctypes.windll.advapi32

# ctypes defaults an undeclared restype to c_int, i.e. 32 bits. On x64 that
# silently truncates every HANDLE these calls return (a real clipboard handle
# came back as 0xFFFFFFFF84DA0810 and GlobalLock died with an access violation).
# Declare the pointer-returning Win32 entry points explicitly. HGLOBAL is a
# plain pointer; alias it so the intent reads clearly at each call site.
HGLOBAL = ctypes.c_void_p

user32.OpenClipboard.argtypes = [ctypes.c_void_p]
user32.OpenClipboard.restype = ctypes.c_bool
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = ctypes.c_bool
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = ctypes.c_bool
user32.GetClipboardData.argtypes = [ctypes.c_uint]
user32.GetClipboardData.restype = HGLOBAL
user32.SetClipboardData.argtypes = [ctypes.c_uint, HGLOBAL]
user32.SetClipboardData.restype = HGLOBAL

kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = HGLOBAL
kernel32.GlobalLock.argtypes = [HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [HGLOBAL]
kernel32.GlobalUnlock.restype = ctypes.c_bool
kernel32.GlobalFree.argtypes = [HGLOBAL]
kernel32.GlobalFree.restype = HGLOBAL
kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
kernel32.CloseHandle.restype = ctypes.c_bool


def process_is_elevated(pid: int) -> bool:
    """Whether the process token is elevated (Run as administrator). Best-effort:
    returns False when the token cannot be queried."""

    class _TOKEN_ELEVATION_STRUCT(ctypes.Structure):
        _fields_ = (("TokenIsElevated", ctypes.c_ulong),)

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(handle, TOKEN_QUERY, ctypes.byref(token)):
            return False
        try:
            elevation = _TOKEN_ELEVATION_STRUCT()
            returned = ctypes.c_ulong()
            ok = advapi32.GetTokenInformation(
                token,
                TOKEN_ELEVATION,
                ctypes.byref(elevation),
                ctypes.sizeof(elevation),
                ctypes.byref(returned),
            )
            return bool(ok and elevation.TokenIsElevated)
        finally:
            kernel32.CloseHandle(token)
    finally:
        kernel32.CloseHandle(handle)


_SELF_PID = kernel32.GetCurrentProcessId()
_SELF_ELEVATED = process_is_elevated(_SELF_PID)


def _ensure_input_can_reach_foreground() -> None:
    """UIPI guard: Windows silently discards synthetic input injected from a
    non-elevated process while an elevated (administrator) window has focus.
    Fail loudly instead of letting the action vanish without a trace."""
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return
    # resolve_window_pid, not the frame PID: for a Store app the elevation that
    # matters is the hosted process's, not ApplicationFrameHost's.
    pid = resolve_window_pid(hwnd)
    if not _SELF_ELEVATED and process_is_elevated(pid):
        raise RuntimeError(
            "The foreground application is running elevated (as administrator). "
            "Windows UIPI silently discards mouse/keyboard input injected from a "
            "non-elevated process, so this action would have no effect. "
            "To control elevated applications, run the computer-use runtime as administrator."
        )


def normalize_key(name: str) -> str:
    key = name.strip().lower()
    if key not in KEY_MAP:
        raise ValueError(f"Unsupported key: {name}")
    return KEY_MAP[key]


def json_output(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.stdout.write("\n")
    sys.stdout.flush()


def error_output(message: str, code: str = "runtime_error") -> None:
    json_output({"ok": False, "error": {"code": code, "message": message}})


def get_process_path(pid: int) -> str | None:
    if pid <= 0:
        return None
    try:
        return psutil.Process(pid).exe()
    except Exception:
        pass
    try:
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            size = wintypes.DWORD(32768)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        pass
    return None


_FILE_DESCRIPTION_CACHE: dict[str, str | None] = {}


def file_description(path: str | None) -> str | None:
    """Human-readable name from the executable's version resource.

    Exe file names are a poor display name — `olk.exe` is Microsoft Outlook,
    `msedge.exe` is Microsoft Edge, `WINWORD.EXE` is Microsoft Word — and the
    App Paths registry branch previously used the bare stem, which is where the
    `olk` / `msoasb` / `IEDIAGCMD` noise in `request_access` came from. Only used
    where the registry has no better name: Uninstall DisplayNames are already
    localized and user-facing, and overriding them with version resources makes
    them worse (`剪映专业版` → `JianyingPro`).

    Cached: enumerating running processes or windows would otherwise read the
    same PE resources dozens of times per call.
    """
    if not path:
        return None
    if path in _FILE_DESCRIPTION_CACHE:
        return _FILE_DESCRIPTION_CACHE[path]
    description: str | None = None
    try:
        translations = win32api.GetFileVersionInfo(path, "\\VarFileInfo\\Translation")
        for lang, codepage in translations or []:
            try:
                value = win32api.GetFileVersionInfo(
                    path, f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\FileDescription"
                )
            except Exception:
                continue
            if isinstance(value, str) and value.strip():
                description = value.strip()
                break
    except Exception:
        description = None
    _FILE_DESCRIPTION_CACHE[path] = description
    return description


def display_name_from_path(path: str | None, fallback: str) -> str:
    if path:
        description = file_description(path)
        if description:
            return description
        stem = Path(path).stem
        if stem:
            return stem
    return fallback


MDT_EFFECTIVE_DPI = 0


def _monitor_scale_factor(left: int, top: int, width: int, height: int) -> float:
    """Effective DPI scale of the monitor containing this rect (per-monitor DPI
    aware process). Falls back to 1.0 when the API is unavailable."""

    class _RECT(ctypes.Structure):
        _fields_ = (
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        )

    try:
        rect = _RECT(left, top, left + width, top + height)
        hmonitor = user32.MonitorFromRect(ctypes.byref(rect), MONITOR_DEFAULTTONEAREST)
        if not hmonitor:
            return 1.0
        dpi_x = ctypes.c_uint()
        dpi_y = ctypes.c_uint()
        if (
            ctypes.windll.shcore.GetDpiForMonitor(
                hmonitor, MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y)
            )
            == 0
            and dpi_x.value
        ):
            return round(dpi_x.value / 96, 2)
    except Exception:
        pass
    return 1.0


DISPLAY_DEVICE_ACTIVE = 0x1


def _monitor_edid_name(device: str) -> str | None:
    """Monitor model string from EDID (e.g. "ROG STRIX XG27AQM")."""
    try:
        mon = win32api.EnumDisplayDevices(device, 0)
        s = (mon.DeviceString or "").strip()
        return s or None
    except Exception:
        return None


def _relative_position(origin_x: int, origin_y: int, primary: dict[str, Any] | None) -> str:
    """Human-identifiable spatial position relative to the primary display."""
    if not primary:
        return "primary"
    dx = origin_x - primary["originX"]
    dy = origin_y - primary["originY"]
    if abs(dx) <= 100 and abs(dy) <= 100:
        return "primary"
    parts = []
    if dy < 0:
        parts.append("above")
    elif dy > 0:
        parts.append("below")
    if dx > 0:
        parts.append("right of")
    elif dx < 0:
        parts.append("left of")
    return " ".join(parts) + " the primary display" if parts else "primary"


def _monitor_metadata() -> list[dict[str, Any]]:
    """Per-monitor metadata keyed for lookup by rect: GDI device name and the
    number Windows Settings shows for the display. Settings numbers come from
    EnumDisplayDevices' active-display index + 1, which is exactly the big
    number rendered in Settings > System > Display (and on the identity view
    when you click Identify). mss' enumeration order does NOT match it."""
    monitors: list[dict[str, Any]] = []
    try:
        for hmon, _hdc, rect in win32api.EnumDisplayMonitors(None, None):
            info = win32api.GetMonitorInfo(hmon)
            monitors.append(
                {
                    "device": info["Device"],
                    "left": rect[0],
                    "top": rect[1],
                    "width": rect[2] - rect[0],
                    "height": rect[3] - rect[1],
                }
            )
    except Exception:
        return monitors
    numbers: dict[str, int] = {}
    try:
        i = 0
        while True:
            try:
                dev = win32api.EnumDisplayDevices(None, i)
            except Exception:
                break
            if dev is None:
                break
            if dev.StateFlags & DISPLAY_DEVICE_ACTIVE:
                numbers[dev.DeviceName] = i + 1
            i += 1
    except Exception:
        pass
    for m in monitors:
        m["settingsNumber"] = numbers.get(m["device"])
    return monitors


def get_displays() -> list[dict[str, Any]]:
    displays: list[dict[str, Any]] = []
    meta = _monitor_metadata()
    with mss.MSS() as sct:
        for idx, monitor in enumerate(sct.monitors[1:], start=1):
            origin_x = int(monitor["left"])
            origin_y = int(monitor["top"])
            width = int(monitor["width"])
            height = int(monitor["height"])
            # Match the mss monitor to its GDI device so the reported number
            # is the one the user sees in Windows Settings.
            entry = next(
                (
                    m
                    for m in meta
                    if m["left"] == origin_x
                    and m["top"] == origin_y
                    and m["width"] == width
                    and m["height"] == height
                ),
                None,
            )
            number = (entry or {}).get("settingsNumber") or idx
            device = (entry or {}).get("device")
            is_primary = origin_x == 0 and origin_y == 0
            scale = _monitor_scale_factor(origin_x, origin_y, width, height)
            displays.append(
                {
                    "id": number,
                    "displayId": number,
                    "width": width,
                    "height": height,
                    "scaleFactor": scale,
                    "originX": origin_x,
                    "originY": origin_y,
                    "isPrimary": is_primary,
                    "name": f"Display {number}",
                    "label": f"Display {number}",
                }
            )
    if displays and not any(display["isPrimary"] for display in displays):
        displays[0]["isPrimary"] = True
    displays.sort(key=lambda display: display["displayId"])
    # Enrich labels with EDID model, scale and spatial position so the agent
    # can match a user's description ("the 125% screen", "the right monitor")
    # even though Windows Settings numbering may differ from our ids.
    primary = next((d for d in displays if d["isPrimary"]), None)
    for display in displays:
        device = next(
            (
                m["device"]
                for m in meta
                if m["left"] == display["originX"]
                and m["top"] == display["originY"]
                and m["width"] == display["width"]
                and m["height"] == display["height"]
            ),
            None,
        )
        model = _monitor_edid_name(device) if device else None
        scale_pct = f"{round(display['scaleFactor'] * 100)}%"
        position = (
            "primary"
            if display["isPrimary"]
            else _relative_position(display["originX"], display["originY"], primary)
        )
        bits = [f"Display {display['displayId']}"]
        if model:
            bits.append(model)
        bits.append(f"{display['width']}x{display['height']} @{scale_pct}")
        bits.append(position)
        display["label"] = display["name"] = " · ".join(bits)
    return displays


def choose_display(display_id: int | None) -> dict[str, Any]:
    displays = get_displays()
    if not displays:
        raise RuntimeError("No active displays found")
    if display_id is None:
        for display in displays:
            if display["isPrimary"]:
                return display
        return displays[0]
    for display in displays:
        if display["displayId"] == display_id or display["id"] == display_id:
            return display
    raise RuntimeError(f"Unknown display: {display_id}")


_GRID_STEP = 100
_GRID_LABEL_STEP = 200


def _grid_font():
    # Pillow >= 10.1 ships a scalable built-in font, so no font file is needed
    # (the runtime has none bundled). Fall back for older Pillow builds.
    try:
        return ImageFont.load_default(size=12)
    except Exception:
        return ImageFont.load_default()


def draw_coordinate_grid(image: Image.Image) -> Image.Image:
    """Overlay a faint grid whose labels ARE the coordinates the model sends.

    Drawn AFTER the vision-budget resize and WITHOUT changing image.size, so
    the labels match ScreenshotResult.width/height and the space scaleCoord
    expects. The failure this addresses is a long-session model re-deriving a
    DPI / resize ratio and multiplying image pixels by it: a number printed on
    the image at that exact pixel cannot be re-derived or forgotten.

    Only the model-facing FULL-SCREEN capture gets this. `zoom` is a fresh
    crop at a different scale and stays clean (its coordinates are not a
    coordinate frame), and pixel-staleness comparison sees the same overlay on
    both shots because it uses the same `screenshot` command.
    """
    width, height = image.size
    if width < 200 or height < 200:
        return image

    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Paired 1px strokes of opposite colour stay visible on light and dark UI
    # while remaining faint enough not to disturb text recognition.
    for x in range(0, width, _GRID_STEP):
        draw.line([(x, 0), (x, height)], fill=(255, 255, 255, 110), width=1)
        if x + 1 < width:
            draw.line([(x + 1, 0), (x + 1, height)], fill=(0, 0, 0, 85), width=1)
    for y in range(0, height, _GRID_STEP):
        draw.line([(0, y), (width, y)], fill=(255, 255, 255, 110), width=1)
        if y + 1 < height:
            draw.line([(0, y + 1), (width, y + 1)], fill=(0, 0, 0, 85), width=1)

    font = _grid_font()
    # x labels along the top edge, y labels down the left edge. Labels start
    # at 0 / label-step respectively so the top-left corner is not double-drawn.
    # Outlined text instead of an opaque badge: a solid rectangle would hide
    # the menu bar / tool strip that usually lives in these exact 16 pixels.
    label_fill = (255, 255, 255, 255)
    stroke_fill = (0, 0, 0, 235)
    for x in range(0, width, _GRID_LABEL_STEP):
        text = str(x)
        box = draw.textbbox((0, 0), text, font=font)
        draw.text(
            (x + 2, 2 - box[1]),
            text,
            font=font,
            fill=label_fill,
            stroke_width=1,
            stroke_fill=stroke_fill,
        )
    for y in range(_GRID_LABEL_STEP, height, _GRID_LABEL_STEP):
        text = str(y)
        box = draw.textbbox((0, 0), text, font=font)
        draw.text(
            (2, y + 2 - box[1]),
            text,
            font=font,
            fill=label_fill,
            stroke_width=1,
            stroke_fill=stroke_fill,
        )

    return Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")


def capture_monitor(
    monitor: dict[str, int],
    resize: tuple[int, int] | None = None,
    coord_grid: bool = False,
) -> dict[str, Any]:
    with mss.MSS() as sct:
        raw = sct.grab(monitor)
        image = Image.frombytes("RGB", raw.size, raw.rgb)
    return _finalize_capture(image, resize, coord_grid)


def _finalize_capture(
    image: Image.Image,
    resize: tuple[int, int] | None = None,
    coord_grid: bool = False,
) -> dict[str, Any]:
    """Shared encode tail for every capture source (mss monitor grab, PrintWindow
    window grab, WGC fallback): budget resize → optional grid → JPEG → base64."""
    # Skip a 1:1 resample: calling caller now asks for the capture's own size
    # when it fits the vision budget, and LANCZOS on identical dimensions is
    # pure cost (and a pointless chance to perturb pixels).
    if resize and tuple(resize) != image.size:
        image = image.resize(resize, Image.Resampling.LANCZOS)
    if coord_grid:
        try:
            image = draw_coordinate_grid(image)
        except Exception as exc:
            # A drawing failure must never cost the model its screenshot.
            print(f"[computer-use] coordinate grid skipped: {exc}", file=sys.stderr)
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=75, optimize=True)
    base64_data = base64.b64encode(buffer.getvalue()).decode("ascii")
    return {"base64": base64_data, "width": image.width, "height": image.height}


def capture_display(
    display_id: int | None,
    resize: tuple[int, int] | None = None,
    coord_grid: bool = False,
) -> dict[str, Any]:
    display = choose_display(display_id)
    monitor = {
        "left": display["originX"],
        "top": display["originY"],
        "width": display["width"],
        "height": display["height"],
    }
    result = capture_monitor(monitor, resize, coord_grid)
    result.update(
        {
            "displayWidth": display["width"],
            "displayHeight": display["height"],
            "displayId": display["displayId"],
            "originX": display["originX"],
            "originY": display["originY"],
            "display": display,
        }
    )
    return result


def intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    return max(ax1, bx1) < min(ax2, bx2) and max(ay1, by1) < min(ay2, by2)


APPLICATION_FRAME_CLASS = "ApplicationFrameWindow"


def resolve_window_pid(hwnd: int) -> int:
    """PID of the process that actually owns this window's content.

    Store apps render inside an `ApplicationFrameWindow` owned by
    ApplicationFrameHost.exe, so the frame's PID is not the app's PID. Without
    this hop the runtime treats Calculator as "ApplicationFrameHost" forever:
    the app appears in list_installed_apps/list_running_apps but no window is
    ever attributed to it, so `find_window_displays` omits it from
    `request_access.windowLocations`, `app_under_point` names the wrong
    process, `prepare_for_action` cannot raise it, and the frontmost gate
    rejects every input action — a granted app that can never be driven.

    The hosted app owns a child window under the frame; the first child whose
    PID differs from the frame's is the one producing the pixels.
    """
    try:
        _, frame_pid = win32process.GetWindowThreadProcessId(hwnd)
        if not frame_pid:
            return 0
        if win32gui.GetClassName(hwnd) != APPLICATION_FRAME_CLASS:
            return frame_pid
        hosted: list[int] = []

        def callback(child: int, _lparam: int) -> bool:
            _, child_pid = win32process.GetWindowThreadProcessId(child)
            if child_pid and child_pid != frame_pid:
                hosted.append(child_pid)
            return True

        win32gui.EnumChildWindows(hwnd, callback, None)
        return hosted[0] if hosted else frame_pid
    except Exception:
        try:
            _, fallback_pid = win32process.GetWindowThreadProcessId(hwnd)
            return fallback_pid
        except Exception:
            return 0


def enum_windows() -> list[dict[str, Any]]:
    windows: list[dict[str, Any]] = []

    def callback(hwnd: int, _lparam: int) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        if win32gui.IsIconic(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd) or ""
        if not title.strip():
            return True
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width = right - left
        height = bottom - top
        if width <= 1 or height <= 1:
            return True
        pid = resolve_window_pid(hwnd)
        process_path = get_process_path(pid)
        windows.append(
            {
                "hwnd": hwnd,
                "title": title,
                "pid": pid,
                "processPath": process_path or "",
                "ownerName": display_name_from_path(process_path, f"pid-{pid}"),
                "bounds": {"x": left, "y": top, "width": width, "height": height},
            }
        )
        return True

    win32gui.EnumWindows(callback, 0)
    return windows


def list_windows(bundle_id: str | None = None) -> list[dict[str, Any]]:
    """Visible windows (including MINIMIZED ones) of one app, or of all apps.

    Exists so the model can discover the titles to pass as
    `open_application.window_title`: `enum_windows` drops minimized/title-less
    windows, which is right for app discovery but hides a second notepad that
    happens to be minimized.
    """
    wanted = os.path.normcase(str(bundle_id).strip()) if bundle_id else None
    windows: list[dict[str, Any]] = []

    def callback(hwnd: int, _lparam: int) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd) or ""
        if not title.strip():
            return True
        path = get_process_path(resolve_window_pid(hwnd))
        if not path:
            return True
        normalized = os.path.normcase(path)
        if wanted and normalized != wanted:
            return True
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        if right - left <= 1 or bottom - top <= 1:
            return True
        windows.append(
            {
                "title": title,
                "bundleId": normalized,
                "displayName": display_name_from_path(path, "app"),
                "minimized": bool(win32gui.IsIconic(hwnd)),
                "bounds": {
                    "x": int(left),
                    "y": int(top),
                    "width": int(right - left),
                    "height": int(bottom - top),
                },
            }
        )
        return True

    win32gui.EnumWindows(callback, None)
    windows.sort(key=lambda item: (item["displayName"].lower(), item["title"].lower()))
    return windows


def process_identity(path: str | None, pid: int) -> str:
    if path:
        return os.path.normcase(path)
    return f"pid:{pid}"


def frontmost_app() -> dict[str, Any] | None:
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return None
    pid = resolve_window_pid(hwnd)
    path = get_process_path(pid)
    if not path:
        return None
    return {
        "bundleId": os.path.normcase(path),
        "displayName": display_name_from_path(path, f"pid-{pid}"),
        "elevated": process_is_elevated(pid),
        "selfElevated": _SELF_ELEVATED,
    }


def app_under_point(x: int, y: int) -> dict[str, Any] | None:
    hwnd = user32.WindowFromPoint(wintypes.POINT(x, y))
    if hwnd:
        hwnd = win32gui.GetAncestor(hwnd, win32con.GA_ROOT)
        pid = resolve_window_pid(hwnd)
        path = get_process_path(pid)
        if path:
            return {
                "bundleId": os.path.normcase(path),
                "displayName": display_name_from_path(path, f"pid-{pid}"),
                "elevated": process_is_elevated(pid),
                "selfElevated": _SELF_ELEVATED,
            }
    return frontmost_app()


def find_window_displays(bundle_ids: list[str]) -> list[dict[str, Any]]:
    windows = enum_windows()
    displays = get_displays()
    result: list[dict[str, Any]] = []
    normalized_targets = [os.path.normcase(item) for item in bundle_ids]
    for bundle_id in normalized_targets:
        display_ids: set[int] = set()
        for window in windows:
            process_path = os.path.normcase(window["processPath"] or "")
            if not process_path:
                continue
            if process_path != bundle_id:
                continue
            bounds = window["bounds"]
            rect = (bounds["x"], bounds["y"], bounds["x"] + bounds["width"], bounds["y"] + bounds["height"])
            for display in displays:
                display_rect = (
                    display["originX"],
                    display["originY"],
                    display["originX"] + display["width"],
                    display["originY"] + display["height"],
                )
                if intersect(rect, display_rect):
                    display_ids.add(int(display["displayId"]))
        result.append({"bundleId": bundle_id, "displayIds": sorted(display_ids)})
    return result


def choose_display_for_apps(bundle_ids: list[str]) -> int | None:
    """Display holding the first allowlisted app that has a window, or None.

    The macOS resolver chases the host window; that machinery does not exist
    here, so the useful equivalent is "show the model the screen its granted
    apps are actually on". Without this, `COMPUTER_USE_AUTO_TARGET_DISPLAY` was
    a no-op and the first screenshot always landed on the primary display even
    when every granted app lived elsewhere.
    """
    try:
        located = find_window_displays(bundle_ids)
    except Exception:
        return None
    for entry in located:
        display_ids = entry.get("displayIds") or []
        if display_ids:
            return int(display_ids[0])
    return None


def read_reg_value(root, subkey: str, value_name: str) -> str | None:
    try:
        with winreg.OpenKey(root, subkey) as key:
            value, _ = winreg.QueryValueEx(key, value_name)
            if isinstance(value, str) and value.strip():
                return value.strip()
    except OSError:
        return None
    return None


def _strip_icon_index(path: str) -> str:
    """DisplayIcon-style values may carry a trailing icon index, e.g.
    "C:\\app\\icon.exe,0" or "C:\\app\\icon.exe,-101" — negative indices are the
    usual way to point at a non-first icon in the exe. `str.isdigit()` answers
    False for "-101", which left the suffix glued on and produced a bundleId
    that is not a path at all (same failure family as the unexpanded
    `%systemroot%` values: the entry shows up, but nothing can ever match it).
    """
    idx = path.rfind(",")
    if idx == -1:
        return path
    tail = path[idx + 1 :].strip()
    if tail.lstrip("+-").isdigit():
        return path[:idx]
    return path


def expand_registry_path(path: str) -> str:
    """Resolve environment variables inside a registry-supplied path.

    Uninstall `DisplayIcon` and App Paths defaults routinely carry variables —
    PowerShell's App Paths default is `%systemroot%\\system32\\WindowsPowerShell\\
    v1.0\\powershell.exe`. Grants are matched against the live process image
    path, which is always fully expanded, so an unexpanded value becomes a
    bundleId no running process can ever equal: the app shows up as granted and
    is then unoperatable (input gates reject it, `focus_existing_window` finds
    no window, and `prepare_for_action` goes off hunting a different app).
    `expandvars` leaves unknown variables untouched, which still beats dropping
    the entry from the candidate list entirely.
    """
    return os.path.expandvars(path)


def extract_exe_from_command(command: str | None) -> str | None:
    if not command:
        return None
    command = command.strip()
    if not command:
        return None
    if command.startswith('"'):
        end = command.find('"', 1)
        if end > 1:
            return expand_registry_path(_strip_icon_index(command[1:end]))
    # Unquoted. Splitting on whitespace looked reasonable until it turned
    # `C:\Program Files\My App, Inc\app.exe` into `C:\Program` — a value that
    # still looks like a bundleId but matches no process. An executable path
    # ends in `.exe` and its arguments do not, so cut at the extension and keep
    # everything before it.
    expanded = expand_registry_path(command)
    cut = expanded.lower().find(".exe")
    if cut != -1:
        return _strip_icon_index(expanded[: cut + 4])
    parts = command.split()
    return expand_registry_path(parts[0]) if parts else None


def collect_registry_apps(root, subkey: str, out: dict[str, dict[str, Any]]) -> None:
    try:
        with winreg.OpenKey(root, subkey) as key:
            count, _, _ = winreg.QueryInfoKey(key)
            for i in range(count):
                child_name = winreg.EnumKey(key, i)
                child = f"{subkey}\\{child_name}"
                display_name = read_reg_value(root, child, "DisplayName")
                if not display_name:
                    continue
                install_location = read_reg_value(root, child, "InstallLocation")
                display_icon = read_reg_value(root, child, "DisplayIcon")
                app_path = extract_exe_from_command(display_icon)
                if not app_path and install_location:
                    candidate_dir = Path(expand_registry_path(install_location))
                    if candidate_dir.exists():
                        exe_candidates = sorted(candidate_dir.glob("*.exe"))
                        if exe_candidates:
                            app_path = str(exe_candidates[0])
                if not app_path:
                    continue
                identifier = os.path.normcase(app_path)
                out.setdefault(identifier, {"bundleId": identifier, "displayName": display_name, "path": app_path})
    except OSError:
        return


def collect_app_paths(root, subkey: str, out: dict[str, dict[str, Any]]) -> None:
    try:
        with winreg.OpenKey(root, subkey) as key:
            count, _, _ = winreg.QueryInfoKey(key)
            for i in range(count):
                child_name = winreg.EnumKey(key, i)
                child = f"{subkey}\\{child_name}"
                app_path = read_reg_value(root, child, "")
                if not app_path:
                    continue
                app_path = expand_registry_path(app_path.strip())
                identifier = os.path.normcase(app_path)
                # Version resource first: this branch has no DisplayName to
                # prefer, and the raw stem is what produced names like `olk`.
                display_name = file_description(app_path) or Path(app_path).stem
                out.setdefault(
                    identifier,
                    {"bundleId": identifier, "displayName": display_name, "path": app_path},
                )
    except OSError:
        return


def installed_apps() -> list[dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    uninstall_keys = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    app_paths = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
    ]
    for root, key in uninstall_keys:
        collect_registry_apps(root, key, results)
    for root, key in app_paths:
        collect_app_paths(root, key, results)
    return sorted(results.values(), key=lambda item: item["displayName"].lower())


def running_apps() -> list[dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        path = proc.info.get("exe")
        if not path:
            continue
        identifier = os.path.normcase(path)
        results.setdefault(
            identifier,
            {
                "bundleId": identifier,
                "displayName": display_name_from_path(path, proc.info.get("name") or f"pid-{proc.info['pid']}"),
            },
        )
    return sorted(results.values(), key=lambda item: item["displayName"].lower())


CONSOLE_HOST_EXES = {"windowsterminal.exe", "wt.exe", "conhost.exe", "openconsole.exe"}


def _console_host_window() -> int | None:
    """Topmost visible window owned by a terminal host process, if any."""
    found: list[int] = []

    def cb(hwnd: int, _lparam: int) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        if not (win32gui.GetWindowText(hwnd) or "").strip():
            return True
        path = get_process_path(resolve_window_pid(hwnd))
        if path and os.path.basename(os.path.normcase(path)) in CONSOLE_HOST_EXES:
            found.append(hwnd)
        return True

    win32gui.EnumWindows(cb, None)
    return found[0] if found else None


def _process_running(image_path: str) -> bool:
    wanted = os.path.normcase(image_path)
    try:
        for proc in psutil.process_iter(["exe"]):
            try:
                exe = proc.info.get("exe")
            except Exception:
                continue
            if exe and os.path.normcase(exe) == wanted:
                return True
    except Exception:
        return False
    return False


def focus_existing_window(bundle_id: str) -> str:
    """Bring an existing window of this app forward.

    Returns `"focused"`, `"present"` (a window exists but Windows refused the
    focus change), or `"absent"` (nothing to raise — the caller may launch).

    `os.startfile` on an .exe launches unconditionally, so every
    `open_application` call added another window (three calls produced three
    Notepad windows during verification). The tool's contract is "bring to the
    front, launching if necessary" — so look for an existing window first, and
    never launch when one is already there even if raising it failed.

    Uses resolve_window_pid so Store apps are matched by their real host
    process rather than ApplicationFrameHost.
    """
    wanted = os.path.normcase(bundle_id)
    found: list[int] = []

    def callback(hwnd: int, _lparam: int) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        if not (win32gui.GetWindowText(hwnd) or "").strip():
            return True
        path = get_process_path(resolve_window_pid(hwnd))
        if path and os.path.normcase(path) == wanted:
            found.append(hwnd)
        return True

    try:
        win32gui.EnumWindows(callback, None)
    except Exception:
        return False
    if not found:
        # Console clients own no window of their own — Windows Terminal hosts
        # them, so the HWND belongs to the host and the exact-path match above
        # can never succeed. Without this fallback every open_application on a
        # shell launched yet another tab. Bringing the host window forward is
        # the closest honest reading of "bring the app to the front", and it is
        # not a way to drive a session the user never approved: input is gated
        # separately on the frontmost process, which stays the host. Residual
        # imprecision: with several tabs, the visible one may not be the
        # granted app's.
        if not _process_running(wanted):
            return "absent"
        hwnd = _console_host_window()
        if hwnd is None:
            return "absent"
    else:
        hwnd = found[0]
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, SW_RESTORE)
            time.sleep(0.05)
        return "focused" if _force_foreground(hwnd) else "present"
    except Exception:
        return "present"


def window_apps() -> list[dict[str, Any]]:
    """Apps that currently own a visible top-level window.

    `request_access`'s candidate list was registry-only, which misses every
    Store app (Calculator, Photos, …): those have no Uninstall / App Paths entry
    carrying a usable name, yet they are exactly what a computer-use agent gets
    asked to drive. A visible window is the strongest available signal that a
    process is something the user can name, so these get merged into the hint —
    `enum_windows()` already restricts this to on-screen, titled, non-iconic
    windows.
    """
    results: dict[str, dict[str, Any]] = {}
    for window in enum_windows():
        path = window["processPath"]
        if not path:
            continue
        identifier = os.path.normcase(path)
        results.setdefault(
            identifier,
            {
                "bundleId": identifier,
                "displayName": display_name_from_path(path, window["ownerName"]),
                "path": path,
            },
        )
    return sorted(results.values(), key=lambda item: item["displayName"].lower())


def open_app(bundle_id: str) -> str:
    """Return `"focused"`, `"present"`, or `"launched"`.

    Surfaced all the way to the tool result so `open_application` cannot claim
    "Opened" when Windows refused to raise the window — that lie sends the model
    off clicking at coordinates belonging to whatever IS in front.
    """
    target = bundle_id.strip()
    if not target:
        raise RuntimeError("Missing app identifier")
    outcome = focus_existing_window(target)
    if outcome != "absent":
        # Including "present": the app already has a window, so launching would
        # only add a duplicate. The caller reports the refusal instead.
        return outcome
    if os.path.exists(target):
        os.startfile(target)
        return "launched"
    # Both remaining paths must not inherit this process's stdio. The bridge
    # reads the helper with execFile, which resolves on 'close' — every stdio
    # stream at EOF — not on the helper's own exit. A launched app holding the
    # inherited stdout handle keeps that stream open for its whole lifetime, so
    # the tool call hung until the client timed out with `-32603 did not
    # complete` while the app had in fact opened. `os.startfile` is immune
    # (ShellExecute passes no handles down), which is why only the fallbacks
    # ever showed it.
    detached = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    resolved = shutil.which(target)
    if resolved:
        subprocess.Popen([resolved], **detached)
        return "launched"
    subprocess.Popen(["cmd", "/c", "start", "", target], shell=False, **detached)
    return "launched"


def read_clipboard() -> str:
    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        locked = kernel32.GlobalLock(handle)
        if not locked:
            return ""
        try:
            return ctypes.wstring_at(locked)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def write_clipboard(text: str) -> None:
    data = str(text)
    if not user32.OpenClipboard(None):
        raise RuntimeError("OpenClipboard failed")
    try:
        user32.EmptyClipboard()
        size = (len(data) + 1) * ctypes.sizeof(ctypes.c_wchar)
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
        if not handle:
            raise RuntimeError("GlobalAlloc failed")
        locked = kernel32.GlobalLock(handle)
        if not locked:
            kernel32.GlobalFree(handle)
            raise RuntimeError("GlobalLock failed")
        try:
            ctypes.memmove(locked, ctypes.create_unicode_buffer(data), size)
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
            raise RuntimeError("SetClipboardData failed")
    finally:
        user32.CloseClipboard()


def check_permissions() -> dict[str, bool]:
    return {"accessibility": True, "screenRecording": True}


# Distance-proportional pointer glide, mirroring the macOS backend's
# ease-out-cubic motion: 2000 px/sec, capped at 500 ms so a cross-screen jump
# never blocks a tool call longer than that. Gated by
# COMPUTER_USE_MOUSE_ANIMATION, which is OPT-IN (=1 enables; off by default):
# teleporting is faster, and only apps that watch the pointer path — hover-only
# menus, motion-sensitive drop targets — need the glide.
GLIDE_PX_PER_SEC = 2000.0
GLIDE_MAX_SECONDS = 0.5
GLIDE_MIN_SECONDS = 0.01


def _ease_out_cubic(t: float) -> float:
    return 1.0 - (1.0 - t) ** 3


def glide_seconds(x: int, y: int, animate: bool) -> float:
    """Tween duration to reach (x, y). 0.0 means teleport."""
    if not animate:
        return 0.0
    current = pyautogui.position()
    distance = math.hypot(x - current.x, y - current.y)
    duration = min(distance / GLIDE_PX_PER_SEC, GLIDE_MAX_SECONDS)
    return duration if duration >= GLIDE_MIN_SECONDS else 0.0


def move_pointer(x: int, y: int, animate: bool) -> None:
    duration = glide_seconds(x, y, animate)
    if duration <= 0.0:
        pyautogui.moveTo(x, y)
        return
    pyautogui.moveTo(x, y, duration=duration, tween=_ease_out_cubic)


def click(
    x: int,
    y: int,
    button: str,
    count: int,
    modifiers: list[str] | None,
    animate: bool = False,
) -> None:
    move_pointer(x, y, animate)
    if modifiers:
        normalized = [normalize_key(m) for m in modifiers]
        for key in normalized:
            pyautogui.keyDown(key)
        try:
            pyautogui.click(x=x, y=y, button=button, clicks=count, interval=0.08)
        finally:
            for key in reversed(normalized):
                pyautogui.keyUp(key)
    else:
        pyautogui.click(x=x, y=y, button=button, clicks=count, interval=0.08)


def scroll(x: int, y: int, delta_x: int, delta_y: int, animate: bool = False) -> None:
    # Not pyautogui.scroll(): it forwards its "clicks" argument into mouse_event's
    # dwData unscaled, so 3 notches arrive as a wheel delta of 3 — a 1/40 notch that
    # self-drawn toolkits (XCGUI, DirectUI) floor to zero lines and browsers render as
    # sub-pixel drift. Its sign convention is also inverted relative to the executor's
    # screen-coordinate dy. Both axes are scaled here instead.
    move_pointer(x, y, animate)
    if delta_y:
        win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, -int(delta_y) * WHEEL_DELTA, 0)
    if delta_x:
        win32api.mouse_event(win32con.MOUSEEVENTF_HWHEEL, 0, 0, int(delta_x) * WHEEL_DELTA, 0)


def key_action(sequence: str, repeat: int = 1) -> None:
    parts = [normalize_key(part) for part in sequence.split("+") if part.strip()]
    for _ in range(max(1, repeat)):
        if len(parts) == 1:
            pyautogui.press(parts[0])
        else:
            pyautogui.hotkey(*parts, interval=0.02)
        time.sleep(0.01)


def hold_keys(keys: list[str], duration_ms: int) -> None:
    normalized = [normalize_key(k) for k in keys]
    for key in normalized:
        pyautogui.keyDown(key)
    try:
        time.sleep(max(duration_ms, 0) / 1000)
    finally:
        for key in reversed(normalized):
            pyautogui.keyUp(key)


def type_text(text: str) -> None:
    # SendInput with KEYEVENTF_UNICODE: bypasses the IME (a Chinese IME eats
    # the space key as its commit key and swallows non-ASCII entirely with
    # pyautogui.write), and types any Unicode character layout-independently.
    for ch in text:
        if ch == "\n":
            pyautogui.press("enter")
            time.sleep(0.008)
        elif ch == "\t":
            pyautogui.press("tab")
            time.sleep(0.008)
        elif ch == "\r":
            continue
        else:
            _send_unicode_char(ch)
            time.sleep(0.008)


_INPUT_KEYBOARD = 1
_KEYEVENTF_UNICODE = 0x0004
_KEYEVENTF_KEYUP = 0x0002


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = (
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    )


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = (
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    )


class _INPUTUNION(ctypes.Union):
    # Must include MOUSEINPUT so the union (and thus INPUT) is 32/40 bytes on
    # x64 — SendInput rejects a smaller cbSize silently.
    _fields_ = (("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT))


class _INPUT(ctypes.Structure):
    _fields_ = (("type", ctypes.c_ulong), ("union", _INPUTUNION))


def _send_unicode_char(ch: str) -> None:
    code = ord(ch)
    if code > 0xFFFF:
        # Surrogate pair for characters outside the BMP.
        code_high = 0xD800 + ((code - 0x10000) >> 10)
        code_low = 0xDC00 + ((code - 0x10000) & 0x3FF)
        _send_unicode_code_unit(code_high)
        _send_unicode_code_unit(code_low)
    else:
        _send_unicode_code_unit(code)


def _send_unicode_code_unit(code: int) -> None:
    inputs = (_INPUT * 2)()
    inputs[0].type = _INPUT_KEYBOARD
    inputs[0].union.ki = _KEYBDINPUT(0, code, _KEYEVENTF_UNICODE, 0, None)
    inputs[1].type = _INPUT_KEYBOARD
    inputs[1].union.ki = _KEYBDINPUT(0, code, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, 0, None)
    sent = ctypes.windll.user32.SendInput(2, inputs, ctypes.sizeof(_INPUT))
    if sent != 2:
        raise OSError(f"SendInput failed for U+{code:04X} (sent={sent}, size={ctypes.sizeof(_INPUT)})")


def restore_window(hwnd: int) -> None:
    try:
        win32gui.ShowWindow(hwnd, SW_RESTORE)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass


def _force_foreground(hwnd: int) -> bool:
    """Bring `hwnd` forward, reporting whether it actually got there.

    Never raises. A focus-steal refusal is the *normal* outcome for a
    background process, and this runs on every input action via
    `prepare_for_action` — an escaping pywin32 error reached the model as
    `Tool "left_click" failed: (0, 'SetForegroundWindow', 'No error message is
    available')`, which reads as a broken tool and carries nothing to act on.
    `prepare_for_action` deliberately ignores the result: the frontmost gate
    re-reads the real foreground immediately afterwards, so the failure surfaces
    there as a proper `app_not_granted` instead.
    """
    try:
        win32gui.SetForegroundWindow(hwnd)
        return True
    except Exception:
        pass
    # Background processes are not allowed to steal focus — attach to the
    # foreground thread's input queue to earn SetForegroundWindow permission.
    fg = win32gui.GetForegroundWindow()
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = win32process.GetWindowThreadProcessId(fg)[0] if fg else cur_tid
    target_tid = win32process.GetWindowThreadProcessId(hwnd)[0]
    user32.AttachThreadInput(cur_tid, fg_tid, True)
    user32.AttachThreadInput(cur_tid, target_tid, True)
    try:
        win32gui.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False
    finally:
        user32.AttachThreadInput(cur_tid, fg_tid, False)
        user32.AttachThreadInput(cur_tid, target_tid, False)


def prepare_for_action(allowlist: list[str]) -> list[str]:
    """Windows prepare-for-action. The macOS runtime hides non-allowlisted
    apps and defocuses the host; hiding windows on Windows would be far too
    intrusive, so the equivalent here makes sure a granted app's window is
    foreground: the frontmost gate then passes and input reaches the target
    instead of the chat box. Nothing gets hidden — returns []."""
    allow = {a.strip().lower() for a in allowlist if a and a.strip()}
    if not allow:
        return []
    hwnd = win32gui.GetForegroundWindow()
    if hwnd:
        pid = resolve_window_pid(hwnd)
        path = get_process_path(pid)
        if path and os.path.normcase(path) in allow:
            return []  # a granted app is already frontmost
    target: int | None = None
    minimized: int | None = None

    def callback(h: int, _lparam: int) -> bool:
        nonlocal target, minimized
        if target is not None:
            return True  # already hold the topmost visible allowlisted window
        if not win32gui.IsWindowVisible(h):
            return True
        pid = resolve_window_pid(h)
        path = get_process_path(pid)
        if not path or os.path.normcase(path) not in allow:
            return True
        if not (win32gui.GetWindowText(h) or "").strip():
            return True
        if win32gui.IsIconic(h):
            if minimized is None:
                minimized = h
            return True
        target = h  # topmost visible allowlisted window (z-order)
        return True  # never return False — pywin32 turns that into error(2)

    win32gui.EnumWindows(callback, None)
    chosen = target if target is not None else minimized
    if chosen is not None:
        if win32gui.IsIconic(chosen):
            win32gui.ShowWindow(chosen, SW_RESTORE)
            time.sleep(0.05)
        _force_foreground(chosen)
    return []


# ---------------------------------------------------------------------------
# Background-window mode.
#
# PostMessage input + per-window capture: the model drives ONE granted app's
# window while the user keeps the real mouse and keyboard. No SetForegroundWindow
# and no SendInput on this path — the user's foreground is never touched.
#
#   * Input: WM_* messages posted to the app's own window (child-window aware).
#     Works for message-driven UIs — Win32, XCGUI / DirectUI self-drawn windows,
#     WinForms. DirectX-exclusive renderers and apps that poll
#     GetAsyncKeyState instead of consuming messages will not react.
#   * Capture: PrintWindow with PW_RENDERFULLCONTENT (DWM-composited content
#     renders even while the window is occluded). A uniform-dark frame means
#     the app rendered nothing into the GDI surface (typical for GPU/DirectX
#     renderers); the optional `windows-capture` package (Windows Graphics
#     Capture, the OBS mechanism — still pure user mode, no injection) is the
#     fallback tier, tried only in that case.
#   * UIPI: PostMessage to a higher-integrity process SUCCEEDS while the
#     messages are silently dropped — so the elevation check targets the
#     bound window's process and fails loudly, unlike a silent no-op.
#
# This mirrors 大漠插件's "普通后台 + 图色" capability tier. What is deliberately
# NOT implemented is its DLL-injection / DirectX-hook tier: that is exactly the
# pattern antivirus heuristics flag, and this runtime must stay clean.
# ---------------------------------------------------------------------------

PW_CLIENTONLY = getattr(win32con, "PW_CLIENTONLY", 0x1)
PW_RENDERFULLCONTENT = getattr(win32con, "PW_RENDERFULLCONTENT", 0x2)

MAPVK_VK_TO_VSC = 0
KF_EXTENDED = 0x0100
CWP_SKIPINVISIBLE = 0x1
CWP_SKIPTRANSPARENT = 0x2
SW_SHOWNOACTIVATE = 4
WGC_CAPTURE_TIMEOUT_SECS = 5.0

VK_MAP: dict[str, int] = {
    **{chr(i): 0x41 + (i - ord("a")) for i in range(ord("a"), ord("z") + 1)},
    **{str(i): 0x30 + i for i in range(10)},
    "ctrl": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "winleft": 0x5B,
    "esc": 0x1B,
    "enter": 0x0D,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "insert": 0x2D,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "capslock": 0x14,
    "printscreen": 0x2C,
    "apps": 0x5D,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    "minus": 0xBD,
    "equals": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    "`": 0xC0,
}

# Keys whose real keyboards report the extended bit; MapVirtualKeyW answers
# with the numpad scan code for arrows/navigation otherwise, and an app that
# distinguishes arrows from numpad keys would see the wrong one.
EXTENDED_VKS = {
    0x25, 0x26, 0x27, 0x28,  # arrows
    0x21, 0x22, 0x23, 0x24,  # pgup / pgdn / home / end
    0x2D, 0x2E,              # insert / delete
    0x2C, 0x5D,              # printscreen / apps
}

VK_MENU = 0x12
VK_CONTROL = 0x11
VK_SHIFT = 0x10

MK_LBUTTON = win32con.MK_LBUTTON
MK_CONTROL = win32con.MK_CONTROL
MK_SHIFT = win32con.MK_SHIFT

# (button-down, button-up, double-click, down-state MK flag) per button name.
_WINDOW_BUTTONS = {
    "left": (win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP, win32con.WM_LBUTTONDBLCLK, MK_LBUTTON),
    "right": (win32con.WM_RBUTTONDOWN, win32con.WM_RBUTTONUP, win32con.WM_RBUTTONDBLCLK, win32con.MK_RBUTTON),
    "middle": (win32con.WM_MBUTTONDOWN, win32con.WM_MBUTTONUP, win32con.WM_MBUTTONDBLCLK, win32con.MK_MBUTTON),
}


def _vk_for(normalized: str) -> int:
    vk = VK_MAP.get(normalized)
    if vk is None:
        raise ValueError(f"Unsupported key for background input: {normalized}")
    return vk


def _key_lparam(vk: int, key_up: bool) -> int:
    scan = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC) & 0xFF
    flags = 1 | (scan << 16)
    if vk in EXTENDED_VKS:
        flags |= KF_EXTENDED << 16
    if key_up:
        flags |= (1 << 30) | (1 << 31)
    return flags


def _mouse_mk_flags(modifiers: list[str] | None) -> int:
    names = {normalize_key(m) for m in (modifiers or [])}
    flags = 0
    if "ctrl" in names:
        flags |= MK_CONTROL
    if "shift" in names:
        flags |= MK_SHIFT
    return flags


def _client_point_to_screen(hwnd: int, cx: int, cy: int) -> tuple[int, int]:
    pt = wintypes.POINT(int(cx), int(cy))
    if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        raise RuntimeError("ClientToScreen failed")
    return pt.x, pt.y


def _screen_point_to_client(hwnd: int, sx: int, sy: int) -> tuple[int, int]:
    pt = wintypes.POINT(int(sx), int(sy))
    if not user32.ScreenToClient(hwnd, ctypes.byref(pt)):
        raise RuntimeError("ScreenToClient failed")
    return pt.x, pt.y


user32.PostMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = ctypes.c_bool
user32.ChildWindowFromPointEx.argtypes = [wintypes.HWND, wintypes.POINT, ctypes.c_uint]
user32.ChildWindowFromPointEx.restype = wintypes.HWND
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.ClientToScreen.restype = ctypes.c_bool
user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.ScreenToClient.restype = ctypes.c_bool
user32.MapVirtualKeyW.argtypes = [ctypes.c_uint, ctypes.c_uint]
user32.MapVirtualKeyW.restype = ctypes.c_uint
user32.GetFocus.argtypes = []
user32.GetFocus.restype = wintypes.HWND
user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.c_void_p]
user32.GetGUIThreadInfo.restype = ctypes.c_bool
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetClientRect.restype = ctypes.c_bool
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.c_uint]
user32.PrintWindow.restype = ctypes.c_bool
user32.GetWindowDpiAwarenessContext.argtypes = [wintypes.HWND]
user32.GetWindowDpiAwarenessContext.restype = ctypes.c_void_p
user32.AreDpiAwarenessContextsEqual.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.AreDpiAwarenessContextsEqual.restype = wintypes.BOOL
user32.GetDpiForWindow.argtypes = [wintypes.HWND]
user32.GetDpiForWindow.restype = ctypes.c_uint
user32.IsWindowUnicode.argtypes = [wintypes.HWND]
user32.IsWindowUnicode.restype = wintypes.BOOL

# DPI_AWARENESS_CONTEXT_* handle values (winuser.h); equality must go through
# AreDpiAwarenessContextsEqual, never pointer comparison.
_DPI_CTX_PER_MONITOR_AWARE = ctypes.c_void_p(-3)
_DPI_CTX_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)


def _post_message(hwnd: int, msg: int, wparam: int, lparam: int) -> None:
    """Post one message and fail loudly when refused. PostMessage only reports
    failure for a dead window or a full queue; UIPI filtering is silent, which
    is why `_ensure_input_can_reach_window` runs before any of this."""
    if not user32.PostMessageW(hwnd, msg, wparam, lparam):
        raise RuntimeError(
            f"PostMessage failed (msg=0x{msg:04X}) — the target window is likely gone; call open_application to re-select it"
        )


def _window_client_geometry(hwnd: int) -> dict[str, int]:
    left, top, right, bottom = win32gui.GetClientRect(hwnd)
    origin_x, origin_y = _client_point_to_screen(hwnd, 0, 0)
    return {
        "clientOriginX": int(origin_x),
        "clientOriginY": int(origin_y),
        "clientWidth": int(right - left),
        "clientHeight": int(bottom - top),
    }


def _window_title_matches(title: str, wanted: str | None) -> bool:
    """Case-insensitive substring match; an empty filter matches everything."""
    if not wanted:
        return True
    return wanted.strip().lower() in (title or "").lower()


def resolve_target_window(
    bundle_id: str,
    window_title: str | None = None,
) -> dict[str, Any]:
    """Current best window of the bound app, resolved fresh on every call.

    The helper is stateless (one process per command), so a cached hwnd would go
    stale exactly when it matters: the model rebuilds and relaunches the app it
    is testing. Re-resolving by bundleId each call makes hwnd churn a non-event.
    Topmost visible match in z-order wins; a minimized-only match is restored
    with SW_SHOWNOACTIVATE — capture and posted input need a shown window, and
    NOACTIVATE keeps the user's focus untouched, which is the whole point of
    this mode.

    `window_title` is a case-insensitive SUBSTRING filter, for apps with several
    windows (two notepads, several Explorer windows): the topmost match wins.
    It is passed on every window_* command, not just at bind time, because each
    command re-resolves.
    """
    wanted = os.path.normcase(str(bundle_id).strip())
    if not wanted:
        raise RuntimeError("Missing app identifier")
    wanted_title = (window_title or "").strip()
    topmost: int | None = None
    minimized: int | None = None

    def callback(hwnd: int, _lparam: int) -> bool:
        nonlocal topmost, minimized
        if topmost is not None:
            return True  # z-order: first match is the topmost visible one
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd) or ""
        if not title.strip():
            return True
        if not _window_title_matches(title, wanted_title):
            return True
        path = get_process_path(resolve_window_pid(hwnd))
        if not path or os.path.normcase(path) != wanted:
            return True
        if win32gui.IsIconic(hwnd):
            if minimized is None:
                minimized = hwnd
            return True
        topmost = hwnd
        return True

    win32gui.EnumWindows(callback, None)
    hwnd = topmost if topmost is not None else minimized
    if hwnd is None:
        if wanted_title:
            raise RuntimeError(
                f"The target application ({wanted}) has no visible window whose "
                f"title contains {wanted_title!r}. Start it (or drop the title "
                "filter), then call open_application again to re-select it."
            )
        raise RuntimeError(
            f"The target application ({wanted}) currently has no visible window. "
            "Start it, then call open_application again to re-select it."
        )
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        time.sleep(0.05)
        if win32gui.IsIconic(hwnd):
            raise RuntimeError(f"The target window of ({wanted}) is minimized and could not be restored without stealing focus.")

    pid = resolve_window_pid(hwnd)
    geometry = _window_client_geometry(hwnd)
    wx, wy, wx2, wy2 = win32gui.GetWindowRect(hwnd)
    return {
        "hwnd": int(hwnd),
        "title": win32gui.GetWindowText(hwnd) or "",
        "pid": int(pid),
        "bundleId": wanted,
        "windowTitle": wanted_title or None,
        "elevated": process_is_elevated(pid),
        "selfElevated": _SELF_ELEVATED,
        "windowBounds": {"x": int(wx), "y": int(wy), "width": int(wx2 - wx), "height": int(wy2 - wy)},
        **geometry,
    }


def _ensure_input_can_reach_window(hwnd: int) -> None:
    """UIPI guard, retargeted: foreground mode checks the window with focus,
    background mode must check the window it is ABOUT to post to. PostMessage to
    a higher-integrity process returns success while every message is dropped —
    failing loudly is the only way the model ever learns why nothing happened."""
    if _SELF_ELEVATED:
        return
    pid = resolve_window_pid(hwnd)
    if process_is_elevated(pid):
        raise RuntimeError(
            "The target application is running elevated (as administrator). "
            "Windows UIPI silently discards messages posted from a non-elevated "
            "process, so background input would have no effect. Run the "
            "computer-use runtime as administrator to control elevated applications."
        )


def _deepest_client_window(root: int, client_x: int, client_y: int) -> int:
    """Deepest child window under a root-client point, skipping invisible and
    transparent layers. Mouse messages must land on the actual control: WinForms
    buttons are child HWNDs, and a WM_LBUTTONDOWN posted to the root never
    reaches them (DefWindowProc does not forward input to children)."""
    sx, sy = _client_point_to_screen(root, client_x, client_y)
    hwnd = root
    for _ in range(16):  # depth guard; real nesting never comes close
        # Keep PHYSICAL client coordinates. ChildWindowFromPointEx compares
        # against child rects in the CALLER's DPI space (this process is
        # per-monitor v2), unlike the posted message lParam which the target
        # interprets in its own logical space (see _msg_scale). Scaling here
        # too made a virtualized WinForms hit-test walk to the wrong child.
        pt = wintypes.POINT(*_screen_point_to_client(hwnd, sx, sy))
        child = user32.ChildWindowFromPointEx(hwnd, pt, CWP_SKIPINVISIBLE | CWP_SKIPTRANSPARENT)
        if not child or child == hwnd:
            return hwnd
        hwnd = child
    return hwnd


def _window_monitor_scale(hwnd: int) -> float:
    """Effective DPI scale of the monitor a window sits on (1.0 on failure)."""
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        return _monitor_scale_factor(left, top, right - left, bottom - top)
    except Exception:
        return 1.0


def _msg_scale(hwnd: int) -> float:
    """Physical client px → window-procedure message px factor.

    The runtime pins itself to per-monitor v2, so GetClientRect,
    ClientToScreen and the PrintWindow bitmap all speak PHYSICAL pixels. A
    DPI-virtualized target (unaware / system-aware window — most self-drawn
    DirectUI apps) interprets posted message coordinates in its OWN logical
    space instead: physical ÷ the MONITOR's effective scale. Posting physical
    numbers straight through lands every coordinate scaled by that factor
    off-target (150% display → every click 1.5× too far down-right).

    The monitor scale, NOT GetDpiForWindow: an unaware window answers with the
    SYSTEM DPI (96 on a 100%-system / 150%-monitor setup), so the old
    96/GetDpiForWindow ratio was 1.0 and the whole virtualization invisible —
    a WinForms button never received the click. Per-monitor aware targets
    (v1/v2) consume physical coordinates as-is.
    """
    try:
        ctx = user32.GetWindowDpiAwarenessContext(hwnd)
        if not ctx:
            return 1.0
        if user32.AreDpiAwarenessContextsEqual(ctx, _DPI_CTX_PER_MONITOR_AWARE_V2) or \
                user32.AreDpiAwarenessContextsEqual(ctx, _DPI_CTX_PER_MONITOR_AWARE):
            return 1.0
        monitor_scale = _window_monitor_scale(hwnd)
        if monitor_scale > 0:
            return 1.0 / monitor_scale
        dpi = user32.GetDpiForWindow(hwnd)
        if not dpi:
            return 1.0
        return 96.0 / dpi
    except Exception:
        return 1.0


def _point_for_child(root: int, child: int, client_x: int, client_y: int) -> int:
    """MAKELPARAM of the point in the CHILD's message space.

    Screen mapping works in physical pixels (the runtime is per-monitor v2);
    the final step rescales into the child's own message space, which for a
    DPI-virtualized window is its logical client space — see _msg_scale."""
    sx, sy = _client_point_to_screen(root, client_x, client_y)
    lx, ly = _screen_point_to_client(child, sx, sy)
    factor = _msg_scale(child)
    if factor != 1.0:
        lx = round(lx * factor)
        ly = round(ly * factor)
    return ((ly & 0xFFFF) << 16) | (lx & 0xFFFF)


def _keyboard_target_window(root: int) -> int:
    """The app's own focused child, via GetGUIThreadInfo.

    Posted key/char messages must land on the focused control: Notepad's edit
    box is a child HWND, and a WM_CHAR posted to the root is swallowed by
    DefWindowProc. GetGUIThreadInfo reports the thread's focus state even while
    the window is inactive — no queue attaching, no focus stealing.
    """
    tid = win32process.GetWindowThreadProcessId(root)[0]

    class _GUITHREADINFO(ctypes.Structure):
        _fields_ = (
            ("cbSize", ctypes.c_ulong),
            ("flags", ctypes.c_ulong),
            ("hwndActive", wintypes.HWND),
            ("hwndFocus", wintypes.HWND),
            ("hwndCapture", wintypes.HWND),
            ("hwndMenuOwner", wintypes.HWND),
            ("hwndMoveSize", wintypes.HWND),
            ("hwndCaret", wintypes.HWND),
            ("rcCaret", wintypes.RECT),
        )

    info = _GUITHREADINFO()
    info.cbSize = ctypes.sizeof(info)
    if user32.GetGUIThreadInfo(tid, ctypes.byref(info)):
        focus = info.hwndFocus
        if focus and win32gui.IsWindow(focus) and win32gui.IsChild(root, focus):
            return focus
    return root


def _post_key(hwnd: int, vk: int, key_up: bool) -> None:
    alt = vk == VK_MENU
    if key_up:
        msg = win32con.WM_SYSKEYUP if alt else win32con.WM_KEYUP
    else:
        msg = win32con.WM_SYSKEYDOWN if alt else win32con.WM_KEYDOWN
    _post_message(hwnd, msg, vk, _key_lparam(vk, key_up))


def window_click(
    bundle_id: str,
    x: int,
    y: int,
    button: str,
    count: int,
    modifiers: list[str] | None,
    window_title: str | None = None,
) -> None:
    root = resolve_target_window(bundle_id, window_title)["hwnd"]
    _ensure_input_can_reach_window(root)
    button = button or "left"
    if button not in _WINDOW_BUTTONS:
        raise ValueError(f"Unsupported button: {button}")
    down_msg, up_msg, dbl_msg, down_mk = _WINDOW_BUTTONS[button]
    child = _deepest_client_window(root, x, y)
    lparam = _point_for_child(root, child, x, y)
    up_mk = _mouse_mk_flags(modifiers)
    mk = down_mk | up_mk
    mod_vks = [_vk_for(normalize_key(m)) for m in (modifiers or [])]

    # Hover first: apps that track WM_MOUSEMOVE (hover menus, XCGUI state
    # engines) treat a click without motion as the pointer never having arrived.
    # wParam 0: the modifiers are not pressed yet (they go down below); carrying
    # their MK_* flags here would report a key state the app cannot have.
    _post_message(child, win32con.WM_MOUSEMOVE, 0, lparam)
    for vk in mod_vks:
        _post_key(child, vk, False)
    try:
        for i in range(max(1, count)):
            if i:
                # Clicks 2..N arrive as double-click messages; apps register
                # CS_DBLCLKS and expect the sequence DOWN UP DBLCLK UP.
                _post_message(child, dbl_msg, mk, lparam)
                _post_message(child, up_msg, up_mk, lparam)
            else:
                _post_message(child, down_msg, mk, lparam)
                _post_message(child, up_msg, up_mk, lparam)
            time.sleep(0.03)
    finally:
        for vk in reversed(mod_vks):
            _post_key(child, vk, True)


def window_type(
    bundle_id: str,
    text: str,
    encoding: str = "auto",
    window_title: str | None = None,
) -> None:
    root = resolve_target_window(bundle_id, window_title)["hwnd"]
    _ensure_input_can_reach_window(root)
    child = _keyboard_target_window(root)
    # Some wrappers register a Unicode window class around an ANSI core
    # (xcgui's Edit treats WM_CHAR's wParam as MBCS bytes despite
    # IsWindowUnicode() == True), so the window-class probe lies there.
    # `encoding` lets the server override the probe: "mbcs" posts the ANSI
    # codepage byte stream, "utf16" forces UTF-16 units, "auto" probes.
    if encoding == "mbcs":
        unicode_target = False
    elif encoding == "utf16":
        unicode_target = True
    else:
        unicode_target = bool(user32.IsWindowUnicode(child))
    for ch in str(text or ""):
        if ch == "\n":
            # Enter as a real key: WM_CHAR alone carries no key state, and
            # some controls only react to the KEYDOWN.
            vk = VK_MAP["enter"]
            _post_key(child, vk, False)
            _post_message(child, win32con.WM_CHAR, 0x0D, _key_lparam(vk, False))
            _post_key(child, vk, True)
        elif ch == "\t":
            vk = VK_MAP["tab"]
            _post_key(child, vk, False)
            _post_message(child, win32con.WM_CHAR, 0x09, _key_lparam(vk, False))
            _post_key(child, vk, True)
        elif ch == "\r":
            continue
        elif unicode_target:
            # WM_CHAR takes UTF-16 code units on a Unicode window class —
            # Chinese text posts natively, no IME, no keyboard layout involved.
            code = ord(ch)
            if code > 0xFFFF:
                code_high = 0xD800 + ((code - 0x10000) >> 10)
                code_low = 0xDC00 + ((code - 0x10000) & 0x3FF)
                units = (code_high, code_low)
            else:
                units = (code,)
            for unit in units:
                _post_message(child, win32con.WM_CHAR, unit, 0)
        else:
            # ANSI window class (RegisterClassA — most self-drawn DirectUI
            # apps): WM_CHAR carries ONE MBCS byte per message. Posting UTF-16
            # code units there gets them reinterpreted as DBCS bytes, so
            # "中文测试" arrives as garbage like "-噢K错". Re-encode into the
            # ANSI codepage (GBK on zh-CN systems) and post byte by byte.
            payload = ch.encode("mbcs", errors="replace")
            for byte in payload:
                _post_message(child, win32con.WM_CHAR, byte, 0)
        time.sleep(0.008)


def window_key(
    bundle_id: str,
    sequence: str,
    repeat: int,
    window_title: str | None = None,
) -> None:
    root = resolve_target_window(bundle_id, window_title)["hwnd"]
    _ensure_input_can_reach_window(root)
    child = _keyboard_target_window(root)
    names = [part for part in str(sequence).split("+") if part.strip()]
    if not names:
        raise ValueError("Key sequence is empty")
    parts = [_vk_for(normalize_key(part)) for part in names]
    for _ in range(max(1, repeat)):
        for vk in parts[:-1]:
            _post_key(child, vk, False)
        try:
            _post_key(child, parts[-1], False)
            time.sleep(0.02)
        finally:
            _post_key(child, parts[-1], True)
            for vk in reversed(parts[:-1]):
                _post_key(child, vk, True)
        time.sleep(0.01)


def window_hold_key(
    bundle_id: str,
    key_names: list[str],
    duration_ms: int,
    window_title: str | None = None,
) -> None:
    root = resolve_target_window(bundle_id, window_title)["hwnd"]
    _ensure_input_can_reach_window(root)
    child = _keyboard_target_window(root)
    vks = [_vk_for(normalize_key(k)) for k in key_names]
    for vk in vks:
        _post_key(child, vk, False)
    try:
        time.sleep(max(duration_ms, 0) / 1000)
    finally:
        for vk in reversed(vks):
            _post_key(child, vk, True)


def window_scroll(
    bundle_id: str,
    x: int,
    y: int,
    delta_x: int,
    delta_y: int,
    window_title: str | None = None,
) -> None:
    root = resolve_target_window(bundle_id, window_title)["hwnd"]
    _ensure_input_can_reach_window(root)
    child = _deepest_client_window(root, x, y)
    # WM_MOUSEWHEEL's lParam is SCREEN coordinates (GetMessagePos space), not
    # client coordinates — mapped into the target's message space, which for a
    # DPI-virtualized window is its logical screen space (see _msg_scale).
    sx, sy = _client_point_to_screen(root, x, y)
    factor = _msg_scale(child)
    lparam = ((round(sy * factor) & 0xFFFF) << 16) | (round(sx * factor) & 0xFFFF)
    # Same sign/delta semantics as the foreground `scroll`: the executor's dy is
    # screen-space (positive = up), wheel messages want positive = up, and both
    # axes must be scaled by WHEEL_DELTA — the whole reason pyautogui.scroll was
    # banned in foreground mode applies to the posted message too.
    if delta_y:
        delta = (-int(delta_y) * WHEEL_DELTA) & 0xFFFF
        _post_message(child, win32con.WM_MOUSEWHEEL, (delta << 16) | 0, lparam)
    if delta_x:
        delta = (int(delta_x) * WHEEL_DELTA) & 0xFFFF
        _post_message(child, win32con.WM_MOUSEHWHEEL, (delta << 16) | 0, lparam)


def window_drag(
    bundle_id: str,
    from_point: dict[str, int] | None,
    to_point: dict[str, int],
    window_title: str | None = None,
) -> None:
    root = resolve_target_window(bundle_id, window_title)["hwnd"]
    _ensure_input_can_reach_window(root)
    to_x = int(to_point["x"])
    to_y = int(to_point["y"])
    if from_point:
        from_x, from_y = int(from_point["x"]), int(from_point["y"])
    else:
        # Foreground mode defaults to the current cursor; background mode has
        # none, so the client-area centre is the deterministic stand-in.
        geom = _window_client_geometry(root)
        from_x, from_y = geom["clientWidth"] // 2, geom["clientHeight"] // 2
    child = _deepest_client_window(root, from_x, from_y)
    down_lparam = _point_for_child(root, child, from_x, from_y)
    _post_message(child, win32con.WM_MOUSEMOVE, 0, down_lparam)
    _post_message(child, win32con.WM_LBUTTONDOWN, MK_LBUTTON, down_lparam)
    steps = 8
    for i in range(1, steps + 1):
        cx = round(from_x + (to_x - from_x) * i / steps)
        cy = round(from_y + (to_y - from_y) * i / steps)
        lparam = _point_for_child(root, child, cx, cy)
        _post_message(child, win32con.WM_MOUSEMOVE, MK_LBUTTON, lparam)
        time.sleep(0.01)
    _post_message(child, win32con.WM_LBUTTONUP, 0, lparam)


def window_move(
    bundle_id: str,
    x: int,
    y: int,
    window_title: str | None = None,
) -> None:
    root = resolve_target_window(bundle_id, window_title)["hwnd"]
    _ensure_input_can_reach_window(root)
    child = _deepest_client_window(root, x, y)
    _post_message(child, win32con.WM_MOUSEMOVE, 0, _point_for_child(root, child, x, y))


def window_mouse_down(
    bundle_id: str,
    x: int | None,
    y: int | None,
    window_title: str | None = None,
) -> None:
    root = resolve_target_window(bundle_id, window_title)["hwnd"]
    _ensure_input_can_reach_window(root)
    geom = _window_client_geometry(root)
    cx = int(x) if x is not None else geom["clientWidth"] // 2
    cy = int(y) if y is not None else geom["clientHeight"] // 2
    child = _deepest_client_window(root, cx, cy)
    _post_message(child, win32con.WM_MOUSEMOVE, 0, _point_for_child(root, child, cx, cy))
    _post_message(child, win32con.WM_LBUTTONDOWN, MK_LBUTTON, _point_for_child(root, child, cx, cy))


def window_mouse_up(
    bundle_id: str,
    x: int | None,
    y: int | None,
    window_title: str | None = None,
) -> None:
    root = resolve_target_window(bundle_id, window_title)["hwnd"]
    _ensure_input_can_reach_window(root)
    geom = _window_client_geometry(root)
    cx = int(x) if x is not None else geom["clientWidth"] // 2
    cy = int(y) if y is not None else geom["clientHeight"] // 2
    child = _deepest_client_window(root, cx, cy)
    _post_message(child, win32con.WM_LBUTTONUP, 0, _point_for_child(root, child, cx, cy))


# ---------------------------------------------------------------------------
# UI Automation channel (optional, explicit).
#
# WPF/XAML apps ignore posted mouse/keyboard messages (their input provider
# reads the real message queue position / activation state), but expose a full
# UIA tree. This channel is pure user-mode COM — no injection, no hooks, no
# cursor movement — and is used only when the caller explicitly asks for it
# (left_click/type `via_uia: true`). It is the reliable route for WPF buttons
# and text boxes; the message path stays the default for Win32/WinForms/XCGUI.
#
# comtypes is an OPTIONAL dependency: without it these commands fail with an
# install hint instead of breaking the message channel.
# ---------------------------------------------------------------------------

_UIA_CACHE: dict[str, Any] = {}


def _uia_automation():
    cached = _UIA_CACHE.get("automation")
    if cached:
        return cached
    try:
        import comtypes.client  # type: ignore
    except Exception:
        raise RuntimeError(
            "The UI Automation channel needs the optional `comtypes` package in "
            "the runtime venv: pip install comtypes"
        )
    try:
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as UIA  # type: ignore

        automation = comtypes.client.CreateObject(
            UIA.CUIAutomation, interface=UIA.IUIAutomation
        )
    except Exception as exc:
        raise RuntimeError(f"UI Automation is unavailable: {exc}") from exc
    cached = (automation, UIA)
    _UIA_CACHE["automation"] = cached
    return cached


def _uia_element_at(target: dict[str, Any], client_x: int, client_y: int):
    """Deepest element of the TARGET WINDOW tree whose bounds contain the point.

    Not ElementFromPoint: that answers with whatever is topmost on the screen,
    so an occluded target (the whole point of background mode) resolves to the
    window covering it — a real run returned Explorer's list items for a WPF
    text box. FindAll walks the bound window's own tree, independent of z-order.
    """
    automation, UIA = _uia_automation()
    sx, sy = _client_point_to_screen(target["hwnd"], client_x, client_y)
    try:
        root = automation.ElementFromHandle(target["hwnd"])
        elements = root.FindAll(UIA.TreeScope_Descendants, automation.CreateTrueCondition())
    except Exception as exc:
        raise RuntimeError(
            f"UI Automation could not walk the target window tree: {exc}"
        ) from exc
    best = root
    best_area: int | None = None
    for index in range(elements.Length):
        try:
            element = elements.GetElement(index)
            rect = element.CurrentBoundingRectangle
        except Exception:
            continue
        if rect.left <= sx < rect.right and rect.top <= sy < rect.bottom:
            area = max(1, (rect.right - rect.left) * (rect.bottom - rect.top))
            if best_area is None or area < best_area:
                best, best_area = element, area
    return best


def _uia_parent(automation: Any, element: Any) -> Any:
    try:
        parent = automation.ControlViewWalker.GetParentElement(element)
    except Exception:
        return None
    # comtypes hands back a NULL POINTER (truthy object, NULL COM ptr) at the
    # desktop root; treat it as "no parent" instead of letting the next
    # property access raise ValueError.
    return parent if parent else None


def _uia_try(element: Any, UIA: Any, pattern_id: int, interface: Any, method: str, *args) -> bool:
    try:
        pattern = element.GetCurrentPattern(pattern_id)
        pattern = pattern.QueryInterface(interface)
        getattr(pattern, method)(*args)
        return True
    except Exception:
        return False


_UIA_ACTIONS = ("default", "invoke", "select", "expand", "collapse", "toggle")


def _uia_chain(automation: Any, target: dict[str, Any], x: int, y: int) -> list[Any]:
    chain: list[Any] = []
    node = _uia_element_at(target, x, y)
    for _ in range(8):
        if node is None:
            break
        chain.append(node)
        node = _uia_parent(automation, node)
    return chain


def _uia_first(chain: list[Any], UIA: Any, pattern_id: int, interface: Any, method: str) -> bool:
    for node in chain:
        if _uia_try(node, UIA, pattern_id, interface, method):
            return True
    return False


def uia_invoke(
    bundle_id: str,
    x: int,
    y: int,
    window_title: str | None = None,
    action: str = "default",
) -> None:
    """Invoke the control at client px (x, y) via UI Automation.

    `action` picks the pattern: `default` (Invoke → Select → Toggle → Legacy
    DoDefaultAction) or one of `invoke` / `select` / `expand` / `collapse` /
    `toggle`. Invoke is tried across the WHOLE chain first in the default path:
    the deepest text element often exposes LegacyIAccessiblePattern with a
    no-op DoDefaultAction, which must not shadow the button's real Invoke one
    level up.
    """
    if action not in _UIA_ACTIONS:
        raise ValueError(f"Unsupported UIA action: {action}")
    target = resolve_target_window(bundle_id, window_title)
    _ensure_input_can_reach_window(target["hwnd"])
    automation, UIA = _uia_automation()
    chain = _uia_chain(automation, target, x, y)

    if action == "invoke":
        ok = _uia_first(
            chain, UIA, UIA.UIA_InvokePatternId, UIA.IUIAutomationInvokePattern, "Invoke"
        )
    elif action == "select":
        ok = _uia_first(
            chain,
            UIA,
            UIA.UIA_SelectionItemPatternId,
            UIA.IUIAutomationSelectionItemPattern,
            "Select",
        )
    elif action == "expand":
        ok = _uia_first(
            chain,
            UIA,
            UIA.UIA_ExpandCollapsePatternId,
            UIA.IUIAutomationExpandCollapsePattern,
            "Expand",
        )
    elif action == "collapse":
        ok = _uia_first(
            chain,
            UIA,
            UIA.UIA_ExpandCollapsePatternId,
            UIA.IUIAutomationExpandCollapsePattern,
            "Collapse",
        )
    elif action == "toggle":
        ok = _uia_first(
            chain, UIA, UIA.UIA_TogglePatternId, UIA.IUIAutomationTogglePattern, "Toggle"
        )
    else:  # default
        ok = (
            _uia_first(
                chain, UIA, UIA.UIA_InvokePatternId, UIA.IUIAutomationInvokePattern, "Invoke"
            )
            or _uia_first(
                chain,
                UIA,
                UIA.UIA_SelectionItemPatternId,
                UIA.IUIAutomationSelectionItemPattern,
                "Select",
            )
            or _uia_first(
                chain, UIA, UIA.UIA_TogglePatternId, UIA.IUIAutomationTogglePattern, "Toggle"
            )
            or _uia_first(
                chain,
                UIA,
                UIA.UIA_LegacyIAccessiblePatternId,
                UIA.IUIAutomationLegacyIAccessiblePattern,
                "DoDefaultAction",
            )
        )
    if not ok:
        raise RuntimeError(
            f"No UI Automation element at that point supports the '{action}' "
            "action — the control may not expose that pattern; use foreground mode."
        )


def uia_set_value(
    bundle_id: str,
    x: int,
    y: int,
    text: str,
    window_title: str | None = None,
    append: bool = False,
) -> None:
    """Set (or append to) the value of the control at client px (x, y).

    ValuePattern.SetValue has no caret: this replaces the whole field unless
    `append` is set, in which case CurrentValue is read first and the text is
    concatenated. That is the honest semantic for WPF/XAML inputs, which the
    message channel cannot reach at all.
    """
    target = resolve_target_window(bundle_id, window_title)
    _ensure_input_can_reach_window(target["hwnd"])
    automation, UIA = _uia_automation()
    chain = _uia_chain(automation, target, x, y)
    payload = str(text or "")

    for pattern_id, interface in (
        (UIA.UIA_ValuePatternId, UIA.IUIAutomationValuePattern),
        (UIA.UIA_LegacyIAccessiblePatternId, UIA.IUIAutomationLegacyIAccessiblePattern),
    ):
        for node in chain:
            try:
                pattern = node.GetCurrentPattern(pattern_id).QueryInterface(interface)
            except Exception:
                continue
            value = payload
            if append:
                try:
                    value = str(pattern.CurrentValue or "") + payload
                except Exception:
                    value = payload
            try:
                pattern.SetValue(value)
                return
            except Exception:
                continue
    raise RuntimeError(
        "The control at that point does not expose ValuePattern/"
        "LegacyIAccessible SetValue — use the message channel (`type`) or "
        "foreground mode."
    )


def _near_uniform_dark(image: Image.Image) -> bool:
    """A PrintWindow that got nothing from the app renders a uniform
    near-black frame (GPU/DirectX renderers never draw into the GDI surface).
    A uniform frame alone is NOT proof — an empty notepad client is uniform
    white — so only uniform AND dark counts."""
    extrema = image.convert("RGB").getextrema()
    return all(mx <= 8 and mx - _mn <= 2 for _mn, mx in extrema)


def _is_black_region(image: Image.Image) -> bool:
    """True when every channel is near-black (an empty margin, not content)."""
    if image.width <= 0 or image.height <= 0:
        return True
    return all(mx <= 8 for _mn, mx in image.convert("RGB").getextrema())


def _stretch_virtualized_capture(image: Image.Image, hwnd: int, cw: int, ch: int) -> Image.Image:
    """Fill a DPI-virtualized PrintWindow capture out to the PHYSICAL client area.

    PrintWindow renders such a window in its OWN logical space: on a 150%
    display a 930x570 physical client comes back as 620x380 of content in the
    top-left corner with black margins. The screenshot frame is physical
    (GetClientRect / scaleCoord / _msg_scale all speak physical), so handing
    that image back would put the model's coordinates in LOGICAL space and
    _msg_scale would then scale them a second time — a WinForms button at
    logical (80,140) ended up receiving (53,93) and the click vanished.
    Stretching the content to the physical size keeps image pixels == the
    coordinates _point_for_child expects. A window that already renders
    physical (no black margins) is left untouched."""
    if cw <= 1 or ch <= 1:
        return image
    factor = _msg_scale(hwnd)
    if factor == 1.0:
        return image
    logical_w = max(1, round(cw * factor))
    logical_h = max(1, round(ch * factor))
    if (logical_w, logical_h) == (cw, ch):
        return image
    right_empty = logical_w >= cw or _is_black_region(image.crop((logical_w, 0, cw, ch)))
    bottom_empty = logical_h >= ch or _is_black_region(image.crop((0, logical_h, cw, ch)))
    if not (right_empty and bottom_empty):
        return image
    content = image.crop((0, 0, min(logical_w, cw), min(logical_h, ch)))
    return content.resize((cw, ch), Image.Resampling.LANCZOS)


def _wgc_capture(hwnd: int, target: dict[str, Any]) -> Image.Image | None:
    """Windows Graphics Capture one-shot for hwnd — the OBS mechanism, pure
    user mode (no injection, no hooks). Renders occluded and GPU-composited
    windows that PrintWindow cannot. Optional tier: returns None when the
    `windows-capture` package is not installed or yields no frame in time.
    Frames cover the whole window, so they are cropped back to the client
    rect to stay consistent with the PrintWindow tier."""
    try:
        from windows_capture import WindowsCapture  # type: ignore
    except Exception:
        return None
    frames: list[Any] = []
    cap = WindowsCapture(cursor_capture=False, draw_border=False, window_hwnd=int(hwnd))

    @cap.event
    def on_frame_arrived(frame: Any, capture_control: Any) -> None:
        frames.append(frame)
        capture_control.stop()

    @cap.event
    def on_closed() -> None:
        pass

    try:
        control = cap.start_free_threaded()
    except Exception:
        return None
    deadline = time.time() + WGC_CAPTURE_TIMEOUT_SECS
    while time.time() < deadline and not frames:
        time.sleep(0.05)
    try:
        control.stop()
    except Exception:
        pass
    if not frames:
        return None
    frame = frames[0]
    buffer = frame.frame_buffer
    image = Image.frombuffer("RGB", (frame.width, frame.height), buffer.tobytes(), "raw", "BGRX", 0, 1)
    ox = target["clientOriginX"] - target["windowBounds"]["x"]
    oy = target["clientOriginY"] - target["windowBounds"]["y"]
    cw, ch = target["clientWidth"], target["clientHeight"]
    left = max(0, min(ox, frame.width - 1))
    top = max(0, min(oy, frame.height - 1))
    right = max(left + 1, min(ox + cw, frame.width))
    bottom = max(top + 1, min(oy + ch, frame.height))
    return image.crop((left, top, right, bottom))


def _print_window_capture(hwnd: int, width: int, height: int) -> Image.Image:
    """Render the window's client area into a memory bitmap. The DC is created
    from the window DC and PrintWindow renders into it even while the window is
    occluded — that is what makes background capture possible at all."""
    dc_handle = win32gui.GetDC(hwnd)
    try:
        src_dc = win32ui.CreateDCFromHandle(dc_handle)
        mem_dc = src_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        selected: Any = None
        try:
            bitmap.CreateCompatibleBitmap(src_dc, width, height)
            selected = mem_dc.SelectObject(bitmap)
            sent = user32.PrintWindow(hwnd, mem_dc.GetSafeHdc(), PW_CLIENTONLY | PW_RENDERFULLCONTENT)
            if not sent:
                # PW_RENDERFULLCONTENT needs 8.1+; plain client-only render is
                # the legacy fallback (static content still renders there).
                sent = user32.PrintWindow(hwnd, mem_dc.GetSafeHdc(), PW_CLIENTONLY)
            if not sent:
                raise RuntimeError("PrintWindow failed")
            info = bitmap.GetInfo()
            data = bitmap.GetBitmapBits(True)
            return Image.frombuffer(
                "RGB", (info["bmWidth"], info["bmHeight"]), data, "raw", "BGRX", 0, 1
            )
        finally:
            if selected is not None:
                try:
                    mem_dc.SelectObject(selected)
                except Exception:
                    pass
            try:
                win32gui.DeleteObject(bitmap.GetHandle())
            except Exception:
                pass
            try:
                mem_dc.DeleteDC()
                src_dc.DeleteDC()
            except Exception:
                pass
    finally:
        win32gui.ReleaseDC(hwnd, dc_handle)


def window_screenshot(
    bundle_id: str,
    region: dict[str, int] | None,
    resize: tuple[int, int] | None,
    coord_grid: bool,
    window_title: str | None = None,
) -> dict[str, Any]:
    target = resolve_target_window(bundle_id, window_title)
    hwnd = target["hwnd"]
    cw, ch = target["clientWidth"], target["clientHeight"]
    if cw <= 0 or ch <= 0:
        raise RuntimeError("The target window reports a zero-sized client area.")
    image = _print_window_capture(hwnd, cw, ch)
    source = "printwindow"
    if _near_uniform_dark(image):
        wgc = _wgc_capture(hwnd, target)
        if wgc is not None and not _near_uniform_dark(wgc):
            image = wgc
            source = "wgc"
    if source == "printwindow":
        # DPI-virtualized targets render logical-sized content into the
        # top-left of the physical bitmap; stretch it so image pixels stay in
        # the physical frame the click path consumes (see the helper).
        image = _stretch_virtualized_capture(image, hwnd, cw, ch)
    if _near_uniform_dark(image):
        raise RuntimeError(
            "The target window rendered an empty (uniform dark) frame. It is "
            "likely GPU-rendered (DirectX) or in a state where neither PrintWindow "
            "nor the Windows Graphics Capture fallback can read its content. "
            "Optional fix: install `windows-capture` into the runtime venv "
            "(pip install windows-capture) to enable the WGC fallback tier."
        )
    if region:
        rx = max(0, min(int(region["x"]), cw - 1))
        ry = max(0, min(int(region["y"]), ch - 1))
        rw = max(1, min(int(region["width"]), cw - rx))
        rh = max(1, min(int(region["height"]), ch - ry))
        image = image.crop((rx, ry, rx + rw, ry + rh))
    result = _finalize_capture(image, resize, coord_grid)
    result.update(
        {
            "displayWidth": cw,
            "displayHeight": ch,
            "originX": target["clientOriginX"],
            "originY": target["clientOriginY"],
            "clientWidth": cw,
            "clientHeight": ch,
            "clientOriginX": target["clientOriginX"],
            "clientOriginY": target["clientOriginY"],
            "windowBounds": target["windowBounds"],
            "source": source,
            # Present only for a cropped capture: displayWidth/Height still
            # describe the WHOLE client area (the window_* commands' frame),
            # so a region image must never be stored as a coordinate anchor.
            "region": (
                {"x": rx, "y": ry, "width": rw, "height": rh} if region else None
            ),
        }
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command")
    parser.add_argument("--payload", default="{}")
    args = parser.parse_args()
    payload = json.loads(args.payload)

    try:
        command = args.command
        if command == "check_permissions":
            json_output({"ok": True, "result": check_permissions()})
            return 0
        if command == "list_displays":
            json_output({"ok": True, "result": get_displays()})
            return 0
        if command == "get_display_size":
            json_output({"ok": True, "result": choose_display(payload.get("displayId"))})
            return 0
        if command == "screenshot":
            resize = None
            if payload.get("targetWidth") and payload.get("targetHeight"):
                resize = (int(payload["targetWidth"]), int(payload["targetHeight"]))
            result = capture_display(
                payload.get("displayId"), resize, bool(payload.get("coordGrid"))
            )
            json_output({"ok": True, "result": result})
            return 0
        if command == "resolve_prepare_capture":
            resize = None
            if payload.get("targetWidth") and payload.get("targetHeight"):
                resize = (int(payload["targetWidth"]), int(payload["targetHeight"]))
            # preferredDisplayId wins when set: it carries the model's explicit
            # switch_display pin or the host's earlier resolution. Only fall back
            # to app co-location when nothing is pinned AND the caller asked for
            # auto-resolution (the model has not picked a screen this turn).
            display_id = payload.get("preferredDisplayId")
            if display_id is None and payload.get("autoResolve"):
                display_id = choose_display_for_apps(
                    list(payload.get("allowlistBundleIds") or [])
                )
            result = capture_display(display_id, resize, bool(payload.get("coordGrid")))
            result["hidden"] = []
            result["resolvedDisplayId"] = result["displayId"]
            json_output({"ok": True, "result": result})
            return 0
        if command == "zoom":
            resize = None
            if payload.get("targetWidth") and payload.get("targetHeight"):
                resize = (int(payload["targetWidth"]), int(payload["targetHeight"]))
            region = {
                "left": int(payload["x"]),
                "top": int(payload["y"]),
                "width": int(payload["width"]),
                "height": int(payload["height"]),
            }
            json_output({"ok": True, "result": capture_monitor(region, resize)})
            return 0
        if command == "prepare_for_action":
            json_output({"ok": True, "result": prepare_for_action(list(payload.get("allowlistBundleIds") or []))})
            return 0
        if command == "preview_hide_set":
            json_output({"ok": True, "result": []})
            return 0
        if command == "find_window_displays":
            json_output({"ok": True, "result": find_window_displays(list(payload.get("bundleIds") or []))})
            return 0
        if command == "key":
            _ensure_input_can_reach_foreground()
            key_action(str(payload["keySequence"]), int(payload.get("repeat") or 1))
            json_output({"ok": True, "result": True})
            return 0
        if command == "hold_key":
            _ensure_input_can_reach_foreground()
            hold_keys(list(payload.get("keyNames") or []), int(payload.get("durationMs") or 0))
            json_output({"ok": True, "result": True})
            return 0
        if command == "type":
            _ensure_input_can_reach_foreground()
            type_text(str(payload.get("text") or ""))
            json_output({"ok": True, "result": True})
            return 0
        if command == "click":
            _ensure_input_can_reach_foreground()
            click(
                int(payload["x"]),
                int(payload["y"]),
                str(payload.get("button") or "left"),
                int(payload.get("count") or 1),
                payload.get("modifiers"),
                bool(payload.get("animate")),
            )
            json_output({"ok": True, "result": True})
            return 0
        if command == "drag":
            _ensure_input_can_reach_foreground()
            animate = bool(payload.get("animate"))
            from_point = payload.get("from")
            if from_point:
                move_pointer(int(from_point["x"]), int(from_point["y"]), animate)
            to_x = int(payload["to"]["x"])
            to_y = int(payload["to"]["y"])
            # Never below the original 0.2s: a zero-duration drag reads as a
            # teleport and some drop targets never see the hover.
            pyautogui.dragTo(
                to_x,
                to_y,
                duration=max(0.2, glide_seconds(to_x, to_y, animate)),
                button="left",
            )
            json_output({"ok": True, "result": True})
            return 0
        if command == "move_mouse":
            _ensure_input_can_reach_foreground()
            move_pointer(int(payload["x"]), int(payload["y"]), bool(payload.get("animate")))
            json_output({"ok": True, "result": True})
            return 0
        if command == "scroll":
            _ensure_input_can_reach_foreground()
            scroll(
                int(payload["x"]),
                int(payload["y"]),
                int(payload.get("deltaX") or 0),
                int(payload.get("deltaY") or 0),
                bool(payload.get("animate")),
            )
            json_output({"ok": True, "result": True})
            return 0
        if command == "mouse_down":
            pyautogui.mouseDown(button="left")
            json_output({"ok": True, "result": True})
            return 0
        if command == "mouse_up":
            pyautogui.mouseUp(button="left")
            json_output({"ok": True, "result": True})
            return 0
        if command == "cursor_position":
            x, y = pyautogui.position()
            json_output({"ok": True, "result": {"x": int(x), "y": int(y)}})
            return 0
        if command == "frontmost_app":
            json_output({"ok": True, "result": frontmost_app()})
            return 0
        if command == "app_under_point":
            json_output({"ok": True, "result": app_under_point(int(payload["x"]), int(payload["y"]))})
            return 0
        if command == "list_installed_apps":
            json_output({"ok": True, "result": installed_apps()})
            return 0
        if command == "list_running_apps":
            json_output({"ok": True, "result": running_apps()})
            return 0
        if command == "list_window_apps":
            json_output({"ok": True, "result": window_apps()})
            return 0
        if command == "open_app":
            json_output({"ok": True, "result": open_app(str(payload["bundleId"]))})
            return 0
        if command == "read_clipboard":
            json_output({"ok": True, "result": read_clipboard()})
            return 0
        if command == "write_clipboard":
            write_clipboard(str(payload.get("text") or ""))
            json_output({"ok": True, "result": True})
            return 0
        if command == "list_windows":
            json_output({"ok": True, "result": list_windows(payload.get("bundleId"))})
            return 0
        if command == "resolve_target_window":
            json_output(
                {
                    "ok": True,
                    "result": resolve_target_window(
                        str(payload["bundleId"]), payload.get("windowTitle")
                    ),
                }
            )
            return 0
        if command == "window_screenshot":
            resize = None
            if payload.get("targetWidth") and payload.get("targetHeight"):
                resize = (int(payload["targetWidth"]), int(payload["targetHeight"]))
            region = payload.get("region")
            json_output(
                {
                    "ok": True,
                    "result": window_screenshot(
                        str(payload["bundleId"]),
                        region,
                        resize,
                        bool(payload.get("coordGrid")),
                        payload.get("windowTitle"),
                    ),
                }
            )
            return 0
        if command == "window_click":
            window_click(
                str(payload["bundleId"]),
                int(payload["x"]),
                int(payload["y"]),
                str(payload.get("button") or "left"),
                int(payload.get("count") or 1),
                payload.get("modifiers"),
                payload.get("windowTitle"),
            )
            json_output({"ok": True, "result": True})
            return 0
        if command == "window_type":
            window_type(
                str(payload["bundleId"]),
                str(payload.get("text") or ""),
                str(payload.get("encoding") or "auto"),
                payload.get("windowTitle"),
            )
            json_output({"ok": True, "result": True})
            return 0
        if command == "window_key":
            window_key(
                str(payload["bundleId"]),
                str(payload["keySequence"]),
                int(payload.get("repeat") or 1),
                payload.get("windowTitle"),
            )
            json_output({"ok": True, "result": True})
            return 0
        if command == "window_hold_key":
            window_hold_key(
                str(payload["bundleId"]),
                list(payload.get("keyNames") or []),
                int(payload.get("durationMs") or 0),
                payload.get("windowTitle"),
            )
            json_output({"ok": True, "result": True})
            return 0
        if command == "window_scroll":
            window_scroll(
                str(payload["bundleId"]),
                int(payload["x"]),
                int(payload["y"]),
                int(payload.get("deltaX") or 0),
                int(payload.get("deltaY") or 0),
                payload.get("windowTitle"),
            )
            json_output({"ok": True, "result": True})
            return 0
        if command == "window_drag":
            window_drag(
                str(payload["bundleId"]),
                payload.get("from"),
                payload["to"],
                payload.get("windowTitle"),
            )
            json_output({"ok": True, "result": True})
            return 0
        if command == "window_move":
            window_move(
                str(payload["bundleId"]),
                int(payload["x"]),
                int(payload["y"]),
                payload.get("windowTitle"),
            )
            json_output({"ok": True, "result": True})
            return 0
        if command == "window_mouse_down":
            window_mouse_down(
                str(payload["bundleId"]), payload.get("x"), payload.get("y"), payload.get("windowTitle")
            )
            json_output({"ok": True, "result": True})
            return 0
        if command == "window_mouse_up":
            window_mouse_up(
                str(payload["bundleId"]), payload.get("x"), payload.get("y"), payload.get("windowTitle")
            )
            json_output({"ok": True, "result": True})
            return 0
        if command == "uia_invoke":
            uia_invoke(
                str(payload["bundleId"]),
                int(payload["x"]),
                int(payload["y"]),
                payload.get("windowTitle"),
                str(payload.get("action") or "default"),
            )
            json_output({"ok": True, "result": True})
            return 0
        if command == "uia_set_value":
            uia_set_value(
                str(payload["bundleId"]),
                int(payload["x"]),
                int(payload["y"]),
                str(payload.get("text") or ""),
                payload.get("windowTitle"),
                bool(payload.get("append")),
            )
            json_output({"ok": True, "result": True})
            return 0
        error_output(f"Unknown command: {command}", code="bad_command")
        return 2
    except Exception as exc:
        error_output(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
