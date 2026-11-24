// ikiz's read-only WhatsApp bridge: a linked device (like WhatsApp Web) that only RECEIVES - the chat history WhatsApp
// sends when the device is linked, and every new message after - and keeps it in a local SQLite file for the local
// models (whatsapp.py reads it). It is separate from the messaging gateway's WhatsApp link (Hermes): its own login
// folder, its own linked device.
//
// Read only by construction: this file never calls sendMessage, readMessages (read receipts), sendPresenceUpdate or
// any other call that writes to WhatsApp; markOnlineOnConnect is off, so the phone keeps getting notifications.
// The only outgoing action is "logout" (stdin), which unlinks THIS device when the user presses
// "Bağlantıyı kopar ve veriyi sil".
//
// Baileys is the copy ikiz already installs, version-pinned and hash-checked (tools/hermes-wa, locks/hermes-whatsapp),
// imported by absolute path (WA_MODULES). Node's own node:sqlite writes the store (no native module).
//
// Usage: node whatsapp_kopru.mjs <data folder> <schema.sql>
// stdout: one JSON object per line: {t: "qr", qr} | {t: "bagli", kullanici} | {t: "durum", durum, neden} |
//         {t: "kaydedildi", adet, sohbet_adet} | {t: "hata", hata} | {t: "cikis", neden}
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { mkdirSync, readFileSync } from 'node:fs';
import { createInterface } from 'node:readline';
import { DatabaseSync } from 'node:sqlite';

const [, , DATA, SCHEMA] = process.argv;
const MODS = process.env.WA_MODULES;
const out = (o) => { try { process.stdout.write(JSON.stringify({ ts: Date.now(), ...o }) + '\n'); } catch {} };
if (!DATA || !SCHEMA || !MODS) { out({ t: 'hata', hata: 'kullanım: WA_MODULES=<node_modules> node whatsapp_kopru.mjs <klasör> <sema.sql>' }); process.exit(2); }

const imp = (p) => import(pathToFileURL(join(MODS, p)).href);
const B = await imp('@whiskeysockets/baileys/lib/index.js');
const { makeWASocket, useMultiFileAuthState, DisconnectReason, fetchLatestBaileysVersion } = B;
const pino = (await imp('pino/pino.js')).default;

mkdirSync(join(DATA, 'oturum'), { recursive: true });
const db = new DatabaseSync(join(DATA, 'mesajlar.db'));
db.exec('PRAGMA journal_mode=WAL;');
db.exec(readFileSync(SCHEMA, 'utf8'));
const putChat = db.prepare(`INSERT INTO sohbetler(jid, ad, grup, son_zaman) VALUES (?, ?, ?, ?)
  ON CONFLICT(jid) DO UPDATE SET ad = COALESCE(excluded.ad, sohbetler.ad),
  son_zaman = MAX(COALESCE(sohbetler.son_zaman, 0), COALESCE(excluded.son_zaman, 0))`);
const putMsg = db.prepare(`INSERT OR REPLACE INTO mesajlar(id, sohbet, gonderen, gonderen_ad, zaman, metin, benden)
  VALUES (?, ?, ?, ?, ?, ?, ?)`);
const names = new Map();

const isGroup = (jid) => String(jid || '').endsWith('@g.us');
const skip = (jid) => !jid || jid === 'status@broadcast' || jid.endsWith('@newsletter') || jid.endsWith('@broadcast');
const num = (x) => (x == null ? null : Number(typeof x === 'object' && x.low !== undefined ? x.low + x.high * 2 ** 32 : x));

function text(m) {
  if (!m) return null;
  const x = m.ephemeralMessage?.message || m.viewOnceMessage?.message || m.viewOnceMessageV2?.message
    || m.documentWithCaptionMessage?.message || m;
  if (x.conversation) return x.conversation;
  if (x.extendedTextMessage?.text) return x.extendedTextMessage.text;
  if (x.imageMessage) return '[resim]' + (x.imageMessage.caption ? ' ' + x.imageMessage.caption : '');
  if (x.videoMessage) return '[video]' + (x.videoMessage.caption ? ' ' + x.videoMessage.caption : '');
  if (x.documentMessage) return `[belge: ${x.documentMessage.fileName || 'adsız'}]` + (x.documentMessage.caption ? ' ' + x.documentMessage.caption : '');
  if (x.audioMessage) return x.audioMessage.ptt ? '[sesli mesaj]' : '[ses]';
  if (x.stickerMessage) return '[çıkartma]';
  if (x.contactMessage) return `[kişi: ${x.contactMessage.displayName || ''}]`;
  if (x.locationMessage) return '[konum]';
  if (x.pollCreationMessage || x.pollCreationMessageV3) return `[anket: ${(x.pollCreationMessage || x.pollCreationMessageV3).name || ''}]`;
  return null; // reactions, protocol messages, receipts...: nothing to keep
}

function saveMessages(list) {
  let n = 0;
  for (const msg of list || []) {
    const key = msg.key || {};
    const chat = key.remoteJid;
    if (skip(chat)) continue;
    const t = text(msg.message);
    if (t == null) continue;
    const ts = num(msg.messageTimestamp) || Math.floor(Date.now() / 1000);
    const sender = key.fromMe ? 'ben' : (key.participant || chat);
    const senderName = key.fromMe ? 'Ben' : (msg.pushName || names.get(sender) || null);
    if (msg.pushName && !key.fromMe) names.set(sender, msg.pushName);
    putChat.run(chat, isGroup(chat) ? null : (names.get(chat) || (key.fromMe ? null : msg.pushName) || null),
                isGroup(chat) ? 1 : 0, ts);
    putMsg.run(String(key.id), chat, sender, senderName, ts, t, key.fromMe ? 1 : 0);
    n++;
  }
  return n;
}

function saveChats(list) {
  for (const c of list || []) {
    if (skip(c.id)) continue;
    const name = c.name || c.subject || names.get(c.id) || null;
    if (name) names.set(c.id, name);
    putChat.run(c.id, name, isGroup(c.id) ? 1 : 0, num(c.conversationTimestamp));
  }
}

function saveContacts(list) {
  for (const c of list || []) {
    const name = c.name || c.notify || c.verifiedName;
    if (!c.id || !name) continue;
    names.set(c.id, name);
    db.prepare('UPDATE sohbetler SET ad = ? WHERE jid = ? AND (ad IS NULL OR ad = \'\')').run(name, c.id);
  }
}

let sock = null;
let stopping = false;

async function start() {
  const { state, saveCreds } = await useMultiFileAuthState(join(DATA, 'oturum'));
  let version;
  try { ({ version } = await fetchLatestBaileysVersion()); } catch { version = undefined; }
  sock = makeWASocket({
    version,
    auth: state,
    logger: pino({ level: 'silent' }),
    printQRInTerminal: false,
    browser: ['ikiz (yalnızca okuma)', 'Chrome', '120.0'],
    syncFullHistory: true,
    markOnlineOnConnect: false,
    getMessage: async () => undefined,
  });
  sock.ev.on('creds.update', saveCreds);
  sock.ev.on('connection.update', (u) => {
    if (u.qr) out({ t: 'qr', qr: u.qr });
    if (u.connection === 'open') out({ t: 'bagli', kullanici: { id: sock.user?.id || null, ad: sock.user?.name || null } });
    if (u.connection === 'close') {
      const code = u.lastDisconnect?.error?.output?.statusCode;
      if (stopping) return;
      if (code === DisconnectReason.loggedOut) {
        out({ t: 'cikis', neden: 'telefondan bağlantı kaldırıldı' });
        process.exit(3);
      }
      out({ t: 'durum', durum: 'yeniden bağlanıyor', neden: code || null });
      setTimeout(start, code === 515 ? 1000 : 5000);
    }
  });
  sock.ev.on('messaging-history.set', ({ chats, contacts, messages }) => {
    saveChats(chats);
    saveContacts(contacts);
    const n = saveMessages(messages);
    out({ t: 'kaydedildi', adet: n, sohbet_adet: (chats || []).length, gecmis: true });
  });
  sock.ev.on('messages.upsert', ({ messages }) => {
    const n = saveMessages(messages);
    if (n) out({ t: 'kaydedildi', adet: n });
  });
  sock.ev.on('chats.upsert', saveChats);
  sock.ev.on('chats.update', saveChats);
  sock.ev.on('contacts.upsert', saveContacts);
  sock.ev.on('contacts.update', saveContacts);
  sock.ev.on('groups.update', (gs) => saveChats((gs || []).map((g) => ({ id: g.id, subject: g.subject }))));
}

createInterface({ input: process.stdin }).on('line', async (line) => {
  if (line.trim() === 'logout') {  // the user's "Bağlantıyı kopar ve veriyi sil": unlink this device, then quit
    stopping = true;
    try { await sock?.logout(); } catch {}
    out({ t: 'cikis', neden: 'kullanıcı bağlantıyı kopardı' });
    try { db.close(); } catch {}
    process.exit(0);
  }
  if (line.trim() === 'dur') {
    stopping = true;
    try { sock?.end(undefined); } catch {}
    try { db.close(); } catch {}
    process.exit(0);
  }
});

start().catch((e) => { out({ t: 'hata', hata: String(e?.message || e) }); process.exit(1); });
