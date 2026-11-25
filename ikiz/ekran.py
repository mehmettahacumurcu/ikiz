"""Computer use on this PC for models: screenshots, mouse and keyboard (the ekran_* tools, see tools.LOCAL).

The model works in a loop: ekran_goruntu (a PNG of the primary screen, scaled down) -> think -> ekran_tikla /
ekran_yaz / ekran_tus / ekran_kaydir in the screenshot's coordinates -> a new screenshot to check the result.

Guards (all here, on the PC whose screen is used, so they hold for every client: Goose Desktop, Claude, ...):
  - the PC's switch (config ekran.acik) and the emergency stop: Ctrl+Alt+End on this PC or the panel's button stops
    every action until the user resumes it in the panel; typing stops in the middle of a text
  - a running program from config ekran.engelli (default deadlock.exe: the user plays there) turns screen control off,
    screenshots included
  - a client acts only inside the apps it was allowed for its session (`oturum`): ekran_uygulama_izni /
    ekran_uygulama_ac, which the client's own approval step shows to the user. Some apps are never allowed: the
    agent apps' own approval windows (Goose, Claude), shells and terminals, Explorer (its address bar and Win+R run
    commands), Task Manager, the registry editor, password managers. Win-key shortcuts are refused.
  - no typing into password, card, CVV, PIN or one-time-code fields (UI Automation's IsPassword and the field's
    name), no card numbers (Luhn) and no bare 4-8 digit codes outside a document
  - a click on a button that looks irreversible (send, buy, pay, delete, publish, confirm... or "Yes/OK" in a window
    about one of those) is refused by ekran_tikla: ekran_kritik_tikla does it, and that tool always asks the user.
    When UI Automation cannot tell what is under the pointer, ekran_tikla refuses too (fail closed).
UI Automation runs in a hidden PowerShell helper (System.Windows.Automation), started on first use.
"""
import base64
import collections
import ctypes
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import zlib

import numpy as np
import psutil

from .config import CFG, save
from .events import bus
from .system import NO_WINDOW

STOP_KEY = "Ctrl+Alt+End"
DEFAULT_BLOCKERS = ["deadlock.exe"]
# never controlled, whatever the session allows: approval windows of agent apps (the model must not approve its own
# requests), shells and terminals (typing there runs commands without the run_command approval), Explorer and the
# Start menu (address bar, Win+R), system tools, password managers
FORBIDDEN = {
    "goose.exe", "claude.exe", "cmd.exe", "powershell.exe", "pwsh.exe", "powershell_ise.exe", "windowsterminal.exe",
    "wt.exe", "conhost.exe", "openconsole.exe", "bash.exe", "wsl.exe", "mintty.exe", "explorer.exe",
    "searchhost.exe", "searchapp.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe", "taskmgr.exe",
    "regedit.exe", "mmc.exe", "control.exe", "systemsettings.exe", "consent.exe", "credentialuibroker.exe",
    "lockapp.exe", "keepass.exe", "keepassxc.exe", "1password.exe", "bitwarden.exe", "dashlane.exe", "lastpass.exe",
    "nordpass.exe", "proton pass.exe", "msiexec.exe", "regsvr32.exe", "rundll32.exe", "mshta.exe", "wscript.exe",
    "cscript.exe", "python.exe", "pythonw.exe", "node.exe",
    "applicationframehost.exe",  # a store app's frame whose own process could not be found (suspended app)
}
BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "arc.exe"}
FRAME_HOST = "applicationframehost.exe"
# a launcher whose window belongs to another process (store apps): both names are allowed together
SAME_APP = {"calc.exe": "calculatorapp.exe", "calculatorapp.exe": "calc.exe"}
# friendly names for ekran_uygulama_ac
APP_ALIASES = {"not defteri": "notepad.exe", "notepad": "notepad.exe", "hesap makinesi": "calc.exe",
               "calc": "calc.exe", "calculator": "calc.exe", "paint": "mspaint.exe", "wordpad": "write.exe"}

IRREVERSIBLE = re.compile(
    r"\b(gönder|gonder|yolla|send|submit|satın al|satin al|buy|purchase|sipariş|siparis|place order|checkout|"
    r"öde|ode|ödeme|odeme|pay|sil|silin|delete|remove|kaldır|kaldir|uninstall|yayınla|yayinla|publish|post|"
    r"paylaş|paylas|share|onayla|confirm|transfer|havale|eft|imzala|sıfırla|sifirla|reset|biçimlendir|"
    r"bicimlendir|abone ol|subscribe|bağış|bagis|donate|kalıcı|kalici|permanently|boşalt|bosalt|empty)\b")
CONFIRMING = re.compile(r"\b(evet|yes|tamam|ok|devam|continue|onay|kabul|accept|apply|uygula)\b")
SENSITIVE_FIELD = re.compile(
    r"(password|passwort|parola|şifre|sifre|passcode|\bpin\b|cvv|cvc|güvenlik kodu|guvenlik kodu|security code|"
    r"kart numara|card number|kredi kart|credit card|iban|\botp\b|tek kullanımlık|tek kullanimlik|one-time|"
    r"doğrulama kodu|dogrulama kodu|verification code|\b2fa\b|iki adımlı|iki adimli|two-factor|authenticator|totp)")
ACTION_KINDS = ("tikla", "kritik_tikla", "yaz", "tus", "kaydir", "pencere_sec", "uygulama_ac")
GRANT_HOURS = 8
TYPE_DELAY = 0.02  # seconds between typed characters

_lock = threading.Lock()
_stop = threading.Event()
_state = {"neden": "", "kisayol": "başlatılmadı", "zaman": 0.0}
_sessions = {}  # oturum -> {"apps": set(exe names), "t": last use, "olcek": (scale, W, H) of its last screenshot}
_log = collections.deque(maxlen=60)


def _cfg():
    c = CFG.setdefault("ekran", {})
    c.setdefault("acik", True)
    c.setdefault("engelli", list(DEFAULT_BLOCKERS))
    return c


def _norm(s):
    """Casefolded text for word checks (Turkish dotted capital I first: 'SİL' -> 'sil')."""
    return str(s or "").replace("İ", "i").lower()


def _exe_name(name):
    n = os.path.basename(str(name or "").strip().strip('"')).lower()
    if n and not n.endswith(".exe"):
        n += ".exe"
    return n


# ---- Win32 -------------------------------------------------------------------------------------------------------

if sys.platform == "win32":
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    _EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [_EnumProc, wintypes.LPARAM]
    user32.EnumChildWindows.argtypes = [wintypes.HWND, _EnumProc, wintypes.LPARAM]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HDC,
                             ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                ctypes.POINTER(BITMAPINFOHEADER), wintypes.UINT]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF = {"sol": (0x2, 0x4), "sag": (0x8, 0x10), "orta": (0x20, 0x40)}
MOUSEEVENTF_WHEEL = 0x800
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
DPI_PER_MONITOR_V2 = -4
GA_ROOT = 2
SRCCOPY, CAPTUREBLT = 0x00CC0020, 0x40000000
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x1, 0x2, 0x4000
VK_END, WM_HOTKEY = 0x23, 0x0312

VK = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "enter": 0x0D, "return": 0x0D,
      "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D,
      "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25,
      "right": 0x27, "space": 0x20, "bosluk": 0x20, "capslock": 0x14, "printscreen": 0x2C, "apps": 0x5D,
      **{f"f{i}": 0x6F + i for i in range(1, 13)}}
EXTENDED = {0x2E, 0x2D, 0x24, 0x23, 0x21, 0x22, 0x26, 0x28, 0x25, 0x27, 0x5B, 0x5D}
MODIFIERS = {0x11, 0x12, 0x10, 0x5B}


class _Dpi:
    """Physical pixels for this thread's Win32 calls (screen size, capture, cursor) on scaled displays."""

    def __enter__(self):
        self.old = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(DPI_PER_MONITOR_V2))
        return self

    def __exit__(self, *a):
        if self.old:
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(self.old))


def _screen_size():
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def _win_text(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _win_pid(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _proc_name(pid):
    try:
        return psutil.Process(pid).name().lower()
    except (psutil.Error, ValueError):
        return ""


def _real_pid(hwnd):
    """The process behind a window. Store apps (Calculator, Settings...) draw inside a frame window that belongs to
    ApplicationFrameHost.exe: their own process owns a child window. Without this, allowing one store app would allow
    them all (Settings included)."""
    pid = _win_pid(hwnd)
    if _proc_name(pid) != FRAME_HOST:
        return pid
    found = []

    def cb(child, _):
        cpid = _win_pid(child)
        if cpid != pid:
            found.append(cpid)
            return False
        return True

    user32.EnumChildWindows(hwnd, _EnumProc(cb), 0)
    return found[0] if found else pid


def _window(hwnd):
    if not hwnd:
        return {"hwnd": 0, "baslik": "", "uygulama": "", "pid": 0}
    pid = _real_pid(hwnd)
    return {"hwnd": int(hwnd), "baslik": _win_text(hwnd), "uygulama": _proc_name(pid), "pid": pid}


def _foreground():
    return _window(user32.GetForegroundWindow())


def _window_at(x, y):
    hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    return _window(user32.GetAncestor(hwnd, GA_ROOT) if hwnd else None)


def _send(inputs):
    arr = (INPUT * len(inputs))(*inputs)
    n = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if n != len(inputs):
        raise RuntimeError("Windows girdiyi kabul etmedi (hedef pencere yönetici olarak çalışıyor olabilir ya da "
                           "ekran kilitli)")


def _mouse(flags, data=0):
    i = INPUT(type=INPUT_MOUSE)
    i.u.mi = MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
    return i


def _key(vk=0, up=False, scan=0, unicode=False):
    i = INPUT(type=INPUT_KEYBOARD)
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_UNICODE if unicode else 0)
    if vk in EXTENDED:
        flags |= KEYEVENTF_EXTENDEDKEY
    i.u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


# ---- screenshot --------------------------------------------------------------------------------------------------

def _capture():
    """The primary screen as an HxWx3 RGB array (physical pixels)."""
    with _Dpi():
        w, h = _screen_size()
        hdc = user32.GetDC(None)
        mdc = gdi32.CreateCompatibleDC(hdc)
        bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
        old = gdi32.SelectObject(mdc, bmp)
        try:
            if not gdi32.BitBlt(mdc, 0, 0, w, h, hdc, 0, 0, SRCCOPY | CAPTUREBLT):
                raise RuntimeError("ekran görüntüsü alınamadı (ekran kilitli ya da oturum kapalı olabilir)")
            bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
            buf = np.empty((h, w, 4), np.uint8)
            if not gdi32.GetDIBits(mdc, bmp, 0, h, buf.ctypes.data, ctypes.byref(bmi), 0):
                raise RuntimeError("ekran görüntüsü okunamadı")
        finally:
            gdi32.SelectObject(mdc, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mdc)
            user32.ReleaseDC(None, hdc)
    return buf[:, :, 2::-1]  # BGRA -> RGB


def _shrink(img, out_w):
    """Box-filter downscale to out_w wide (keeps text readable better than dropping pixels)."""
    h, w, _ = img.shape
    if out_w >= w:
        return img
    out_h = max(1, round(h * out_w / w))
    f = img.astype(np.uint32)
    xs = (np.arange(out_w) * w // out_w)
    f = np.add.reduceat(f, xs, axis=1) / np.diff(np.append(xs, w))[None, :, None]
    ys = (np.arange(out_h) * h // out_h)
    f = np.add.reduceat(f, ys, axis=0) / np.diff(np.append(ys, h))[:, None, None]
    return np.clip(f + 0.5, 0, 255).astype(np.uint8)


def _png(rgb):
    """A minimal PNG encoder (truecolor, Sub filter on every row)."""
    h, w, _ = rgb.shape
    flt = np.empty_like(rgb)
    flt[:, 0] = rgb[:, 0]
    flt[:, 1:] = (rgb[:, 1:].astype(np.int16) - rgb[:, :-1]).astype(np.uint8)
    raw = np.concatenate([np.ones((h, 1), np.uint8), flt.reshape(h, w * 3)], axis=1).tobytes()

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


# ---- UI Automation helper (PowerShell, hidden) -------------------------------------------------------------------

_UIA_PS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type -Namespace IkizEkran -Name Dpi -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr v);'
[void][IkizEkran.Dpi]::SetProcessDpiAwarenessContext([IntPtr](-4))
[Console]::OutputEncoding = [Text.Encoding]::UTF8
[Console]::InputEncoding = [Text.Encoding]::UTF8
$AE = [System.Windows.Automation.AutomationElement]
$W = [System.Windows.Automation.TreeWalker]::ControlViewWalker
function Info($e) {
  $c = $e.Current
  $lab = ''
  try { if ($c.LabeledBy) { $lab = $c.LabeledBy.Current.Name } } catch {}
  return @{ ad = [string]$c.Name; tur = [string]$c.ControlType.ProgrammaticName; sifre = [bool]$c.IsPassword;
            pid = [int]$c.ProcessId; sinif = [string]$c.ClassName; aid = [string]$c.AutomationId;
            yardim = [string]$c.HelpText; etiket = [string]$lab }
}
[Console]::Out.WriteLine('{"hazir":true}')
[Console]::Out.Flush()
while (($line = [Console]::In.ReadLine()) -ne $null) {
  try {
    $q = $line | ConvertFrom-Json
    if ($q.op -eq 'nokta') {
      $pt = New-Object System.Windows.Point([double]$q.x, [double]$q.y)
      $e = $AE::FromPoint($pt)
      # WinUI pop-ups (Windows 11 Notepad's menus...) answer FromPoint with their host pane: take the smallest
      # descendant under the point (the menu item itself)
      if ($e -and $e.Current.ControlType -eq [System.Windows.Automation.ControlType]::Pane -and
          ($e.Current.Name -eq '' -or $e.Current.Name -match 'Popup|Host|Island')) {
        $best = $null; $area = [double]::MaxValue
        $all = $e.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
        $n = 0
        foreach ($c in $all) {
          if ($n++ -gt 3000) { break }
          $r = $c.Current.BoundingRectangle
          if (-not $r.IsEmpty -and $r.Contains($pt) -and $r.Width * $r.Height -gt 0 -and $r.Width * $r.Height -lt $area) {
            $best = $c; $area = $r.Width * $r.Height
          }
        }
        if ($best) { $e = $best }
      }
    }
    else { $e = $AE::FocusedElement }
    if ($q.op -eq 'metin') {
      $t = $null
      try { $t = $e.GetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern).DocumentRange.GetText(20000) } catch {}
      if ($t -eq $null) { try { $t = $e.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value } catch {} }
      [Console]::Out.WriteLine((@{ metin = $t } | ConvertTo-Json -Compress))
      [Console]::Out.Flush()
      continue
    }
    if (-not $e) { $r = @{ yok = $true } } else {
      $r = Info $e
      $ust = @(); $top = ''
      $p = $e; $root = $AE::RootElement
      for ($i = 0; $i -lt 40; $i++) {
        $n = $W.GetParent($p)
        if (-not $n -or $n -eq $root -or [System.Windows.Automation.Automation]::Compare($n, $root)) { break }
        if ($i -lt 3) { $ust += ,@{ ad = [string]$n.Current.Name; tur = [string]$n.Current.ControlType.ProgrammaticName } }
        $p = $n
      }
      $r.ust = $ust
      $r.pencere = [string]$p.Current.Name
    }
    [Console]::Out.WriteLine(($r | ConvertTo-Json -Compress -Depth 5))
  } catch {
    [Console]::Out.WriteLine((@{ hata = $_.Exception.Message } | ConvertTo-Json -Compress))
  }
  [Console]::Out.Flush()
}
"""


class _Uia:
    def __init__(self):
        self.proc, self.q, self.lock, self.error = None, None, threading.Lock(), ""

    def _start(self):
        ps = shutil.which("powershell.exe") or "powershell.exe"
        enc = base64.b64encode(_UIA_PS.encode("utf-16-le")).decode()
        self.proc = subprocess.Popen([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                      "-EncodedCommand", enc], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        self.q = queue.Queue()
        out, q = self.proc.stdout, self.q

        def pump():
            for raw in out:
                q.put(raw.decode("utf-8-sig", "replace").strip())
            q.put(None)

        threading.Thread(target=pump, daemon=True).start()
        first = self.q.get(timeout=20)
        if not first or "hazir" not in first:
            raise RuntimeError("UI Automation yardımcısı açılmadı")

    def ask(self, query, timeout=6.0):
        """The helper's answer (dict), or None when it is not available (the caller fails closed)."""
        with self.lock:
            try:
                if not self.proc or self.proc.poll() is not None:
                    self._start()
                self.proc.stdin.write((json.dumps(query) + "\n").encode("utf-8"))
                self.proc.stdin.flush()
                line = self.q.get(timeout=timeout)
                if line is None:
                    raise RuntimeError("UI Automation yardımcısı kapandı")
                self.error = ""
                return json.loads(line)
            except Exception as e:  # noqa: BLE001 - reported in the status; actions then refuse
                self.error = str(e) or e.__class__.__name__
                self.stop()
                return None

    def stop(self):
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass


_uia = _Uia()


# ---- checks ------------------------------------------------------------------------------------------------------

def _luhn(digits):
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def card_number_in(text):
    for m in re.finditer(r"(?:\d[ -]?){12,18}\d", text or ""):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return True
    return False


def irreversible_word(info):
    """The word that makes a click target look irreversible, or None. info: the UIA answer for the point."""
    if not info:
        return None
    names = [info.get("ad", "")] + [u.get("ad", "") for u in (info.get("ust") or [])[:2]]
    for n in names:
        m = IRREVERSIBLE.search(_norm(n))
        if m:
            return m.group(1)
    # "Yes" / "OK" in a window that is about deleting, sending, paying...
    if any(CONFIRMING.search(_norm(n)) for n in names[:2]):
        m = IRREVERSIBLE.search(_norm(info.get("pencere", "")))
        if m:
            return f"{m.group(1)} (onay penceresi)"
    return None


def sensitive_field(info):
    """Why typing into the focused field is refused (password, card, code...), or None."""
    if not info:
        return "odaktaki alan okunamadı (UI Automation çalışmıyor)"
    if info.get("sifre"):
        return "parola alanı"
    text = _norm(" ".join(str(info.get(k) or "") for k in ("ad", "etiket", "aid", "yardim")))
    m = SENSITIVE_FIELD.search(text)
    if m:
        return f"hassas alan ({m.group(1)})"
    return None


def risky_text(text, info):
    if card_number_in(text):
        return "kart numarasına benzeyen metin"
    if re.fullmatch(r"\s*\d{4,8}\s*", text or "") and "Document" not in str((info or {}).get("tur", "")):
        return "tek kullanımlık koda benzeyen 4-8 haneli sayı"
    return None


def blockers_running():
    want = {_exe_name(n) for n in _cfg().get("engelli") or []}
    if not want:
        return []
    found = set()
    for p in psutil.process_iter(["name"]):
        n = (p.info.get("name") or "").lower()
        if n in want:
            found.add(n)
    return sorted(found)


def _check_on():
    c = _cfg()
    if not c.get("acik", True):
        raise PermissionError(f"{CFG['name']} PC'sinde ekran kontrolü kapalı (panel → LLM → Goose Desktop → Ekran "
                              "kontrolü)")
    games = blockers_running()
    if games:
        raise PermissionError(f"{CFG['name']} PC'sinde {', '.join(games)} açık: kullanıcı orada oyun oynuyor, ekran "
                              "kontrolü kapalı")


def _check_act():
    _check_on()
    if _stop.is_set():
        raise PermissionError(f"Ekran kontrolü acil durdurmayla kapatıldı ({_state['neden']}); kullanıcı panelden "
                              "'Devam' diyene kadar tıklama ve yazma yapılamaz")


def _session(oturum):
    key = str(oturum or "mcp")[:64]
    now = time.time()
    with _lock:
        for k in [k for k, s in _sessions.items() if now - s["t"] > GRANT_HOURS * 3600]:
            _sessions.pop(k, None)
        s = _sessions.setdefault(key, {"apps": set(), "t": now, "olcek": None})
        s["t"] = now
    return key, s


def _allowed(s, win, verb):
    app = win.get("uygulama") or ""
    if not app:
        raise PermissionError(f"{verb}: hedef pencere bulunamadı (ekran kilitli olabilir)")
    if app in FORBIDDEN:
        raise PermissionError(f"{verb}: {app} ekran kontrolüne kapalı (ajan uygulamalarının onay pencereleri, "
                              "kabuklar, Gezgin, sistem araçları ve parola yöneticileri hiçbir zaman kontrol edilmez)")
    if app in BROWSERS and re.search(r"(^|\W)ikiz(\W|$)", _norm(win.get("baslik"))):
        raise PermissionError(f"{verb}: ikiz paneli açık olan tarayıcı sekmesi kontrol edilmez")
    if app not in s["apps"]:
        raise PermissionError(f"{verb}: bu oturumun {app} için izni yok. Önce ekran_uygulama_izni(\"{app}\") ile "
                              "kullanıcıdan izin iste (ya da ekran_uygulama_ac ile aç)")
    return app


def _to_screen(s, x, y):
    if not s.get("olcek"):
        raise PermissionError("Önce ekran_goruntu çağır: koordinatlar son ekran görüntüsüne göre verilir")
    scale, w, h = s["olcek"]
    sx, sy = round(float(x) / scale), round(float(y) / scale)
    if not (0 <= sx < w and 0 <= sy < h):
        raise ValueError(f"({x}, {y}) ekran görüntüsünün dışında")
    return sx, sy


def _record(oturum, islem, app, ozet=""):
    _log.append({"t": time.time(), "oturum": oturum, "islem": islem, "uygulama": app, "ozet": ozet[:200]})


# ---- emergency stop ----------------------------------------------------------------------------------------------

def stop(neden="panel"):
    _stop.set()
    _state.update(neden=neden, zaman=time.time())
    _record("-", "durdur", "", neden)
    bus.emit("ekran", f"{CFG['name']}: ekran kontrolü durduruldu", f"{neden}. Panelden 'Devam' diyene kadar tıklama ve "
             "yazma yapılmaz.", "warn")
    return status()


def resume():
    _stop.clear()
    _state.update(neden="", zaman=time.time())
    _record("-", "devam", "", "")
    bus.emit("ekran", f"{CFG['name']}: ekran kontrolü yeniden açık", "", "info")
    return status()


def _hotkey_loop():
    if not user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_END):
        _state["kisayol"] = f"{STOP_KEY} alınamadı (başka bir program kullanıyor); panelin Durdur düğmesi çalışır"
        return
    _state["kisayol"] = STOP_KEY
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_HOTKEY:
            stop(f"{STOP_KEY} kısayolu")


_started = False


def start():
    """The emergency-stop hotkey (Ctrl+Alt+End) on this PC; called when the agent starts."""
    global _started
    if _started or sys.platform != "win32":
        return
    _started = True
    threading.Thread(target=_hotkey_loop, name="ekran-kisayol", daemon=True).start()


# ---- tools (tools.LOCAL) -----------------------------------------------------------------------------------------

def status(oturum=""):
    c = _cfg()
    out = {"pc": CFG["name"], "acik": bool(c.get("acik", True)), "durduruldu": _stop.is_set(), "neden": _state["neden"],
           "engelli": c.get("engelli") or [], "engelli_acik": blockers_running(), "kisayol": _state["kisayol"],
           "uia": "hata: " + _uia.error if _uia.error else ("çalışıyor" if _uia.proc else "ilk kullanımda açılır"),
           "oturumlar": {k: sorted(s["apps"]) for k, s in _sessions.items()},
           "son": list(_log)[-15:]}
    if sys.platform == "win32":
        with _Dpi():
            out["ekran"] = list(_screen_size())
    if oturum:
        out["bu_oturum_izinli"] = sorted(_session(oturum)[1]["apps"])
    return out


def ekran_durum(oturum=""):
    """Screen control on this PC: on/off, emergency stop, games that block it, apps this session may control."""
    return status(oturum)


def ekran_goruntu(genislik=1280, oturum=""):
    _check_on()
    key, s = _session(oturum)
    rgb = _capture()
    h, w, _ = rgb.shape
    out_w = max(480, min(int(genislik or 1280), w))
    small = _shrink(rgb, out_w)
    scale = small.shape[1] / w
    s["olcek"] = (scale, w, h)
    with _Dpi():
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        fg = _foreground()
    _record(key, "goruntu", fg["uygulama"])
    return {"png_b64": base64.b64encode(_png(small)).decode(), "genislik": small.shape[1], "yukseklik": small.shape[0],
            "olcek": round(scale, 4), "ekran": [w, h], "imlec": [round(pt.x * scale), round(pt.y * scale)],
            "on_pencere": {"baslik": fg["baslik"], "uygulama": fg["uygulama"],
                           "izinli": fg["uygulama"] in s["apps"]},
            "durduruldu": _stop.is_set(), "pc": CFG["name"]}


def ekran_pencereler(oturum=""):
    """Visible top-level windows (title, app, position in the last screenshot's coordinates)."""
    _check_on()
    key, s = _session(oturum)
    scale = s["olcek"][0] if s.get("olcek") else None
    out = []
    with _Dpi():
        fg = user32.GetForegroundWindow()

        def cb(hwnd, _):
            if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
                title = _win_text(hwnd)
                if title:
                    r = wintypes.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(r))
                    if r.right - r.left > 40 and r.bottom - r.top > 30:
                        w = _window(hwnd)
                        item = {"baslik": title, "uygulama": w["uygulama"], "on": hwnd == fg,
                                "izinli": w["uygulama"] in s["apps"],
                                "kapali": w["uygulama"] in FORBIDDEN}
                        if scale:
                            item["kutu"] = [round(r.left * scale), round(r.top * scale), round(r.right * scale),
                                            round(r.bottom * scale)]
                        out.append(item)
            return True

        user32.EnumWindows(_EnumProc(cb), 0)
    return out[:40]


def ekran_uygulama_izni(uygulama, oturum=""):
    """Lets this session control windows of one app (e.g. notepad.exe) until the agent restarts or 8 hours pass.
    The client asks the user before this call (its approval window)."""
    _check_on()
    app = _exe_name(uygulama)
    if not re.fullmatch(r"[\w .()+-]{1,80}\.exe", app):
        raise ValueError("uygulama: bir program adı ver, örneğin notepad.exe")
    if app in FORBIDDEN:
        raise PermissionError(f"{app} ekran kontrolüne kapalı (ajan onay pencereleri, kabuklar, Gezgin, sistem araçları "
                              "ve parola yöneticileri için izin verilmez)")
    key, s = _session(oturum)
    s["apps"].update({app, SAME_APP.get(app, app)})
    _record(key, "izin", app)
    bus.emit("ekran", f"{CFG['name']}: {app} için ekran kontrolü izni", f"Durdurmak için {STOP_KEY} ya da panel",
             "warn")
    note = " Tarayıcıda yalnızca kullanıcının istediği işi yap; ödeme, giriş ve gönderme kullanıcının işidir." \
        if app in BROWSERS else ""
    return {"ok": True, "uygulama": app, "izinli": sorted(s["apps"]), "durdurma": STOP_KEY,
            "not": "Bu oturum artık bu uygulamanın pencerelerine tıklayıp yazabilir." + note}


def _find_exe(name):
    n = str(name or "").strip().strip('"')
    n = APP_ALIASES.get(_norm(n), n)
    if os.path.isabs(n):
        return n if os.path.isfile(n) and n.lower().endswith(".exe") else None
    exe = _exe_name(n)
    hit = shutil.which(exe)
    if hit:
        return hit
    try:  # App Paths (chrome.exe, winword.exe...)
        import winreg
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(root, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as k:
                    v = winreg.QueryValue(k, None).strip('"')
                    if v and os.path.isfile(v):
                        return v
            except OSError:
                pass
    except ImportError:
        pass
    return None


def ekran_uygulama_ac(uygulama, oturum=""):
    """Starts a program (no arguments) and allows this session to control it. Always asks the user first."""
    _check_act()
    exe = _find_exe(uygulama)
    if not exe:
        raise FileNotFoundError(f"{uygulama} bulunamadı: program adı (notepad, calc, chrome...) ya da tam .exe yolu ver")
    app = os.path.basename(exe).lower()
    if app in FORBIDDEN:
        raise PermissionError(f"{app} ekran kontrolüyle açılamaz (kabuklar, sistem araçları ve ajan uygulamaları kapalı)")
    from . import winfront
    key, s = _session(oturum)
    before = winfront.top_windows()
    subprocess.Popen([exe], cwd=os.path.expanduser("~"), close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    names = {app, SAME_APP.get(app, app)}
    s["apps"].update(names)
    win = _launched_window(before, names)
    _record(key, "uygulama_ac", app)
    bus.emit("ekran", f"{CFG['name']}: {app} açıldı (ekran kontrolü)", f"Durdurmak için {STOP_KEY} ya da panel", "warn")
    time.sleep(0.4)
    return {"ok": True, "uygulama": app, "pencere": win.get("title", ""), "one_geldi": win.get("front"),
            "izinli": sorted(s["apps"]), "sonraki": "ekran_goruntu ile pencereyi gör"}


def _launched_window(before, names, timeout=10.0):
    """The started app's window (a new one, else an existing one of that app: some apps reuse their window), brought
    forward. winfront.front_after_launch only knows terminal windows."""
    from . import winfront
    end = time.time() + timeout
    hit = None
    while time.time() < end and not hit:
        old = None
        for hwnd, (_cls, title) in winfront.top_windows().items():
            if not title:
                continue
            w = _window(hwnd)
            if w["uygulama"] in names:
                if hwnd not in before:
                    hit = (hwnd, title)
                    break
                old = old or (hwnd, title)
        if not hit and old and time.time() > end - timeout + 3:  # nothing new after 3 s: the app reused a window
            hit = old
        time.sleep(0.25)
    if not hit:
        return {"title": "", "front": False}
    time.sleep(0.5)
    with _Dpi():
        how = winfront.bring_to_front(hit[0])
    _wait_idle(_real_pid(hit[0]), timeout=5.0)
    time.sleep(1.0)  # store apps (and Windows 11 Notepad) finish their first layout after "idle"
    return {"title": hit[1], "front": bool(how)}


def ekran_pencere_sec(baslik="", uygulama="", oturum=""):
    """Brings an allowed app's window to the front (by title part and/or app name)."""
    _check_act()
    from . import winfront
    key, s = _session(oturum)
    want_app, want_title = _exe_name(uygulama) if uygulama else "", _norm(baslik)
    hits = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and _win_text(hwnd):
            w = _window(hwnd)
            if (not want_app or w["uygulama"] == want_app) and (not want_title or want_title in _norm(w["baslik"])):
                hits.append((hwnd, w))
        return True

    user32.EnumWindows(_EnumProc(cb), 0)
    if not hits:
        raise FileNotFoundError("Bu başlık/uygulamayla görünür bir pencere yok (ekran_pencereler ile bak)")
    hwnd, w = hits[0]
    _allowed(s, w, "pencere seçme")
    how = winfront.bring_to_front(hwnd)
    _record(key, "pencere_sec", w["uygulama"], w["baslik"])
    return {"ok": bool(how), "baslik": w["baslik"], "uygulama": w["uygulama"],
            "not": "" if how else "pencere öne gelemedi; görev çubuğunda yanıp sönüyor"}


def _click(s, key, x, y, dugme, cift, kritik, neden=""):
    _check_act()
    if dugme not in MOUSEEVENTF:
        raise ValueError("dugme: sol, sag ya da orta")
    sx, sy = _to_screen(s, x, y)
    with _Dpi():
        win = _window_at(sx, sy)
        app = _allowed(s, win, "tıklama")
        info = _uia.ask({"op": "nokta", "x": sx, "y": sy})
        if not kritik:
            if info is None:
                raise PermissionError("Tıklanacak yerdeki öğe okunamadı (UI Automation çalışmıyor): geri dönüşü olmayan "
                                      "bir düğme olabilir. Gerekirse ekran_kritik_tikla ile kullanıcı onayıyla tıkla")
            word = irreversible_word(info)
            if word:
                raise PermissionError(f"'{info.get('ad') or word}' geri dönüşü olmayan bir işlem gibi görünüyor ({word}). "
                                      "Kullanıcı gerçekten istiyorsa ekran_kritik_tikla ile, nedenini yazarak tıkla: "
                                      "kullanıcıya ayrıca sorulur")
        down, up = MOUSEEVENTF[dugme]
        if not user32.SetCursorPos(sx, sy):
            raise RuntimeError("imleç taşınamadı")
        time.sleep(0.03)
        seq = [_mouse(down), _mouse(up)] * (2 if cift else 1)
        _send(seq)
    _record(key, "kritik_tikla" if kritik else "tikla", app,
            f"({x},{y}) {(info or {}).get('ad', '')}" + (f" · neden: {neden}" if kritik else ""))
    time.sleep(0.25)
    with _Dpi():
        fg = _foreground()
    return {"ok": True, "tiklanan": {"ad": (info or {}).get("ad", ""), "tur": (info or {}).get("tur", "")},
            "on_pencere": {"baslik": fg["baslik"], "uygulama": fg["uygulama"]},
            "dogrula": "sonucu görmek için ekran_goruntu çağır"}


def ekran_tikla(x, y, dugme="sol", cift=False, oturum=""):
    """Clicks at (x, y) of the last screenshot inside an allowed app. Irreversible-looking buttons are refused."""
    key, s = _session(oturum)
    return _click(s, key, x, y, dugme, bool(cift), False)


def ekran_kritik_tikla(x, y, neden, dugme="sol", oturum=""):
    """Clicks an irreversible-looking button (send, buy, delete...). Only after the user approved this call."""
    if not str(neden or "").strip():
        raise ValueError("neden: kullanıcının bunu neden istediğini yaz (onay penceresinde görünür)")
    key, s = _session(oturum)
    return _click(s, key, x, y, dugme, False, True, str(neden))


def _wait_idle(pid, timeout=3.0):
    """Waits until the app takes input (WaitForInputIdle). Keys sent while an app is still starting come out garbled
    (Windows 11 Notepad repeated characters: "Makinesi" -> "iiiinesi")."""
    if not pid:
        return
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    user32.WaitForInputIdle.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    h = k32.OpenProcess(0x00100000 | 0x1000, False, int(pid))  # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return
    try:
        user32.WaitForInputIdle(h, int(timeout * 1000))
    finally:
        k32.CloseHandle(h)


def _check_typing(s, verb, text=None):
    with _Dpi():
        fg = _foreground()
    app = _allowed(s, fg, verb)
    _wait_idle(fg.get("pid"))
    info = _uia.ask({"op": "odak"})
    why = sensitive_field(info)
    if why:
        raise PermissionError(f"{verb}: {why}; parola, kart, PIN ve doğrulama kodlarını yalnızca kullanıcı yazar")
    if text is not None:
        why = risky_text(text, info)
        if why:
            raise PermissionError(f"{verb}: {why}; bunu yalnızca kullanıcı yazar")
    return fg, app, info


def ekran_yaz(metin, oturum=""):
    """Types text into the focused field of an allowed app (\\n = Enter, \\t = Tab)."""
    _check_act()
    key, s = _session(oturum)
    text = str(metin or "")
    if not text:
        raise ValueError("metin boş")
    if len(text) > 5000:
        raise ValueError("metin en fazla 5000 karakter")
    fg, app, _ = _check_typing(s, "yazma", text)
    typed = 0
    for ch in text:
        if _stop.is_set():
            raise PermissionError(f"Acil durdurma: yazma {typed}/{len(text)} karakterde kesildi")
        if ch == "\r":
            continue
        if ch in "\n\t ":  # Enter, Tab and Space as real keys: some editors drop them as Unicode packets
            vk = {"\n": 0x0D, "\t": 0x09, " ": 0x20}[ch]
            _send([_key(vk), _key(vk, up=True)])
        else:
            units = ch.encode("utf-16-le")
            seq = []
            for i in range(0, len(units), 2):
                code = int.from_bytes(units[i:i + 2], "little")
                seq += [_key(0, scan=code, unicode=True), _key(0, up=True, scan=code, unicode=True)]
            _send(seq)
        typed += 1
        if typed % 40 == 0 and user32.GetForegroundWindow() != fg["hwnd"]:
            raise PermissionError(f"Ön pencere değişti: yazma {typed}/{len(text)} karakterde durduruldu")
        time.sleep(TYPE_DELAY)  # WinUI editors (Windows 11 Notepad) drop characters that come faster
    _record(key, "yaz", app, f"{len(text)} karakter")
    out = {"ok": True, "yazilan": typed, "uygulama": app}
    time.sleep(0.2)
    got = _uia.ask({"op": "metin"})  # the field's text as UI Automation reads it (no clipboard)
    field = (got or {}).get("metin")
    if isinstance(field, str):
        norm = lambda t: t.replace("\r\n", "\n").replace("\r", "\n")  # noqa: E731
        ok = norm(text) in norm(field)
        out["dogrulandi"] = ok
        if not ok:
            out["alandaki_metin"] = field[-300:]
            out["uyari"] = ("Alandaki metin yazılanla aynı değil (bazı karakterler düşmüş olabilir). ekran_goruntu ile "
                            "bak; gerekirse ctrl+z ile geri al ve yeniden yaz.")
    else:
        out["dogrula"] = "alanın metni okunamadı: sonucu görmek için ekran_goruntu çağır"
    return out


def parse_keys(tuslar):
    parts = [p.strip().lower() for p in re.split(r"\s*\+\s*", str(tuslar or "").strip()) if p.strip()]
    if not parts:
        raise ValueError("tuslar boş: örneğin ctrl+s, enter, alt+tab")
    vks = []
    for p in parts:
        if p in VK:
            vks.append(VK[p])
        elif len(p) == 1 and p.isascii() and p.isalnum():
            vks.append(ord(p.upper()))
        else:
            raise ValueError(f"bilinmeyen tuş: {p} (harf, rakam, ctrl, alt, shift, enter, tab, esc, f1-f12, yön "
                             "tuşları...; metin için ekran_yaz)")
    if 0x5B in vks:
        raise PermissionError("Windows tuşlu kısayollar kapalı (Win+R komut çalıştırır)")
    if {0x11, 0x10, 0x1B} <= set(vks) or ({0x11, 0x12} <= set(vks) and (0x2E in vks or VK_END in vks)):
        raise PermissionError("Bu sistem kısayolu kapalı")
    return vks


def ekran_tus(tuslar, oturum=""):
    """Presses a key or a shortcut (ctrl+s, enter, alt+tab, f5...) in an allowed app."""
    _check_act()
    key, s = _session(oturum)
    vks = parse_keys(tuslar)
    plain = [v for v in vks if v not in MODIFIERS]
    printable = any(0x30 <= v <= 0x5A for v in plain) and not ({0x11, 0x12} & set(vks))
    fg, app, info = _check_typing(s, "tuş", None) if printable else (None, None, None)
    if not printable:
        with _Dpi():
            fg = _foreground()
        app = _allowed(s, fg, "tuş")
        if {0x0D, 0x20} & set(plain):  # Enter / Space on a focused "Send" / "Delete" button
            info = _uia.ask({"op": "odak"})
            if info is None:
                raise PermissionError("Odaktaki öğe okunamadı (UI Automation çalışmıyor); Enter/Boşluk yerine düğmeye "
                                      "ekran_tikla ya da ekran_kritik_tikla ile tıkla")
            word = irreversible_word(info) if "Button" in str(info.get("tur")) or "MenuItem" in str(info.get("tur")) \
                else None
            if word:
                raise PermissionError(f"Odakta '{info.get('ad')}' düğmesi var ({word}): geri dönüşü olmayan işlem için "
                                      "ekran_kritik_tikla kullan")
    seq = [_key(v) for v in vks] + [_key(v, up=True) for v in reversed(vks)]
    _send(seq)
    _record(key, "tus", app, str(tuslar))
    time.sleep(0.15)
    return {"ok": True, "tuslar": str(tuslar), "uygulama": app}


def ekran_kaydir(x, y, miktar=-3, oturum=""):
    """Scrolls at (x, y) of the last screenshot: negative = down, positive = up (wheel notches)."""
    _check_act()
    key, s = _session(oturum)
    sx, sy = _to_screen(s, x, y)
    n = max(-30, min(30, int(miktar or 0)))
    if not n:
        raise ValueError("miktar 0 olamaz")
    with _Dpi():
        app = _allowed(s, _window_at(sx, sy), "kaydırma")
        user32.SetCursorPos(sx, sy)
        _send([_mouse(MOUSEEVENTF_WHEEL, n * 120)])
    _record(key, "kaydir", app, str(n))
    return {"ok": True, "uygulama": app}


def set_on(acik):
    c = _cfg()
    c["acik"] = bool(acik)
    save(CFG)
    bus.emit("ekran", f"{CFG['name']}: ekran kontrolü {'açık' if acik else 'kapalı'}", "", "info")
    return status()


TOOLS = (ekran_durum, ekran_goruntu, ekran_pencereler, ekran_uygulama_izni, ekran_uygulama_ac, ekran_pencere_sec,
         ekran_tikla, ekran_kritik_tikla, ekran_yaz, ekran_tus, ekran_kaydir)
