"""Tests only: a fake IMAP server with the part of imaplib.IMAP4's interface that eposta.py uses, backed by .eml
files in a folder (IKIZ_EPOSTA_SAHTE=<folder>). It refuses everything that could change a mailbox (a writable
SELECT, BODY[ without PEEK, STORE, COPY, MOVE, EXPUNGE, APPEND) and appends every command to <folder>/komutlar.jsonl,
so a test can prove the real code only reads.

Folder: <uid>.eml files (INBOX; the fake "[Gmail]/Tüm Postalar" holds the same mail) and an optional okunan.json
(list of uids already read). IKIZ_EPOSTA_SAHTE_GMAIL=1 announces Gmail's X-GM-RAW search.
"""
import email
import email.policy
import email.utils
import json
import os
import re
import unicodedata
from pathlib import Path

ALL_BOX = "[Gmail]/T&APw-m Postalar"  # "Tüm Postalar" in IMAP's modified UTF-7


class Refused(AssertionError):
    pass


def _fold(s):
    s = unicodedata.normalize("NFKD", str(s).lower().replace("ı", "i"))
    return "".join(c for c in s if not unicodedata.combining(c))


class FakeIMAP:
    def __init__(self, folder):
        self.dir = Path(folder)
        self.literal = None
        self.capabilities = ("IMAP4REV1", "X-GM-EXT-1") if os.environ.get("IKIZ_EPOSTA_SAHTE_GMAIL") else ("IMAP4REV1",)
        self.box = None
        try:
            self.seen = set(str(x) for x in json.loads((self.dir / "okunan.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            self.seen = set()
        try:  # {"<uid>": ["\\Flagged", "\\Answered"]}
            self.flags = {str(k): set(v) for k, v in json.loads((self.dir / "bayraklar.json").read_text(
                encoding="utf-8")).items()}
        except (OSError, ValueError):
            self.flags = {}

    def _log(self, *cmd):
        with open(self.dir / "komutlar.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps([str(c) for c in cmd], ensure_ascii=False) + "\n")

    def _msgs(self):
        out = {}
        for p in sorted(self.dir.glob("*.eml"), key=lambda p: int(p.stem)):
            out[p.stem] = p.read_bytes()
        return out

    def login(self, user, password):
        self._log("LOGIN")
        return "OK", [b"ok"]

    def list(self, *a):
        self._log("LIST")
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', f'(\\All \\HasNoChildren) "/" "{ALL_BOX}"'.encode()]

    def select(self, mailbox="INBOX", readonly=False):
        self._log("EXAMINE" if readonly else "SELECT", mailbox)
        if not readonly:
            raise Refused("klasör yazılabilir kipte (SELECT) açıldı; yalnızca EXAMINE olmalı")
        name = mailbox.strip('"')
        if name not in ("INBOX", ALL_BOX):
            return "NO", [b"no such mailbox"]
        self.box = name
        return "OK", [str(len(self._msgs())).encode()]

    def uid(self, command, *args):
        cmd = command.upper()
        self._log("UID", cmd, *args)
        if cmd in ("STORE", "COPY", "MOVE", "EXPUNGE"):
            raise Refused(f"değiştiren komut: {cmd}")
        if self.box is None:
            raise Refused("klasör seçilmeden komut")
        if cmd == "SEARCH":
            return "OK", [" ".join(self._search(list(args))).encode()]
        if cmd == "FETCH":
            uidset, items = args
            if re.search(r"BODY\[", items) and "BODY.PEEK[" not in items:
                raise Refused("BODY[ PEEK olmadan istendi (okunmamış e-posta okundu olurdu)")
            return "OK", self._fetch(uidset.split(","), items)
        raise Refused(f"beklenmeyen komut: {cmd}")

    def _search(self, args):
        lit, self.literal = self.literal, None
        if args[:2] == ["CHARSET", "UTF-8"]:
            args = args[2:]
        if lit is not None:
            args.append(lit.decode("utf-8"))
        conds, i = [], 0
        while i < len(args):
            key = str(args[i]).upper()
            if key == "ALL":
                i += 1
                continue
            val = str(args[i + 1]).strip('"')
            conds.append((key, val))
            i += 2
        out = []
        for uid, raw in self._msgs().items():
            m = email.message_from_bytes(raw, policy=email.policy.default)
            date = email.utils.parsedate_to_datetime(str(m["Date"])).date()
            body = m.get_body(preferencelist=("plain", "html"))
            text = _fold(f"{m['From']} {m['Subject']} {body.get_content() if body else ''}")
            ok = True
            for key, val in conds:
                if key == "X-GM-RAW":
                    for w in val.split():
                        if w.startswith("from:"):
                            ok &= _fold(w[5:]) in _fold(m["From"])
                        elif w.startswith("after:"):
                            ok &= date >= _d(w[6:].replace("/", "-"))
                        elif w.startswith("before:"):
                            ok &= date < _d(w[7:].replace("/", "-"))
                        elif not w.startswith("in:"):
                            ok &= _fold(w) in text
                elif key == "TEXT":
                    ok &= all(_fold(w) in text for w in val.split())
                elif key == "FROM":
                    ok &= _fold(val) in _fold(m["From"])
                elif key == "SINCE":
                    ok &= date >= email.utils.parsedate_to_datetime(val + " 00:00:00 +0000").date()
                elif key == "BEFORE":
                    ok &= date < email.utils.parsedate_to_datetime(val + " 00:00:00 +0000").date()
            if ok:
                out.append(uid)
        return out

    def _fetch(self, uids, items):
        msgs, out = self._msgs(), []
        for seq, uid in enumerate(uids, 1):
            raw = msgs.get(uid)
            if raw is None:
                continue
            fl = set(self.flags.get(uid, set())) | ({"\\Seen"} if uid in self.seen else set())
            flags = "(" + " ".join(sorted(fl)) + ")"
            if "BODY.PEEK[]" in items:
                part, label = raw, "BODY[]"
            else:
                m = re.search(r"HEADER\.FIELDS \(([^)]*)\)", items)
                want = set((m.group(1) if m else "").upper().split())
                head = raw.split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0].decode("utf-8", "replace")
                keep = [ln for ln in re.split(r"\r?\n(?![ \t])", head) if ln.split(":", 1)[0].upper() in want]
                part, label = ("\r\n".join(keep) + "\r\n\r\n").encode(), "BODY[HEADER.FIELDS]"
            meta = f"{seq} (UID {uid} FLAGS {flags} RFC822.SIZE {len(raw)} {label} {{{len(part)}}}".encode()
            out += [(meta, part), b")"]
        return out

    def logout(self):
        self._log("LOGOUT")
        return "BYE", [b"bye"]


def _d(s):
    import datetime as dt
    return dt.date.fromisoformat(s)
