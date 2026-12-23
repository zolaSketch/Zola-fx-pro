# executor.py — act on Windows: UI Automation first (exact elements), SendInput pixels as fallback.
"""Coordinate model: actions carry 0..1000 relative coordinates (or element
ids). The executor maps them through the capture region to real screen pixels.

Backends:
- WindowsSendInputExecutor: pure-ctypes SendInput (mouse absolute, unicode
  typing, hotkeys, wheel). No packages needed. Runs on Windows only.
- UIAutomationLayer: uses the optional `uiautomation` package when present to
  snapshot the foreground window's element tree and Invoke elements by id;
  degrades to [] / False when unavailable, and pixels take over.
- RecordingExecutor: logs every action, simulates a cursor — used by tests,
  the benchmark, and `--dry-run` on any OS so behaviour is verifiable without
  touching a real desktop."""
from __future__ import annotations

import subprocess
import sys
import threading
import time
from typing import Protocol

from .actions import Action

MOUSE_SPEED_HINT = "(mouse_speed multiplies travel time between agent moves)"


# ---------------- coordinate mapping ----------------

def map_relative(x: int | None, y: int | None,
                 frame_size: tuple[int, int], screen_size: tuple[int, int],
                 region: tuple[int, int, int, int] | None = None) -> tuple[int, int]:
    """0..1000 model coords -> real screen pixels.

    frame_size: size of the image the model saw. screen_size: full desktop.
    region: (x,y,w,h) of that image on the real screen when cropped."""
    if x is None or y is None:
        raise ValueError("missing coordinates")
    fx = min(max(x, 0), 1000) / 1000.0
    fy = min(max(y, 0), 1000) / 1000.0
    if region:
        rx, ry, rw, rh = region
        return int(rx + fx * rw), int(ry + fy * rh)
    sw, sh = screen_size
    # If the model saw a downscaled full frame, relative mapping is identical.
    return int(fx * sw), int(fy * sh)


class Executor(Protocol):
    name: str

    def execute(self, action: Action, frame_size: tuple[int, int],
                screen_size: tuple[int, int],
                region: tuple[int, int, int, int] | None = None) -> str: ...
    def screen_size(self) -> tuple[int, int]: ...
    def cursor_pos(self) -> tuple[int, int]: ...
    def close(self) -> None: ...


# ---------------- recording / dry-run executor ----------------

class RecordingExecutor:
    name = "recording (dry-run / tests)"

    def __init__(self, screen_wh: tuple[int, int] = (1920, 1080)):
        self._screen = screen_wh
        self._cursor = (0, 0)
        self.log: list[dict] = []
        self.opened_apps: list[str] = []
        self.typed_text: list[str] = []
        self._lock = threading.Lock()

    def screen_size(self):
        return self._screen

    def cursor_pos(self):
        return self._cursor

    def execute(self, action, frame_size, screen_size=None, region=None) -> str:
        screen_size = screen_size or self._screen
        detail = ""
        if action.type in ("click", "double_click", "move", "click_element"):
            if action.element_id and action.x is None:
                detail = f"element {action.element_id}"
            else:
                px, py = map_relative(action.x, action.y, frame_size, screen_size, region)
                self._cursor = (px, py)
                detail = f"pixel ({px},{py})"
        elif action.type == "drag":
            p1 = map_relative(action.x, action.y, frame_size, screen_size, region)
            p2 = map_relative(action.x2, action.y2, frame_size, screen_size, region)
            self._cursor = p2
            detail = f"{p1}->{p2}"
        elif action.type == "scroll":
            px, py = map_relative(action.x, action.y, frame_size, screen_size, region)
            self._cursor = (px, py)
            detail = f"at ({px},{py})"
        elif action.type == "type":
            self.typed_text.append(action.text)
            detail = repr(action.text[:40])
        elif action.type == "open_app":
            self.opened_apps.append(action.text)
            detail = action.text
        elif action.type == "key":
            detail = "+".join(action.keys)
        with self._lock:
            self.log.append({"type": action.type, "detail": detail, "at": time.time()})
        return f"{action.type} {detail}".strip()


# ---------------- UI Automation layer (Windows, optional package) ----------------

class UIAutomationLayer:
    """Element snapshot + invoke via the optional `uiautomation` package.

    Element ids are stable within a snapshot: `win:<hwnd>:<index>` with the
    element's name/type/bounding rect — compact enough to send to the model
    so it clicks by id (exact) instead of guessing pixels."""

    def __init__(self):
        self.available = False
        self._elements: dict[str, dict] = {}
        try:
            import uiautomation  # noqa: F401
            if sys.platform == "win32":
                self.available = True
        except Exception:
            self.available = False

    def snapshot(self, max_elements: int = 60) -> list[dict]:
        if not self.available:
            return []
        try:
            import uiautomation as auto

            root = auto.GetForegroundControl()
            out: list[dict] = []
            self._elements = {}
            if root is None:
                return out

            def walk(ctrl, depth=0):
                if len(out) >= max_elements or depth > 8:
                    return
                try:
                    rect = ctrl.BoundingRectangle
                    name = (ctrl.Name or "").strip()
                    ctype = ctrl.ControlTypeName or ""
                    eid = f"e{len(out)}"
                    el = {"id": eid, "name": name[:60], "type": ctype,
                          "x": int((rect.left + rect.right) / 2),
                          "y": int((rect.top + rect.bottom) / 2),
                          "clickable": bool(getattr(ctrl, "IsInvokePatternAvailable", False)
                                            or ctype in ("Button", "Hyperlink", "MenuItem", "ListItem"))}
                    self._elements[eid] = {"control": ctrl, **el}
                    if name or el["clickable"]:
                        out.append(el)
                except Exception:
                    pass
                try:
                    for child in ctrl.GetChildren():
                        walk(child, depth + 1)
                except Exception:
                    pass

            walk(root)
            return out
        except Exception:
            return []

    def invoke(self, element_id: str) -> bool:
        if not self.available:
            return False
        el = self._elements.get(element_id)
        if not el:
            return False
        ctrl = el["control"]
        try:
            ctrl.Click(simulateMove=False)
            return True
        except Exception:
            try:
                ctrl.GetInvokePattern().Invoke()
                return True
            except Exception:
                return False

    def set_text(self, element_id: str, text: str) -> bool:
        if not self.available:
            return False
        el = self._elements.get(element_id)
        if not el:
            return False
        try:
            el["control"].GetValuePattern().SetValue(text)
            return True
        except Exception:
            return False


# ---------------- Windows SendInput executor (pure ctypes) ----------------

_VK = {
    "enter": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "cmd": 0x5B,
    "a": 0x41, "b": 0x42, "c": 0x43, "d": 0x44, "e": 0x45, "f": 0x46, "g": 0x47, "h": 0x48,
    "i": 0x49, "j": 0x4A, "k": 0x4B, "l": 0x4C, "m": 0x4D, "n": 0x4E, "o": 0x4F, "p": 0x50,
    "q": 0x51, "r": 0x52, "s": 0x53, "t": 0x54, "u": 0x55, "v": 0x56, "w": 0x57, "x": 0x58,
    "y": 0x59, "z": 0x5A,
    "0": 0x30, "1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34, "5": 0x35, "6": 0x36,
    "7": 0x37, "8": 0x38, "9": 0x39,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75, "f7": 0x76,
    "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}


class WindowsSendInputExecutor:
    """Real mouse/keyboard on Windows via SendInput. Falls back to UIA first
    for element clicks when the optional uiautomation package is present."""

    name = "windows-sendinput"

    def __init__(self, mouse_speed: float = 1.0, uia: UIAutomationLayer | None = None):
        if sys.platform != "win32":
            raise RuntimeError("WindowsSendInputExecutor is Windows-only")
        import ctypes

        self._ct = ctypes
        self._u = ctypes.windll.user32
        self._u.SetProcessDPIAware()
        self.mouse_speed = max(mouse_speed, 0.1)
        self.uia = uia or UIAutomationLayer()
        self._last_agent_pos: tuple[int, int] | None = None

    # ctypes structures for SendInput (x64 layout)
    def _structures(self):
        ct = self._ct

        class MOUSEINPUT(ct.Structure):
            _fields_ = [("dx", ct.c_long), ("dy", ct.c_long),
                        ("mouseData", ct.c_ulong), ("dwFlags", ct.c_ulong),
                        ("time", ct.c_ulong), ("dwExtraInfo", ct.POINTER(ct.c_ulong))]

        class KEYBDINPUT(ct.Structure):
            _fields_ = [("wVk", ct.c_ushort), ("wScan", ct.c_ushort),
                        ("dwFlags", ct.c_ulong), ("time", ct.c_ulong),
                        ("dwExtraInfo", ct.POINTER(ct.c_ulong))]

        class HARDWAREINPUT(ct.Structure):
            _fields_ = [("uMsg", ct.c_ulong), ("wParamL", ct.c_ushort),
                        ("wParamH", ct.c_ushort)]

        class INPUT(ct.Structure):
            class _I(ct.Union):
                _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]
            _fields_ = [("type", ct.c_ulong), ("u", _I)]

        return INPUT, MOUSEINPUT, KEYBDINPUT

    def _send(self, inputs) -> None:
        INPUT, _, _ = self._structures()
        arr = (INPUT * len(inputs))(*inputs)
        sent = self._u.SendInput(len(inputs), arr, ct_sizeof(INPUT))
        if sent != len(inputs):
            raise OSError(f"SendInput sent {sent}/{len(inputs)}")

    # -- primitives --
    def _move_abs(self, px: int, py: int) -> None:
        sw, sh = self.screen_size()
        nx = int(px * 65535 / max(1, sw - 1))
        ny = int(py * 65535 / max(1, sh - 1))
        INPUT, MOUSEINPUT, _ = self._structures()
        inp = INPUT()
        inp.type = 0
        inp.u.mi.dx, inp.u.mi.dy = nx, ny
        inp.u.mi.dwFlags = 0x8001  # MOVE | ABSOLUTE
        self._send([inp])
        self._last_agent_pos = (px, py)

    def _travel(self, px: int, py: int) -> None:
        if self._last_agent_pos and self.mouse_speed >= 1.0:
            self._move_abs(px, py)
            return
        self._move_abs(px, py)

    def _click(self, down: bool, double: bool = False, button: str = "left") -> None:
        flags = {("left", True): 0x0002, ("left", False): 0x0004,
                 ("right", True): 0x0008, ("right", False): 0x0010,
                 ("middle", True): 0x0020, ("middle", False): 0x0040}
        INPUT, MOUSEINPUT, _ = self._structures()
        seq = []
        for _ in range(2 if double else 1):
            for is_down in (True, False):
                inp = INPUT(); inp.type = 0
                inp.u.mi.dwFlags = flags[(button, is_down)]
                seq.append(inp)
        self._send(seq)

    def _type_unicode(self, text: str) -> None:
        INPUT, _, KEYBDINPUT = self._structures()
        seq = []
        for ch in text:
            for flags in (0x0004, 0x0006):  # KEYEVENTF_UNICODE down/up
                inp = INPUT(); inp.type = 1
                inp.u.ki.wVk = 0
                inp.u.ki.wScan = ord(ch)
                inp.u.ki.dwFlags = flags
                seq.append(inp)
        if seq:
            self._send(seq)

    def _key_down_up(self, vk: int, down: bool) -> None:
        INPUT, _, _ = self._structures()
        inp = INPUT(); inp.type = 1
        inp.u.ki.wVk = vk
        inp.u.ki.dwFlags = 0 if down else 0x0002
        self._send([inp])

    def _hotkey(self, keys: list[str]) -> None:
        vks = []
        for k in keys:
            vk = _VK.get(k.lower())
            if vk is None:
                raise ValueError(f"unknown key {k!r}; supported: {sorted(_VK)[:20]}…")
            vks.append(vk)
        for vk in vks:
            self._key_down_up(vk, True)
        time.sleep(0.02)
        for vk in reversed(vks):
            self._key_down_up(vk, False)

    def _wheel(self, clicks: int) -> None:
        INPUT, MOUSEINPUT, _ = self._structures()
        inp = INPUT(); inp.type = 0
        inp.u.mi.mouseData = (clicks * 120) & 0xFFFFFFFF
        inp.u.mi.dwFlags = 0x0800  # WHEEL
        self._send([inp])

    def _open_app(self, name: str) -> None:
        # Launch via the shell (works for notepad, calc, explorer paths, etc.)
        subprocess.Popen(f'explorer.exe "{name}"', shell=True)

    # -- Executor API --
    def screen_size(self) -> tuple[int, int]:
        return self._u.GetSystemMetrics(0), self._u.GetSystemMetrics(1)

    def cursor_pos(self) -> tuple[int, int]:
        class POINT(self._ct.Structure):
            _fields_ = [("x", self._ct.c_long), ("y", self._ct.c_long)]
        p = POINT()
        self._u.GetCursorPos(self._ct.byref(p))
        return p.x, p.y

    def human_moved_mouse(self, threshold_px: int = 8) -> bool:
        """True if the human moved the mouse since the agent's last move."""
        if self._last_agent_pos is None:
            return False
        cx, cy = self.cursor_pos()
        lx, ly = self._last_agent_pos
        return abs(cx - lx) > threshold_px or abs(cy - ly) > threshold_px

    def execute(self, action, frame_size, screen_size=None, region=None) -> str:
        screen_size = screen_size or self.screen_size()
        t = action.type
        if t == "click_element":
            if self.uia.invoke(action.element_id):
                return f"click_element {action.element_id} (UIA)"
            raise RuntimeError(f"UIA element {action.element_id} not found/invokable; "
                               "model should re-target with pixels")
        if t in ("click", "double_click"):
            if action.element_id and self.uia.invoke(action.element_id):
                return f"{t} element {action.element_id} (UIA)"
            px, py = map_relative(action.x, action.y, frame_size, screen_size, region)
            self._travel(px, py)
            self._click(True, double=(t == "double_click"), button=action.button)
            return f"{t} ({px},{py})"
        if t == "move":
            px, py = map_relative(action.x, action.y, frame_size, screen_size, region)
            self._travel(px, py)
            return f"move ({px},{py})"
        if t == "drag":
            p1 = map_relative(action.x, action.y, frame_size, screen_size, region)
            p2 = map_relative(action.x2, action.y2, frame_size, screen_size, region)
            self._move_abs(*p1)
            self._click(True)
            time.sleep(0.05)
            self._move_abs(*p2)
            self._click(False)
            return f"drag {p1}->{p2}"
        if t == "scroll":
            px, py = map_relative(action.x, action.y, frame_size, screen_size, region)
            self._move_abs(px, py)
            clicks = int(action.ms) if action.ms else -3
            if action.text:
                try:
                    clicks = int(float(action.text))
                except ValueError:
                    clicks = -3
            self._wheel(clicks)
            return f"scroll {clicks} at ({px},{py})"
        if t == "type":
            self._type_unicode(action.text)
            return f"typed {len(action.text)} chars"
        if t == "set_text":
            if action.element_id and self.uia.set_text(action.element_id, action.text):
                return f"set_text element {action.element_id} (UIA)"
            self._type_unicode(action.text)
            return "typed into focused field (UIA unavailable)"
        if t == "key":
            self._hotkey(action.keys)
            return f"key {'+'.join(action.keys)}"
        if t == "open_app":
            if action.element_id and self.uia.invoke(action.element_id):
                return f"open_app element {action.element_id}"
            self._open_app(action.text)
            return f"opened {action.text}"
        if t == "wait":
            time.sleep(min(action.ms, 10000) / 1000.0)
            return f"waited {action.ms}ms"
        if t in ("done", "ask_user", "note"):
            return action.text or t
        raise ValueError(f"unknown action type {t!r}")


def ct_sizeof(x):
    import ctypes
    return ctypes.sizeof(x)


def default_executor(dry_run: bool = False, screen_wh=(1920, 1080),
                     mouse_speed: float = 1.0) -> Executor:
    if dry_run or sys.platform != "win32":
        return RecordingExecutor(screen_wh)
    return WindowsSendInputExecutor(mouse_speed=mouse_speed)
