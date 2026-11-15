"""Runs a chat harness in its console window and reports how it ended.

    python harness_run.py <status.json> <title> -- <harness command...>

The harness inherits this console untouched (no pipes, so its terminal UI works). When it exits, the exit code, its
run time and the last lines on the screen (read back from the console buffer) go to status.json, which harness.launch
watches for a few seconds to show a failed start in the panel. If the harness failed (non-zero code) or quit within a
few seconds, the window stays open with its error until a key is pressed, so the user can read it.
Standard library only: started with `python -I` from the user's working folder.
"""
import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes

QUICK = 10.0  # an exit sooner than this is a failed start, whatever the exit code
TAIL = 15


class _COORD(ctypes.Structure):
    _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]


class _RECT(ctypes.Structure):
    _fields_ = [("Left", wintypes.SHORT), ("Top", wintypes.SHORT), ("Right", wintypes.SHORT),
                ("Bottom", wintypes.SHORT)]


class _CSBI(ctypes.Structure):
    _fields_ = [("dwSize", _COORD), ("dwCursorPosition", _COORD), ("wAttributes", wintypes.WORD),
                ("srWindow", _RECT), ("dwMaximumWindowSize", _COORD)]


def screen_tail(n=TAIL):
    """The last n non-empty lines above the cursor in this console's screen buffer (what the harness printed)."""
    try:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = wintypes.HANDLE
        # CONOUT$ is the active screen buffer even when stdout is redirected
        h = k.CreateFileW("CONOUT$", 0xC0000000, 3, None, 3, 0, None)
        if not h or h == wintypes.HANDLE(-1).value:
            return []
        try:
            info = _CSBI()
            if not k.GetConsoleScreenBufferInfo(h, ctypes.byref(info)):
                return []
            width, last = info.dwSize.X, info.dwCursorPosition.Y
            first = max(0, last - 200)
            lines = []
            buf = ctypes.create_unicode_buffer(width)
            got = wintypes.DWORD()
            for y in range(first, last + 1):
                if k.ReadConsoleOutputCharacterW(h, buf, width, _COORD(0, y), ctypes.byref(got)):
                    lines.append(buf.value[:got.value].rstrip())
            return [x for x in lines if x.strip()][-n:]
        finally:
            k.CloseHandle(h)
    except (OSError, AttributeError, ValueError):
        return []


def _write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def main(argv):
    status, title, cmd = argv[0], argv[1], argv[argv.index("--") + 1:]
    os.system("")  # turn on VT processing for the colour codes below
    ctypes.windll.kernel32.SetConsoleTitleW(title)
    t0 = time.time()
    try:
        child = subprocess.Popen(cmd)
    except OSError as e:
        code, tail = None, [f"{cmd[0]}: {e}"]
        print(tail[0])
    else:
        _write(status, {"pid": child.pid, "t": t0, "running": True})
        while True:
            try:
                code = child.wait()
                break
            except KeyboardInterrupt:  # Ctrl+C is the harness' own key (stop the answer): keep waiting for it
                continue
        tail = screen_tail()
    secs = round(time.time() - t0, 1)
    failed = code != 0 or secs < QUICK
    _write(status, {"exit": code, "secs": secs, "t": t0, "failed": failed, "tail": tail})
    if failed:
        why = f"çıkış kodu {code}" if code is not None else "başlatılamadı"
        print(f"\n\x1b[31m{title} {secs:g} sn sonra kapandı ({why}).\x1b[0m Hata yukarıda; panelde de gösterildi.")
        print("Pencereyi kapatmak için bir tuşa bas…", flush=True)
        try:
            import msvcrt
            msvcrt.getwch()
        except (ImportError, OSError, KeyboardInterrupt):
            time.sleep(60)
    return 1 if code is None else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
