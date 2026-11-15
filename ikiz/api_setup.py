"""Public installer endpoints: a PowerShell bootstrap (/kur) and the project source zip (/kur.zip).

Both are reachable without a token by anything on the LAN, so they only ever serve project source:
never config.json, the token, logs or anything outside the project root.
"""
import io
import os
import re
import zipfile
from pathlib import PurePosixPath

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response

from . import system
from .config import CFG, ROOT

router = APIRouter()

NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
HOST_RE = re.compile(r"[A-Za-z0-9.-]{1,253}")
IPV4_RE = re.compile(r"(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})")
DIR_RE = re.compile(r"[A-Za-z]:\\[A-Za-z0-9 _.\\-]*")
DEFAULT_DIR = "C:\\ikiz"

EXCLUDE_DIRS = {".venv", ".git", "logs", "tools", "__pycache__", "node_modules", "venv"}
EXCLUDE_FILES = {"config.json", "config.json.tmp", "chat_pcs.json", "chat_pcs.json.tmp"}
MAX_FILE = 10 * 1024 * 1024  # source files only; anything bigger (models, dumps) is not ours to ship
EXCLUDE_SUFFIXES = (".ikiz-part", ".pyc", ".pyo", ".log")


def valid_dir(d):
    """A plain absolute Windows path (drive letter, no quotes/$/;/& etc., no . or .. parts)."""
    if len(d) > 120 or not DIR_RE.fullmatch(d):
        return False
    parts = d[3:].split("\\")
    if parts and parts[-1] == "":
        parts.pop()
    return bool(parts) and all(p and p.strip() == p and not p.endswith(".") for p in parts)


def valid_ipv4(h):
    m = IPV4_RE.fullmatch(h)
    return bool(m) and all(int(x) <= 255 for x in m.groups())


def _host_port(request):
    """(host, port) the request was addressed to, validated; raises 400 on anything odd."""
    raw = request.headers.get("host", "")
    host, _, port = raw.rpartition(":") if raw.count(":") == 1 else (raw, "", "")
    if not host and not port:
        host = raw
    port = port or str(CFG["port"])
    if not HOST_RE.fullmatch(host) or not port.isdigit() or not 0 < int(port) < 65536:
        raise HTTPException(400, "Geçersiz Host başlığı")
    return host, port


def build_script(ad, dir_, host, port, ip):
    """The bootstrap text; every interpolated value was validated by the caller. No ad = this PC's own name."""
    ad_expr = f"'{ad}'" if ad else "$env:COMPUTERNAME"
    return f"""# ikiz kurulumu: indirir, açar, kur.ps1'i çalıştırır. Yönetici PowerShell'de çalıştır.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$ad = {ad_expr}
$dir = '{dir_}'
$kaynak = 'http://{host}:{port}'
$zip = Join-Path $env:TEMP 'ikiz-kur.zip'
$tmp = Join-Path $env:TEMP 'ikiz-kur-dosyalar'
try {{
    Write-Host "> ikiz indiriliyor: $kaynak/kur.zip"
    Invoke-WebRequest -UseBasicParsing -Uri "$kaynak/kur.zip" -OutFile $zip
    Write-Host "> Dosyalar açılıyor: $dir"
    if (Test-Path $tmp) {{ Remove-Item $tmp -Recurse -Force }}
    Expand-Archive -Path $zip -DestinationPath $tmp -Force
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    # config.json zip'te yok, yani mevcut ayarlar ve token korunur
    Copy-Item -Path (Join-Path $tmp '*') -Destination $dir -Recurse -Force
    Remove-Item $tmp, $zip -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "> Kurulum betiği çalışıyor (PC adı: $ad)"
    Write-Host '! Bu PC bir süre sonra eşleşmek isteyecek: {ip} adresindeki ikiz panelinde (http://{ip}:{port}) "Onayla"ya bas.'
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $dir 'kur.ps1') -Ad $ad -Eslestir '{ip}'
    if ($LASTEXITCODE -ne 0) {{ throw "kur.ps1 başarısız oldu (çıkış kodu $LASTEXITCODE)" }}
    Write-Host 'Tamam. Claude için bir kez giriş gerekir: panelde Projeler > Giriş yap, ya da: claude auth login'
}} catch {{
    Write-Host "! Kurulum başarısız: $($_.Exception.Message)" -ForegroundColor Red
}}
"""


@router.get("/kur")
async def kur(request: Request, ad: str = "", dir: str = ""):
    if ad and not NAME_RE.fullmatch(ad):
        raise HTTPException(400, "Geçersiz ad: yalnızca harf, rakam, _ ve - (en fazla 32 karakter)")
    dir = dir or DEFAULT_DIR
    if not valid_dir(dir):
        raise HTTPException(400, "Geçersiz klasör: C:/yol biçiminde düz bir Windows yolu olmalı")
    host, port = _host_port(request)
    if host.lower() == "localhost" or host.startswith("127."):
        host = system.lan_ip()
    ip = host if valid_ipv4(host) else system.lan_ip()
    script = build_script(ad, dir, host, port, ip)
    return PlainTextResponse(script)


def project_files():
    """Relative posix paths of the source files to ship; never follows symlinks out of the project."""
    out = []
    root = os.fspath(ROOT)
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS and not d.startswith(".")
                         and not os.path.islink(os.path.join(base, d)))
        for f in sorted(files):
            full = os.path.join(base, f)
            if (f in EXCLUDE_FILES or f.startswith(".") or f.endswith(EXCLUDE_SUFFIXES)
                    or os.path.islink(full)):
                continue
            try:
                if os.path.getsize(full) > MAX_FILE:
                    continue
            except OSError:
                continue
            out.append(PurePosixPath(*os.path.relpath(full, root).split(os.sep)).as_posix())
    return out


def build_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in project_files():
            try:
                z.write(ROOT / rel, rel)
            except OSError:
                pass  # a file being rewritten right now; the agent keeps running while we zip
    return buf.getvalue()


@router.get("/kur.zip")
async def kur_zip():
    import asyncio

    data = await asyncio.to_thread(build_zip)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="ikiz.zip"'})
