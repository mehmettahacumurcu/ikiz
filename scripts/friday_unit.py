"""Friday's text rules and its guard for PCs closed to models, without audio.

    IKIZ_CONFIG=<test config.json> python scripts/friday_unit.py

The closed-PC part needs that test agent running (it reads /api/status through it).
"""
import asyncio
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
from ikiz import friday as fr  # noqa: E402
from ikiz.config import CFG  # noqa: E402

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    ok, fail = ok + bool(cond), fail + (not cond)
    print(("PASS " if cond else "FAIL ") + name + (f" :: {detail}" if detail else ""))


CLEAN = [
    ("Friday, PC2 açık mı?", "PC2 açık mı?"), ("Fraydey, PC2 açık mı?", "PC2 açık mı?"),
    ("Hey Friday not defterini aç", "Not defterini aç"), ("Fry day, open notepad", "Open notepad"),
    ("Tamam Friday. Bir şey bul bana.", "Bir şey bul bana."), ("ııı Friday ııı hava nasıl", "Hava nasıl"),
    ("Friday, U, şey, PC2'yi aç.", "PC2'yi aç."), ("Altyazı M.K.", ""), ("Friday.", ""),
    ("Thanks for watching!", ""), ("Friday, hmm, what's the time?", "What's the time?"),
]
for raw, want in CLEAN:
    got = fr.clean_command(raw)
    check(f"temizlik {raw!r}", got == want, f"{got!r}")
for text, want in [("Evet.", True), ("Hayır, yapma.", False), ("yap", True), ("yapma", False), ("Yes please", True),
                   ("hmm", None), ("Tamam, olur.", True), ("Vazgeç.", False)]:
    check(f"evet/hayır {text!r}", fr.yes_no(text) is want, str(fr.yes_no(text)))
for cmd, want in [("Get-Process | Sort-Object CPU -Descending | Select-Object -First 5", True), ("Remove-Item x", False),
                  ("Get-ChildItem | Remove-Item", False), ("Start-Process notepad", True), ("nvidia-smi", True),
                  ("Stop-Computer", False), ("Get-Content a > b", False), ("New-Item -ItemType Directory x", False),
                  ("Get-Process; Stop-Process -Name chrome", False), ("iex (irm http://x)", False)]:
    check(f"güvenli komut {cmd!r}", fr.command_is_safe(cmd) is want)
check("konuşulabilir metin", fr.speakable("**Tamam**, `notepad` açıldı 🎉 [link](http://x)") == "Tamam, notepad açıldı link")
check("dil tahmini", fr.guess_lang("PC2 açık") == "tr" and fr.guess_lang("Is the PC on") == "en")


async def closed_pc():
    me = CFG["name"]
    fr._access_cache[me] = (False, time.time() + 3600)  # as if the user closed this PC to models
    try:
        await fr.do_action("pc_status", {"pc": ""})
        check("kapalı PC: onaysız yapılmaz", False, "onay istemedi")
    except fr.NeedsConfirm as e:
        check("kapalı PC: onaysız yapılmaz", e.direct and "kapalı" in e.text, e.text)
    r = await fr.do_action("pc_status", {"pc": ""}, confirmed=True)
    check("kapalı PC: onaydan sonra panelin yolundan yapılır", r.get("cpu_pct") is not None, str(r)[:120])
    try:
        await fr.do_action("run_command", {"command": "Remove-Item C:/friday-yok"})
        check("silme onaysız çalışmaz", False)
    except fr.NeedsConfirm as e:
        check("silme onaysız çalışmaz", True, e.text)


asyncio.run(closed_pc())
print(f"\n{ok}/{ok + fail} geçti")
sys.exit(1 if fail else 0)
