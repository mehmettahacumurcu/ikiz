"""Friday end to end, without a microphone: sentences are synthesized with Friday's own TTS, padded with quiet
noise and fed to the listener as if the microphone heard them (POST /api/friday/inject). Checks what happens next
in Friday's history (and, with the mock model, what text reached the "model").

    python scripts/friday_e2e.py http://127.0.0.1:7791 <token> [--mock-log path] [--only name,name]

Run it against a TEST agent (its own config, port and llm.server_port). Without a model server it checks the
"no local model" answer; with scripts/friday_mock_llm.py on llm.server_port it also checks tool calls and the
yes/no confirmation by voice. Nothing here plays sound (inject mode plays "dry").
"""
import base64
import io
import json
import os
import sys
import time
import wave

import httpx
import numpy as np

BASE, TOKEN = sys.argv[1], sys.argv[2]
ARGS = sys.argv[3:]
MOCK_LOG = ARGS[ARGS.index("--mock-log") + 1] if "--mock-log" in ARGS else None
ONLY = set(ARGS[ARGS.index("--only") + 1].split(",")) if "--only" in ARGS else None
GPU = "--gpu" in ARGS  # speech-to-text with large-v3-turbo on the GPU (else small on the CPU)
H = {"Authorization": f"Bearer {TOKEN}"}
c = httpx.Client(base_url=BASE, headers=H, timeout=300)
TR, EN = "tr_TR-dfki-medium", "en_GB-cori-high"
results = []


def api(method, path, body=None):
    r = c.request(method, path, json=body)
    if r.status_code >= 400:
        raise RuntimeError(f"{path}: {r.status_code} {r.text[:300]}")
    return r.json()


def say(text, voice, pre=0.8, post=1.6, noise=60, gap_after=None):
    """-> base64 WAV: quiet room noise, the sentence, quiet room noise."""
    r = api("POST", "/api/friday/tts", {"text": text, "voice": voice})
    with wave.open(io.BytesIO(base64.b64decode(r["wav"]))) as w:
        sr, x = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), "<i2")
    rng = np.random.default_rng(len(text))
    n = lambda s: rng.normal(0, noise, int(sr * s)).astype("<i2")
    parts = [n(pre), x, n(post)]
    if gap_after:  # "Friday" ... pause ... command
        parts = [n(pre), x, n(gap_after[0])]
        r2 = api("POST", "/api/friday/tts", {"text": gap_after[1], "voice": voice})
        with wave.open(io.BytesIO(base64.b64decode(r2["wav"]))) as w:
            parts += [np.frombuffer(w.readframes(w.getnframes()), "<i2"), n(post)]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.concatenate(parts).tobytes())
    return base64.b64encode(buf.getvalue()).decode()


def last_id():
    h = api("GET", "/api/friday")["history"]
    return h[-1]["id"] if h else 0


def wait_idle(since, want_friday=True, timeout=120):
    """Waits until Friday answered (an entry by Friday after `since`) and is not busy; -> new entries."""
    t = time.time()
    while time.time() - t < timeout:
        st = api("GET", f"/api/friday?since={since}")
        new = st["history"]
        done = any(e["role"] == "friday" for e in new) if want_friday else bool(new)
        if done and not st["busy"]:
            return st, new
        time.sleep(0.4)
    return api("GET", f"/api/friday?since={since}"), api("GET", f"/api/friday?since={since}")["history"]


def mock_last_user():
    if not MOCK_LOG or not os.path.exists(MOCK_LOG):
        return None
    lines = open(MOCK_LOG, encoding="utf-8").read().strip().splitlines()
    if not lines:
        return None
    msgs = json.loads(lines[-1])["messages"]
    users = [m for m in msgs if m["role"] == "user"]
    return users[-1]["content"] if users else None


def check(name, ok, detail):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + " :: " + detail, flush=True)


def case(name):
    return ONLY is None or name in ONLY


def run(name, wav, expect_cmd=True, timeout=120):
    since = last_id()
    t0 = time.time()
    api("POST", "/api/friday/inject", {"wav": wav})
    if not expect_cmd:
        time.sleep(6)
        st = api("GET", f"/api/friday?since={since}")
        return st, st["history"], time.time() - t0
    st, new = wait_idle(since, timeout=timeout)
    return st, new, time.time() - t0


def users(new):
    return [e for e in new if e["role"] == "user"]


def fridays(new):
    return [e for e in new if e["role"] == "friday"]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    api("POST", "/api/friday/stop")
    api("POST", "/api/friday/clear")
    api("POST", "/api/friday/settings", {"voice_reply": True, "stt_device": "auto" if GPU else "cpu",
                                         "stt_model": "large-v3-turbo" if GPU else "small"})
    voice_tr = api("GET", "/api/friday")["settings"]["voice_tr"]
    st = api("POST", "/api/friday/start", {"inject": True})
    assert st["enabled"] and st["inject"], st
    has_model = MOCK_LOG is not None

    if case("ambient"):
        st, new, dt = run("ambient", say("Bugün hava çok güzel, akşam dışarı çıkıp bir şeyler yiyelim mi?", TR),
                          expect_cmd=False)
        check("ambient: uyandırma kelimesi yokken hiçbir şey olmaz", not new, f"{len(new)} kayıt, durum {st['state']}")

    if case("tr_basic"):
        st, new, dt = run("tr_basic", say("Fraydey, bilgisayarların durumu ne?", TR))
        u, f = users(new), fridays(new)
        heard = u[0].get("heard") if u else None
        text = u[0]["text"] if u else ""
        check("tr: komut alındı, uyandırma kelimesi metinde yok", u and "fray" not in text.lower() and "friday" not in text.lower(),
              f"duyulan={heard!r} → LLM'e giden={text!r} ({dt:.1f} sn)")
        if has_model:
            sent = mock_last_user()
            check("tr: modele giden metin temiz", sent == text, f"model gördü={sent!r}")
            check("tr: araç çağrıldı (pc_list)", f and any(t["name"] == "pc_list" for t in f[0].get("tools", [])),
                  f"cevap={f[0]['text'][:100] if f else None!r}")
        else:
            check("tr: model yokken uygun mesaj", f and f[0].get("no_model"), f"cevap={f[0]['text'] if f else None!r}")
        check("tr: sesli cevap sentezlendi", f and f[0].get("tts") and f[0]["tts"]["voice"] == voice_tr,
              f"tts={f[0].get('tts') if f else None} hata={f[0].get('tts_error') if f else None}")

    if case("fillers"):
        st, new, dt = run("fillers", say("Friday, ııı, şey, PC iki açık mı?", TR))
        u = users(new)
        text = u[0]["text"] if u else ""
        check("dolgu sesleri temizlendi", u and not any(w in text.lower().split() for w in ("ııı", "ıı", "şey,", "şey")),
              f"duyulan={u[0].get('heard') if u else None!r} → {text!r}")

    if case("pause"):
        st, new, dt = run("pause", say("Fraydey.", TR, gap_after=(1.5, "PC iki açık mı?")))
        u = users(new)
        text = u[0]["text"] if u else ""
        check("'Friday' + duraksama + komut", u and text and "friday" not in text.lower(),
              f"duyulan={u[0].get('heard') if u else None!r} → {text!r} ({dt:.1f} sn)")

    if case("en"):
        st, new, dt = run("en", say("Friday, is PC two online?", EN))
        u, f = users(new), fridays(new)
        check("en: İngilizce komut, İngilizce ses", u and u[0].get("lang") == "en" and f and (f[0].get("tts") or {}).get("voice") == EN,
              f"{u[0]['text'] if u else None!r} lang={u[0].get('lang') if u else None} tts={(f[0].get('tts') or {}).get('voice') if f else None}")

    if case("lone_wake"):
        since = last_id()
        api("POST", "/api/friday/inject", {"wav": say("Friday.", EN, post=8)})
        time.sleep(10)
        st = api("GET", f"/api/friday?since={since}")
        check("yalnız 'Friday' (komut yok) → bekleyip vazgeçer", not users(st["history"]) and st["state"] == "listening",
              f"durum={st['state']} kayıt={len(st['history'])}")

    if has_model and case("confirm_yes"):
        folder = os.path.join(os.environ.get("TEMP", "C:\\Temp"), "friday-e2e-klasor")
        if os.path.isdir(folder):
            os.rmdir(folder)
        # the folder name is typed through the panel: speech would not spell a path
        since = last_id()
        api("POST", "/api/friday/ask", {"text": f"Test klasörünü oluştur, klasör: {folder}"})
        st = api("GET", f"/api/friday?since={since}")
        check("onay: değişiklik yapan komut önce onay ister", st["pending"] and not os.path.isdir(folder),
              f"soru={st['pending'] and st['pending']['text']!r}")
        st, new, dt = run("confirm_yes", say("Evet, yap.", TR))
        check("onay: sesli 'evet' (uyandırma kelimesi olmadan) → yapıldı", os.path.isdir(folder) and not st["pending"],
              f"klasör var={os.path.isdir(folder)} cevap={fridays(new)[-1]['text'][:90] if fridays(new) else None!r}")
        since = last_id()
        api("POST", "/api/friday/ask", {"text": f"Test klasörünü sil, klasör: {folder}"})
        st, new, dt = run("confirm_no", say("Hayır, yapma.", TR))
        check("onay: sesli 'hayır' → yapılmadı", os.path.isdir(folder) and any(e.get("cancelled") for e in fridays(new)),
              f"klasör hâlâ var={os.path.isdir(folder)}")
        if os.path.isdir(folder):
            os.rmdir(folder)

    if case("realtime"):
        since = last_id()
        t0 = time.time()
        api("POST", "/api/friday/inject", {"wav": say("Fraydey, PC iki açık mı?", TR), "realtime": True})
        st, new = wait_idle(since)
        u = users(new)
        check("gerçek zamanlı akış (mikrofon hızı)", u and u[0]["text"],
              f"{u[0]['text'] if u else None!r} toplam {time.time() - t0:.1f} sn")

    if case("stt_service"):
        # what another PC's Friday calls when this PC is chosen for speech-to-text
        wav = base64.b64decode(say("Not defterini aç.", TR, pre=0.2, post=0.2))
        with wave.open(io.BytesIO(wav)) as w:
            sr, x = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32)
        x16 = np.interp(np.arange(0, len(x), sr / 16000), np.arange(len(x)), x).astype("<i2")
        r = api("POST", "/api/friday/stt", {"pcm": base64.b64encode(x16.tobytes()).decode(),
                                             "model": "large-v3-turbo" if GPU else "small",
                                             "device": "auto" if GPU else "cpu", "language": "auto"})
        # the service is what is checked here; a CPU "small" model may still mishear one letter of the TTS voice
        check("STT servisi (/api/friday/stt)", r["language"] == "tr" and "terini" in r["text"].lower(),
              f"{r['text']!r} {r['language']} {r['seconds']} sn")

    api("POST", "/api/friday/stop")
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} geçti")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
