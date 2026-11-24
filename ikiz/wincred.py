"""Secrets in the Windows Credential Manager (generic credentials of the user ikiz runs as, DPAPI-protected).

Used for values the user types into the panel that must never land in config.json, a log or an API answer
(e.g. the Telegram bot token of the messaging gateway): the panel sends a value once, ikiz stores it here, and
later only tells whether one is stored. Nothing here logs or returns a value except read(), which only the code
that hands the secret to the program needing it calls.
"""
import ctypes
import sys
from ctypes import wintypes

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2  # this user on this PC, survives logoff (not roamed to other PCs)
ERROR_NOT_FOUND = 1168
MAX_BLOB = 2560  # CRED_MAX_CREDENTIAL_BLOB_SIZE (5 * 512)


class _CREDENTIAL(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]


def _api():
    if sys.platform != "win32":
        raise OSError("Windows Kimlik Bilgisi Yöneticisi yalnızca Windows'ta var")
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIAL), wintypes.DWORD]
    adv.CredWriteW.restype = wintypes.BOOL
    adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))]
    adv.CredReadW.restype = wintypes.BOOL
    adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    adv.CredDeleteW.restype = wintypes.BOOL
    adv.CredFree.argtypes = [ctypes.c_void_p]
    adv.CredFree.restype = None
    return adv


def write(target, value, user="ikiz"):
    blob = str(value).encode("utf-8")
    if not blob:
        raise ValueError("Boş değer saklanmaz")
    if len(blob) > MAX_BLOB:
        raise ValueError("Değer çok uzun")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = _CREDENTIAL(Type=CRED_TYPE_GENERIC, TargetName=target, CredentialBlobSize=len(blob),
                       CredentialBlob=ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)),
                       Persist=CRED_PERSIST_LOCAL_MACHINE, UserName=user)
    if not _api().CredWriteW(ctypes.byref(cred), 0):
        raise OSError(f"Kimlik bilgisi saklanamadı (Windows hata {ctypes.get_last_error()})")


def read(target):
    """The stored value, or None when there is none."""
    adv = _api()
    p = ctypes.POINTER(_CREDENTIAL)()
    if not adv.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(p)):
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return None
        raise OSError(f"Kimlik bilgisi okunamadı (Windows hata {err})")
    try:
        c = p.contents
        return bytes(c.CredentialBlob[:c.CredentialBlobSize]).decode("utf-8")
    finally:
        adv.CredFree(p)


def exists(target):
    try:
        return read(target) is not None
    except OSError:
        return False


def delete(target):
    adv = _api()
    if not adv.CredDeleteW(target, CRED_TYPE_GENERIC, 0):
        err = ctypes.get_last_error()
        if err != ERROR_NOT_FOUND:
            raise OSError(f"Kimlik bilgisi silinemedi (Windows hata {err})")


# ---- entries written by python-keyring (shared with other apps of the user) -----------------------------------
# python-keyring's Windows backend stores TargetName=<service>, UserName=<username>, the password as UTF-16-LE,
# persist ENTERPRISE; a second username of the same service goes to "<username>@<service>". The career assistant
# (C:\kariyer-asistani) keeps its Gmail app password that way: ikiz reads and writes the same entry, so the user
# types the password once for both.

CRED_PERSIST_ENTERPRISE = 3


def _read_full(target):
    adv = _api()
    p = ctypes.POINTER(_CREDENTIAL)()
    if not adv.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(p)):
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return None
        raise OSError(f"Kimlik bilgisi okunamadı (Windows hata {err})")
    try:
        c = p.contents
        return bytes(c.CredentialBlob[:c.CredentialBlobSize]), c.UserName
    finally:
        adv.CredFree(p)


def read_keyring(service, username):
    """The password python-keyring stored for (service, username), or None."""
    hit = _read_full(service)
    if not hit or (username and hit[1] != username):
        hit = _read_full(f"{username}@{service}")
    if not hit:
        return None
    blob = hit[0]
    try:
        return blob.decode("utf-16-le")
    except UnicodeDecodeError:
        return blob.decode("utf-8")


def write_keyring(service, username, password):
    """Stores a password exactly as python-keyring would (so keyring.get_password(service, username) reads it)."""
    hit = _read_full(service)
    target = service
    if hit and hit[1] and hit[1] != username:  # the service already holds another account: keyring's compound name
        target = f"{username}@{service}"
    blob = str(password).encode("utf-16-le")
    if not blob:
        raise ValueError("Boş değer saklanmaz")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = _CREDENTIAL(Type=CRED_TYPE_GENERIC, TargetName=target, CredentialBlobSize=len(blob),
                       CredentialBlob=ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)),
                       Persist=CRED_PERSIST_ENTERPRISE, UserName=username, Comment="Stored using python-keyring")
    if not _api().CredWriteW(ctypes.byref(cred), 0):
        raise OSError(f"Kimlik bilgisi saklanamadı (Windows hata {ctypes.get_last_error()})")


def delete_keyring(service, username):
    for target in (service, f"{username}@{service}"):
        hit = _read_full(target)
        if hit and (target != service or hit[1] == username):
            delete(target)
