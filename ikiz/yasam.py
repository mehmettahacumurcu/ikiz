"""The agent's life in one timestamped log (logs/yasam.log): start, exit, uncaught errors, and what Windows tells it:
going to sleep, waking up, the session ending (shut down / restart / log off).

agent.log has no timestamps (it is the raw stdout/stderr of pythonw), so a vanished agent used to leave no trace.
Windows sends power and session messages only to top-level windows: an invisible one is created for that
(power_watch). A clock-jump check backs it up (a sleeping PC's wall clock jumps ahead).

On waking up the peer watcher is nudged to check the other PCs at once (their addresses may have changed: DHCP).
"""
import atexit
import ctypes
import os
import sys
import threading
import time
import traceback

from .config import LOG_DIR

LOG = LOG_DIR / "yasam.log"
MAX_BYTES = 1024 * 1024
_lock = threading.Lock()
_started = time.time()


def log(msg):
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            if LOG.exists() and LOG.stat().st_size > MAX_BYTES:
                LOG.replace(LOG.with_suffix(".log.1"))
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {msg}\n")
    except OSError:
        pass


def install_hooks():
    """Uncaught errors (main thread and others) and the exit itself go to the log."""
    old = sys.excepthook

    def hook(t, v, tb):
        log("yakalanmayan hata: " + "".join(traceback.format_exception(t, v, tb)).strip())
        old(t, v, tb)

    def thook(args):
        if args.exc_type is SystemExit:
            return
        log(f"yakalanmayan hata ({args.thread.name if args.thread else '?'}): "
            + "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)).strip())

    sys.excepthook = hook
    threading.excepthook = thook
    atexit.register(lambda: log(f"ajan kapandı ({int(time.time() - _started)} sn çalıştı)"))


# ---- Windows power and session messages -------------------------------------------------------------------

WM_QUERYENDSESSION, WM_ENDSESSION, WM_POWERBROADCAST = 0x0011, 0x0016, 0x0218
PBT_APMSUSPEND, PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC = 0x4, 0x7, 0x12
ENDSESSION_CLOSEAPP, ENDSESSION_CRITICAL, ENDSESSION_LOGOFF = 0x1, 0x40000000, 0x80000000
_resumed_at = [0.0]


def _end_reason(lparam):
    lp = lparam & 0xFFFFFFFF
    if lp & ENDSESSION_LOGOFF:
        return "oturum kapatılıyor"
    if lp & ENDSESSION_CLOSEAPP:
        return "Windows uygulamayı kapatıyor (güncelleme/yeniden başlatma)"
    if lp & ENDSESSION_CRITICAL:
        return "Windows zorla kapatıyor"
    return "Windows kapatılıyor ya da yeniden başlatılıyor (hızlı başlatma açıksa kapatma uyku gibi görünür)"


def handle(msg, wparam, lparam, on_resume=None):
    """One Windows message; returns the window procedure's result (None: default handling)."""
    if msg == WM_POWERBROADCAST:
        if wparam == PBT_APMSUSPEND:
            log("bilgisayar uykuya geçiyor")
        elif wparam in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND):
            if time.time() - _resumed_at[0] > 5:  # both resume messages arrive for one wake-up
                _resumed_at[0] = time.time()
                log("bilgisayar uykudan uyandı")
                if on_resume:
                    threading.Thread(target=on_resume, daemon=True, name="resume").start()
        return 1
    if msg == WM_QUERYENDSESSION:
        log("Windows oturumu bitirmek istiyor: " + _end_reason(lparam))
        return 1
    if msg == WM_ENDSESSION:
        if wparam:
            log("Windows oturumu bitiriyor, ajan kapanacak: " + _end_reason(lparam))
        return 0
    return None


def power_watch(on_resume=None):
    """Starts the invisible window that receives power and session messages (Windows only)."""
    if os.name != "nt":
        return None
    t = threading.Thread(target=_window_loop, args=(on_resume,), daemon=True, name="power-watch")
    t.start()
    return t


_hwnd = [None]


def _window_loop(on_resume):
    from ctypes import wintypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.DefWindowProcW.restype = LRESULT
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

    def proc(hwnd, msg, wparam, lparam):
        try:
            r = handle(msg, wparam, lparam, on_resume)
            if r is not None:
                return r
        except Exception as e:  # noqa: BLE001 - a message must never end the window
            log(f"güç iletisi işlenemedi: {e!r}")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    class WNDCLASS(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

    cb = WNDPROC(proc)
    _window_loop.cb = cb  # keep the callback alive
    hinst = kernel32.GetModuleHandleW(None)
    wc = WNDCLASS(lpfnWndProc=cb, hInstance=hinst, lpszClassName=f"ikiz-yasam-{os.getpid()}")
    if not user32.RegisterClassW(ctypes.byref(wc)):
        log("güç izleyici penceresi kaydedilemedi")
        return
    user32.CreateWindowExW.restype = wintypes.HWND
    # a top-level window that is never shown (message-only windows do not get broadcasts)
    hwnd = user32.CreateWindowExW(0, wc.lpszClassName, "ikiz", 0, 0, 0, 0, 0, None, None, hinst, None)
    if not hwnd:
        log("güç izleyici penceresi açılamadı")
        return
    _hwnd[0] = hwnd
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


def clock_watch(on_resume=None, every=5.0, jump=30.0):
    """Backup for power_watch: the wall clock jumps ahead while a PC sleeps (the monotonic clock may not)."""
    def loop():
        last = time.time()
        while True:
            time.sleep(every)
            now = time.time()
            if now - last > every + jump and time.time() - _resumed_at[0] > 60:
                _resumed_at[0] = time.time()
                log(f"saat {int(now - last)} sn ileri atladı: bilgisayar uyumuş olmalı")
                if on_resume:
                    threading.Thread(target=on_resume, daemon=True, name="resume").start()
            last = now
    t = threading.Thread(target=loop, daemon=True, name="clock-watch")
    t.start()
    return t
