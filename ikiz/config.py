"""Per-PC settings, stored in config.json next to the project (never committed)."""
import copy
import json
import os
import secrets
import socket
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("IKIZ_CONFIG", ROOT / "config.json"))
LOG_DIR = ROOT / "logs"
TOOLS_DIR = ROOT / "tools"

DEFAULTS = {
    "name": socket.gethostname(),
    "port": 7777,
    "token": "",
    # other PCs: [{"name": "PC1", "url": "http://192.168.1.100:7777"}]
    "peers": [],
    "shared_dir": str(Path.home() / "ikiz-paylasim"),
    # extra folders offered as shortcuts in the file browser
    "file_roots": [],
    "audio_port": 7778,
    "deskflow_dir": r"C:\Program Files\Deskflow",
    "llm": {
        "llama_dir": "",
        "model_dirs": [],
        "model": "",
        "ctx": 8192,
        "ngl": 99,
        "server_port": 8080,
        "rpc_port": 50052,
    },
    "alerts": {"gpu_temp": 83, "disk_free_gb": 15, "ram_pct": 92},
}


def _merge(base, user):
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def save(cfg):
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def load():
    cfg = copy.deepcopy(DEFAULTS)
    if CONFIG_PATH.exists():
        _merge(cfg, json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig")))
    if not cfg["token"]:
        cfg["token"] = secrets.token_urlsafe(24)
        save(cfg)
    Path(cfg["shared_dir"]).mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(exist_ok=True)
    return cfg


CFG = load()


def peer_by_name(name):
    for p in CFG["peers"]:
        if p["name"].lower() == str(name).lower():
            if not p.get("url"):
                raise KeyError(f"{p['name']} henüz ağda bulunamadı (ajanı çalışıyor mu?)")
            return p
    raise KeyError(f"Bilinmeyen PC: {name}. Tanımlı olanlar: {[p['name'] for p in CFG['peers']]}")
