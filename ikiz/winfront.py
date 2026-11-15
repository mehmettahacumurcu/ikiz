"""Bring a window this agent just opened to the front (Windows).

The agent runs in the background (pythonw / a job), and Windows' focus-stealing protection does not let a background
process put a new window in front: a console opened with CREATE_NEW_CONSOLE stays behind the browser, only as a
taskbar button. When Windows Terminal is the default terminal the window does not even belong to our child process
(conhost hands it to WindowsTerminal.exe), so the new window is found by comparing the top-level windows before and
after the launch.

Then, in order: SetForegroundWindow; the same with our thread attached to the foreground thread's input
(AttachThreadInput); the same while a synthetic ALT key is held (Windows lifts the foreground lock while ALT is
down). If none of them works the window flashes on the taskbar (FlashWindowEx) and the caller tells the user where
to look.
"""
import ctypes
import sys
import time

if sys.platform == "win32":
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [_EnumProc, wintypes.LPARAM]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]

    class _FLASHWINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                    ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]

    user32.FlashWindowEx.argtypes = [ctypes.POINTER(_FLASHWINFO)]

GW_OWNER = 4
SW_RESTORE = 9
SW_SHOW = 5
VK_MENU = 0x12
KEYEVENTF_KEYUP = 0x2
FLASHW_ALL = 3
FLASHW_TIMERNOFG = 12
# a terminal window: classic console, Windows Terminal, and the hidden pseudo-console window WT leaves behind
TERMINAL_CLASSES = {"ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"}


def _text(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _class(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _pid(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def top_windows():
    """{hwnd: (class, title)} of the visible, unowned top-level windows (what has a taskbar button)."""
    out = {}
    if sys.platform != "win32":
        return out

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and not user32.GetWindow(hwnd, GW_OWNER):
            out[hwnd] = (_class(hwnd), _text(hwnd))
        return True

    user32.EnumWindows(_EnumProc(cb), 0)
    return out


def find_new(before, timeout=8.0, settle=0.6):
    """The terminal window that appeared since `before` (a top_windows() snapshot), waiting up to `timeout`.
    A WT window that only gained a tab (WT set to reuse windows) is found by its changed title. None if nothing."""
    end = time.time() + timeout
    found, at = None, 0.0
    while time.time() < end:
        now = top_windows()
        new = [h for h, (cls, title) in now.items() if h not in before and cls in TERMINAL_CLASSES]
        if not new:
            new = [h for h, (cls, title) in now.items()
                   if h in before and cls == "CASCADIA_HOSTING_WINDOW_CLASS" and title != before[h][1]]
        if new:
            cur = (new[-1], now[new[-1]][1])
            if found != cur:
                found, at = cur, time.time()
            elif time.time() - at >= settle:  # same window and title for a moment: the harness has set its title
                return found[0]
        time.sleep(0.15)
    return found[0] if found else None


def _is_front(hwnd):
    return user32.GetForegroundWindow() == hwnd


def _try_plain(hwnd):
    user32.SetForegroundWindow(hwnd)
    return _is_front(hwnd)


def _try_attach(hwnd):
    fg = user32.GetForegroundWindow()
    fg_thread = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    me = kernel32.GetCurrentThreadId()
    attached = bool(fg_thread and fg_thread != me and user32.AttachThreadInput(me, fg_thread, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(me, fg_thread, False)
    return _is_front(hwnd)


def _try_alt(hwnd):
    # while ALT is down Windows allows SetForegroundWindow; the key-up then goes to the terminal, which has no menu
    user32.keybd_event(VK_MENU, 0, 0, 0)
    try:
        user32.SetForegroundWindow(hwnd)
    finally:
        user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.05)
    return _is_front(hwnd)


def flash(hwnd):
    info = _FLASHWINFO(ctypes.sizeof(_FLASHWINFO), hwnd, FLASHW_ALL | FLASHW_TIMERNOFG, 0, 0)
    user32.FlashWindowEx(ctypes.byref(info))


def bring_to_front(hwnd):
    """Tries to make hwnd the foreground window. Returns how ("plain"/"attach"/"alt"), or None after flashing it."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    for name, fn in (("plain", _try_plain), ("attach", _try_attach), ("alt", _try_alt)):
        try:
            if fn(hwnd):
                return name
        except OSError:
            pass
        time.sleep(0.1)
    flash(hwnd)
    return None


def front_after_launch(before, timeout=8.0):
    """After starting a console program: find its window and bring it forward.
    {"found", "front", "how", "title"}; how is "self" when the window came forward on its own. Never raises (a window
    that stays behind is not an error)."""
    if sys.platform != "win32":
        return {"found": False, "front": False, "how": None, "title": ""}
    try:
        hwnd = find_new(before, timeout)
        if not hwnd:
            return {"found": False, "front": False, "how": None, "title": ""}
        how = "self" if _is_front(hwnd) else bring_to_front(hwnd)
        return {"found": True, "front": bool(how), "how": how, "title": _text(hwnd)}
    except Exception as e:  # noqa: BLE001 - only a convenience
        return {"found": False, "front": False, "how": None, "title": "", "error": str(e)}
