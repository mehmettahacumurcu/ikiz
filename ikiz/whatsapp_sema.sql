-- The local WhatsApp store (mesajlar.db) the read-only bridge (whatsapp_kopru.mjs) writes and whatsapp.py reads.
CREATE TABLE IF NOT EXISTS sohbetler (
  jid TEXT PRIMARY KEY,          -- 905321234567@s.whatsapp.net, 1203...@g.us
  ad TEXT,                       -- contact / group name as WhatsApp gives it
  grup INTEGER DEFAULT 0,
  son_zaman INTEGER              -- unix seconds of the newest message
);
CREATE TABLE IF NOT EXISTS mesajlar (
  id TEXT NOT NULL,
  sohbet TEXT NOT NULL,          -- sohbetler.jid
  gonderen TEXT,                 -- sender jid ("ben" for the user's own messages)
  gonderen_ad TEXT,
  zaman INTEGER,                 -- unix seconds
  metin TEXT,                    -- text, caption, or "[resim]" / "[belge: ad]"...
  benden INTEGER DEFAULT 0,
  PRIMARY KEY (sohbet, id)
);
CREATE INDEX IF NOT EXISTS mesajlar_zaman ON mesajlar(sohbet, zaman);
