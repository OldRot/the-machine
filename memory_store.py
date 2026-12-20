#!/usr/bin/env python3
"""Kalıcı hafıza deposu (Faz A): SQLite + FTS5 + önem puanı + hash zinciri.

Şema: memories / memories_fts (FTS5) / entities / edges / sessions / messages / meta.
JSONL göçü eklemeli ve tekrar çalıştırılabilir (meta.migrated_jsonl_lines).
Eski memory.jsonl kayıtları silinmez; göç sonrası arşiv olarak kalır.
Getirme: FTS5/BM25 + salience + recency (Faz C'de vektör kanalı eklenecek).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import struct
import threading
import time
from pathlib import Path

# kind -> baz önem ağırlığı
_KIND_W = {"self": 0.9, "user": 0.85, "dialogue": 0.8, "world": 0.6}
_LOCK = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS memories(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  t TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL, text TEXT NOT NULL,
  trust REAL NOT NULL DEFAULT 0.7, salience REAL NOT NULL DEFAULT 0.5,
  uses INTEGER NOT NULL DEFAULT 0, last_used TEXT, consolidated INTEGER NOT NULL DEFAULT 0,
  valid INTEGER NOT NULL DEFAULT 1, embedding BLOB,
  hash TEXT NOT NULL, prev_hash TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS entities(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, type TEXT NOT NULL DEFAULT 'misc');
CREATE TABLE IF NOT EXISTS edges(
  src INTEGER NOT NULL, dst INTEGER NOT NULL, rel TEXT NOT NULL, t TEXT NOT NULL,
  weight REAL NOT NULL DEFAULT 1.0, PRIMARY KEY(src, dst, rel));
CREATE TABLE IF NOT EXISTS sessions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, started TEXT NOT NULL, ended TEXT, summary TEXT);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER, t TEXT NOT NULL,
  role TEXT NOT NULL, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS memory_entities(
  memory_id INTEGER NOT NULL, entity_id INTEGER NOT NULL,
  PRIMARY KEY(memory_id, entity_id));
CREATE TABLE IF NOT EXISTS goals(
  id INTEGER PRIMARY KEY AUTOINCREMENT, t TEXT NOT NULL, text TEXT NOT NULL,
  drive TEXT NOT NULL DEFAULT 'curiosity', detail TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'active', priority REAL NOT NULL DEFAULT 5.0,
  progress INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
  last_outcome TEXT, updated_t TEXT);
CREATE TABLE IF NOT EXISTS changes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, t TEXT NOT NULL, kind TEXT NOT NULL,
  target TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
  payload TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'proposed',
  metric_before TEXT, metric_after TEXT, note TEXT, decided_t TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
  text, kind, source, content='memories', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS mem_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, text, kind, source) VALUES(new.id, new.text, new.kind, new.source);
END;
CREATE TRIGGER IF NOT EXISTS mem_au AFTER UPDATE OF text, kind, source ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, text, kind, source)
    VALUES('delete', old.id, old.text, old.kind, old.source);
  INSERT INTO memories_fts(rowid, text, kind, source) VALUES(new.id, new.text, new.kind, new.source);
END;
CREATE TRIGGER IF NOT EXISTS mem_ad AFTER DELETE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, text, kind, source)
    VALUES('delete', old.id, old.text, old.kind, old.source);
END;
"""


def _salience(kind, trust):
    w = _KIND_W.get(str(kind), 0.5)
    return round(max(0.05, min(1.0, w * (0.5 + 0.5 * float(trust)))), 4)


def _chain_hash(prev, t, kind, source, text):
    return hashlib.sha256(f"{prev}|{t}|{kind}|{source}|{text}".encode("utf-8")).hexdigest()


def _fts_query(q):
    """Serbest metni güvenli FTS5 sorgusuna çevirir: terimler OR + önek."""
    toks = re.findall(r"[0-9a-zA-ZçÇğĞıİöÖşŞüÜ]+", str(q or ""), flags=re.UNICODE)
    toks = [t for t in toks if len(t) >= 2][:12]
    if not toks:
        return ""
    return " OR ".join(f'"{t}"*' for t in toks)


def _row(r, keys):
    return {k: r[k] for k in keys}


def _pack_vec(vec):
    n = math.sqrt(sum(float(x) * float(x) for x in vec)) or 1.0
    return struct.pack(f"<{len(vec)}f", *[float(x) / n for x in vec])


def _unpack_vec(blob):
    if not blob:
        return []
    return list(struct.unpack(f"<{len(blob) // 4}f", blob))


_CAP_SEQ = re.compile(r"\b[A-ZÇĞİÖŞÜ][a-zçğıöşü]+(?:\s+[A-ZÇĞİÖŞÜ][a-zçğıöşü]+){0,2}\b")


_MEM_KEYS = ("id", "t", "kind", "source", "text", "trust", "salience", "uses",
             "last_used", "consolidated", "valid")


class MemoryStore:
    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            con = self._connect()
            try:
                con.executescript(_SCHEMA)
                cols = [r[1] for r in con.execute("PRAGMA table_info(memories)")]
                if "consolidated" not in cols:  # eski DB'lere göç
                    con.execute("ALTER TABLE memories ADD COLUMN consolidated INTEGER NOT NULL DEFAULT 0")
                con.commit()
            finally:
                con.close()

    def _connect(self):
        con = sqlite3.connect(str(self.db_path), timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        return con

    # ---------------- göç ----------------
    def migrate_jsonl(self, jsonl_path):
        """memory.jsonl satırlarını idempotent ekler; eklenen kayıt sayısını döndürür."""
        p = Path(jsonl_path)
        if not p.exists():
            return 0
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            return 0
        added = 0
        with _LOCK:
            con = self._connect()
            try:
                row = con.execute("SELECT v FROM meta WHERE k='migrated_jsonl_lines'").fetchone()
                done = int(row[0]) if row else 0
                for line in lines[done:]:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except Exception:
                        continue
                    self._add_locked(con, r.get("kind", "world"), r.get("source", "jsonl"),
                                     str(r.get("text", ""))[:4000], float(r.get("trust", 0.7)),
                                     t=str(r.get("t", "")) or None)
                    added += 1
                con.execute("INSERT INTO meta(k,v) VALUES('migrated_jsonl_lines',?) "
                            "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(len(lines)),))
                con.commit()
            finally:
                con.close()
        return added

    # ---------------- yazma ----------------
    def _add_locked(self, con, kind, source, text, trust, t=None):
        t = t or time.strftime("%Y-%m-%d %H:%M:%S %z")
        row = con.execute("SELECT v FROM meta WHERE k='last_hash'").fetchone()
        prev = row[0] if row else ""
        h = _chain_hash(prev, t, kind, source, text)
        cur = con.execute(
            "INSERT INTO memories(t,kind,source,text,trust,salience,hash,prev_hash) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (t, str(kind), str(source), str(text)[:4000], float(trust),
             _salience(kind, trust), h, prev))
        con.execute("INSERT INTO meta(k,v) VALUES('last_hash',?) "
                    "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (h,))
        self._link_entities_locked(con, cur.lastrowid, str(text))
        return {"id": cur.lastrowid, "t": t, "kind": str(kind), "source": str(source),
                "text": str(text)[:4000], "trust": float(trust),
                "salience": _salience(kind, trust), "uses": 0, "last_used": None, "valid": 1}

    def add(self, kind, source, text, trust=0.7, t=None):
        with _LOCK:
            con = self._connect()
            try:
                rec = self._add_locked(con, kind, source, text, trust, t=t)
                con.commit()
                return rec
            finally:
                con.close()

    def _link_entities_locked(self, con, memory_id, text):
        """Metindeki varlıkları memory_entities'e bağlar (bilinen adlar + büyük harf dizileri)."""
        low = text.lower()
        linked = set()
        for eid, name in con.execute("SELECT id,name FROM entities").fetchall():
            if name and name.lower() in low:
                con.execute("INSERT OR IGNORE INTO memory_entities(memory_id,entity_id) VALUES(?,?)",
                            (memory_id, eid))
                linked.add(name.lower())
        for m in _CAP_SEQ.finditer(text):
            name = m.group(0)
            if m.start() == 0:  # cümle başı büyük harfi ayırt et
                parts = name.split()
                if len(parts) < 2:
                    continue
                name = " ".join(parts[1:])
            if name.lower() in linked or len(name) < 3:
                continue
            con.execute("INSERT INTO entities(name,type) VALUES(?, 'mention') "
                        "ON CONFLICT(name) DO NOTHING", (name,))
            row = con.execute("SELECT id FROM entities WHERE name=?", (name,)).fetchone()
            if row:
                con.execute("INSERT OR IGNORE INTO memory_entities(memory_id,entity_id) VALUES(?,?)",
                            (memory_id, row[0]))
                linked.add(name.lower())
        for tok in re.findall(r"\b[A-Za-z0-9]{6,}\b", text):  # cihaz/model kodları (harf+rakam)
            if not (any(ch.isdigit() for ch in tok) and any(ch.isalpha() for ch in tok)):
                continue
            if tok.lower() in linked:
                continue
            con.execute("INSERT INTO entities(name,type) VALUES(?, 'mention') "
                        "ON CONFLICT(name) DO NOTHING", (tok,))
            row = con.execute("SELECT id FROM entities WHERE name=?", (tok,)).fetchone()
            if row:
                con.execute("INSERT OR IGNORE INTO memory_entities(memory_id,entity_id) VALUES(?,?)",
                            (memory_id, row[0]))
                linked.add(tok.lower())

    def backfill_entity_links(self, limit=100):
        """Bağlantısı olmayan eski kayıtlara varlık bağlantılarını geriye dönük ekler."""
        with _LOCK:
            con = self._connect()
            try:
                ids = [r[0] for r in con.execute(
                    "SELECT id FROM memories m WHERE valid=1 AND NOT EXISTS "
                    "(SELECT 1 FROM memory_entities me WHERE me.memory_id=m.id) "
                    "ORDER BY id ASC LIMIT ?", (int(limit),))]
                for mid in ids:
                    t = con.execute("SELECT text FROM memories WHERE id=?", (mid,)).fetchone()
                    if t:
                        self._link_entities_locked(con, mid, t[0])
                con.commit()
                return len(ids)
            finally:
                con.close()

    def _touch_locked(self, con, ids, now):
        for mid in ids:
            con.execute("UPDATE memories SET uses=uses+1, last_used=?, "
                        "salience=MIN(1.0, salience+0.05) WHERE id=?", (now, mid))

    # ---------------- okuma / getirme ----------------
    def recent(self, n=12):
        con = self._connect()
        try:
            rows = con.execute(
                f"SELECT {','.join(_MEM_KEYS)} FROM memories WHERE valid=1 "
                "ORDER BY id DESC LIMIT ?", (int(n),)).fetchall()
            return [_row(r, _MEM_KEYS) for r in reversed(rows)]
        finally:
            con.close()

    def count(self):
        con = self._connect()
        try:
            return con.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        finally:
            con.close()

    # ---------------- vektör kanalı (Faz C) ----------------
    def set_embedding(self, memory_id, vec):
        if not vec:
            return False
        with _LOCK:
            con = self._connect()
            try:
                con.execute("UPDATE memories SET embedding=? WHERE id=?",
                            (_pack_vec(vec), int(memory_id)))
                con.commit()
                return True
            finally:
                con.close()

    def vectors_missing(self, limit=25):
        con = self._connect()
        try:
            rows = con.execute(
                f"SELECT {','.join(_MEM_KEYS)} FROM memories WHERE valid=1 "
                "AND embedding IS NULL ORDER BY id ASC LIMIT ?", (int(limit),)).fetchall()
            return [_row(r, _MEM_KEYS) for r in rows]
        finally:
            con.close()

    def vector_search(self, query_vec, limit=10):
        """Kosinüs benzerliğiyle en yakın kayıtlar (normalize saklanır; sorgu da normalize)."""
        if not query_vec:
            return []
        n = math.sqrt(sum(float(x) * float(x) for x in query_vec)) or 1.0
        q = [float(x) / n for x in query_vec]
        con = self._connect()
        try:
            rows = con.execute(
                f"SELECT {','.join(_MEM_KEYS)}, embedding FROM memories "
                "WHERE valid=1 AND embedding IS NOT NULL").fetchall()
        finally:
            con.close()
        scored = []
        for r in rows:
            v = _unpack_vec(r["embedding"])
            if len(v) != len(q):
                continue
            cos = sum(a * b for a, b in zip(q, v))
            scored.append((cos, _row(r, _MEM_KEYS)))
        scored.sort(key=lambda x: -x[0])
        return [rec for _, rec in scored[:int(limit)]]

    def graph_neighbors(self, memory_ids, limit=5):
        """Aynı varlığa bağlı komşu anılar (çok adımlı hatırlama için 1 adım genişleme)."""
        ids = [int(i) for i in (memory_ids or [])]
        if not ids:
            return []
        ph = ",".join("?" * len(ids))
        con = self._connect()
        try:
            rows = con.execute(
                f"SELECT DISTINCT {','.join('m.' + k for k in _MEM_KEYS)} FROM memories m "
                "JOIN memory_entities me2 ON me2.memory_id=m.id "
                "JOIN memory_entities me1 ON me1.entity_id=me2.entity_id "
                f"WHERE me1.memory_id IN ({ph}) AND m.valid=1 AND m.id NOT IN ({ph}) "
                "ORDER BY m.salience DESC, m.id DESC LIMIT ?",
                (*ids, *ids, int(limit))).fetchall()
            return [_row(r, _MEM_KEYS) for r in rows]
        finally:
            con.close()

    def search(self, query, limit=10, touch=True, query_vec=None):
        """FTS5/BM25 + salience + recency; query_vec varsa vektör kanalı RRF ile birleşir."""
        q = _fts_query(query)
        recs = []
        if q:
            con = self._connect()
            try:
                try:
                    rows = con.execute(
                        "SELECT m.id,m.t,m.kind,m.source,m.text,m.trust,m.salience,m.uses,"
                        "m.last_used,m.consolidated,m.valid, bm25(memories_fts) AS rnk "
                        "FROM memories_fts JOIN memories m ON m.id=memories_fts.rowid "
                        "WHERE memories_fts MATCH ? AND m.valid=1 ORDER BY rnk ASC LIMIT ?",
                        (q, int(limit) * 3)).fetchall()
                except sqlite3.Error:
                    rows = []
                now = time.time()
                scored = []
                for r in rows:
                    rel = 1.0 / (1.0 + abs(r["rnk"]))
                    try:
                        rt = time.strptime(r["t"][:19], "%Y-%m-%d %H:%M:%S")
                        age_d = max(0.0, (now - time.mktime(rt)) / 86400.0)
                    except Exception:
                        age_d = 30.0
                    recency = 1.0 / (1.0 + age_d / 30.0)
                    score = 0.6 * rel + 0.3 * float(r["salience"]) + 0.1 * recency
                    scored.append((score, _row(r, _MEM_KEYS)))
                scored.sort(key=lambda x: -x[0])
                recs = [r for _, r in scored[:int(limit)]]
                if query_vec:  # vektör kanalıyla RRF birleştirme (Faz C)
                    try:
                        by_id = {r["id"]: r for _, r in scored}
                        rank_score = {}
                        for rank, (_, r) in enumerate(scored):
                            rank_score[r["id"]] = rank_score.get(r["id"], 0.0) + 1.0 / (60 + rank)
                        for rank, r in enumerate(self.vector_search(query_vec, int(limit) * 3)):
                            by_id.setdefault(r["id"], r)
                            rank_score[r["id"]] = rank_score.get(r["id"], 0.0) + 1.0 / (60 + rank)
                        merged = sorted(by_id.values(),
                                        key=lambda r: -(rank_score.get(r["id"], 0.0)
                                                      * (1.0 + float(r["salience"]))))
                        if merged:
                            recs = merged[:int(limit)]
                    except Exception:
                        pass
                if touch and recs:
                    self._touch_locked(con, [r["id"] for r in recs],
                                       time.strftime("%Y-%m-%d %H:%M:%S %z"))
                    con.commit()
                    for r in recs:
                        r["uses"] = int(r["uses"]) + 1
                        r["salience"] = round(min(1.0, float(r["salience"]) + 0.05), 4)
            finally:
                con.close()
        if not recs:
            recs = self.recent(int(limit))
        return recs

    def verify_chain(self):
        """Hash zinciri bütünlüğü: (ok, kontrol_edilen_sayı)."""
        con = self._connect()
        try:
            prev = ""
            n = 0
            for r in con.execute("SELECT t,kind,source,text,hash,prev_hash FROM memories ORDER BY id"):
                if r["prev_hash"] != prev or r["hash"] != _chain_hash(prev, r["t"], r["kind"], r["source"], r["text"]):
                    return False, n
                prev = r["hash"]
                n += 1
            return True, n
        finally:
            con.close()

    # ---------------- varlık grafiği ----------------
    def entity_add(self, name, type="misc"):
        with _LOCK:
            con = self._connect()
            try:
                con.execute("INSERT INTO entities(name,type) VALUES(?,?) "
                            "ON CONFLICT(name) DO NOTHING", (str(name), str(type)))
                con.commit()
                r = con.execute("SELECT id FROM entities WHERE name=?", (str(name),)).fetchone()
                return r[0] if r else None
            finally:
                con.close()

    def entity_link(self, src_name, rel, dst_name, t=None, weight=1.0):
        s = self.entity_add(src_name)
        d = self.entity_add(dst_name)
        if s is None or d is None:
            return False
        with _LOCK:
            con = self._connect()
            try:
                con.execute("INSERT INTO edges(src,dst,rel,t,weight) VALUES(?,?,?,?,?) "
                            "ON CONFLICT(src,dst,rel) DO UPDATE SET weight=excluded.weight",
                            (s, d, str(rel), t or time.strftime("%Y-%m-%d %H:%M:%S %z"), float(weight)))
                con.commit()
                return True
            finally:
                con.close()

    # ---------------- sohbet kalıcılığı ----------------
    def start_session(self):
        with _LOCK:
            con = self._connect()
            try:
                cur = con.execute("INSERT INTO sessions(started) VALUES(?)",
                                  (time.strftime("%Y-%m-%d %H:%M:%S %z"),))
                con.commit()
                return cur.lastrowid
            finally:
                con.close()

    def add_message(self, session_id, role, text, t=None):
        with _LOCK:
            con = self._connect()
            try:
                cur = con.execute("INSERT INTO messages(session_id,t,role,text) VALUES(?,?,?,?)",
                                  (session_id, t or time.strftime("%Y-%m-%d %H:%M:%S %z"),
                                   str(role), str(text)))
                con.commit()
                return cur.lastrowid
            finally:
                con.close()

    # ---------------- özetleme (Faz B) ----------------
    def unconsolidated(self, limit=20):
        """Henüz özetlenmemiş en eski ham kayıtlar (summary kayıtları hariç)."""
        con = self._connect()
        try:
            rows = con.execute(
                f"SELECT {','.join(_MEM_KEYS)} FROM memories WHERE valid=1 "
                "AND consolidated=0 AND kind!='summary' ORDER BY id ASC LIMIT ?",
                (int(limit),)).fetchall()
            return [_row(r, _MEM_KEYS) for r in rows]
        finally:
            con.close()

    def mark_consolidated(self, ids):
        if not ids:
            return
        with _LOCK:
            con = self._connect()
            try:
                con.executemany("UPDATE memories SET consolidated=1 WHERE id=?",
                                [(int(i),) for i in ids])
                con.commit()
            finally:
                con.close()

    def recent_by_kind(self, kind, n=3):
        con = self._connect()
        try:
            rows = con.execute(
                f"SELECT {','.join(_MEM_KEYS)} FROM memories WHERE valid=1 AND kind=? "
                "ORDER BY id DESC LIMIT ?", (str(kind), int(n))).fetchall()
            return [_row(r, _MEM_KEYS) for r in reversed(rows)]
        finally:
            con.close()

    def messages_unsummarized(self, keep_last=8, limit=40):
        """Özetlenmemiş ve canlı bağlamın (son keep_last mesaj) dışında kalan mesajlar."""
        con = self._connect()
        try:
            row = con.execute("SELECT v FROM meta WHERE k='summarized_msg_id'").fetchone()
            done = int(row[0]) if row else 0
            thr = con.execute("SELECT id FROM messages ORDER BY id DESC LIMIT 1 OFFSET ?",
                              (max(0, int(keep_last) - 1),)).fetchone()
            if thr is None:
                return []
            rows = con.execute(
                "SELECT id,session_id,t,role,text FROM messages "
                "WHERE id>? AND id<? ORDER BY id ASC LIMIT ?",
                (done, thr[0], int(limit))).fetchall()
            return [dict(r) for r in rows]
        finally:
            con.close()

    def mark_messages_summarized(self, upto_id):
        with _LOCK:
            con = self._connect()
            try:
                con.execute("INSERT INTO meta(k,v) VALUES('summarized_msg_id',?) "
                            "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(int(upto_id)),))
                con.commit()
            finally:
                con.close()

    # ---------------- kendini geliştirme kayıtları (Faz D) ----------------
    _CH_KEYS = ("id", "t", "kind", "target", "description", "payload", "status",
                "metric_before", "metric_after", "note", "decided_t")

    def add_change(self, kind, target, description, payload):
        with _LOCK:
            con = self._connect()
            try:
                cur = con.execute(
                    "INSERT INTO changes(t,kind,target,description,payload) VALUES(?,?,?,?,?)",
                    (time.strftime("%Y-%m-%d %H:%M:%S %z"), str(kind), str(target),
                     str(description), str(payload)))
                con.commit()
                return self.get_change(cur.lastrowid)
            finally:
                con.close()

    def get_change(self, change_id):
        con = self._connect()
        try:
            r = con.execute(f"SELECT {','.join(self._CH_KEYS)} FROM changes WHERE id=?",
                            (int(change_id),)).fetchone()
            return _row(r, self._CH_KEYS) if r else None
        finally:
            con.close()

    def list_changes(self, limit=20, status=None):
        con = self._connect()
        try:
            if status:
                rows = con.execute(
                    f"SELECT {','.join(self._CH_KEYS)} FROM changes WHERE status=? "
                    "ORDER BY id DESC LIMIT ?", (str(status), int(limit))).fetchall()
            else:
                rows = con.execute(
                    f"SELECT {','.join(self._CH_KEYS)} FROM changes ORDER BY id DESC LIMIT ?",
                    (int(limit),)).fetchall()
            return [_row(r, self._CH_KEYS) for r in rows]
        finally:
            con.close()

    def set_change(self, change_id, status, metric_before=None, metric_after=None, note=None):
        with _LOCK:
            con = self._connect()
            try:
                con.execute(
                    "UPDATE changes SET status=?, metric_before=COALESCE(?,metric_before), "
                    "metric_after=COALESCE(?,metric_after), note=COALESCE(?,note), "
                    "decided_t=? WHERE id=?",
                    (str(status), metric_before, metric_after, note,
                     time.strftime("%Y-%m-%d %H:%M:%S %z"), int(change_id)))
                con.commit()
                return self.get_change(change_id)
            finally:
                con.close()

    # ---------------- hedefler / çalışma alanı (Faz E) ----------------
    _GOAL_KEYS = ("id", "t", "text", "drive", "detail", "status", "priority",
                  "progress", "attempts", "last_outcome", "updated_t")

    def _now(self):
        return time.strftime("%Y-%m-%d %H:%M:%S %z")

    def add_goal(self, text, drive="curiosity", priority=5.0, detail=""):
        with _LOCK:
            con = self._connect()
            try:
                now = self._now()
                cur = con.execute(
                    "INSERT INTO goals(t,text,drive,detail,priority,updated_t) VALUES(?,?,?,?,?,?)",
                    (now, str(text)[:300], str(drive), str(detail)[:1000], float(priority), now))
                con.commit()
                return self.get_goal(cur.lastrowid)
            finally:
                con.close()

    def get_goal(self, goal_id):
        con = self._connect()
        try:
            r = con.execute(f"SELECT {','.join(self._GOAL_KEYS)} FROM goals WHERE id=?",
                            (int(goal_id),)).fetchone()
            return _row(r, self._GOAL_KEYS) if r else None
        finally:
            con.close()

    def active_goals(self, limit=5):
        con = self._connect()
        try:
            rows = con.execute(
                f"SELECT {','.join(self._GOAL_KEYS)} FROM goals WHERE status='active' "
                "ORDER BY priority DESC, updated_t ASC LIMIT ?", (int(limit),)).fetchall()
            return [_row(r, self._GOAL_KEYS) for r in rows]
        finally:
            con.close()

    def update_goal(self, goal_id, status=None, progress=None, attempts=None,
                    last_outcome=None, priority=None):
        with _LOCK:
            con = self._connect()
            try:
                con.execute(
                    "UPDATE goals SET status=COALESCE(?,status), progress=COALESCE(?,progress), "
                    "attempts=COALESCE(?,attempts), last_outcome=COALESCE(?,last_outcome), "
                    "priority=COALESCE(?,priority), updated_t=? WHERE id=?",
                    (status, progress, attempts, last_outcome, priority, self._now(), int(goal_id)))
                con.commit()
                return self.get_goal(goal_id)
            finally:
                con.close()

    def set_session_summary(self, session_id, summary):
        if session_id is None or not summary:
            return
        with _LOCK:
            con = self._connect()
            try:
                con.execute("UPDATE sessions SET summary=COALESCE(summary||char(10),'')||? WHERE id=?",
                            (str(summary), int(session_id)))
                con.commit()
            finally:
                con.close()

    def recent_messages(self, n=8):
        con = self._connect()
        try:
            rows = con.execute("SELECT role,text FROM messages ORDER BY id DESC LIMIT ?",
                               (int(n),)).fetchall()
            return [(r["role"], r["text"]) for r in reversed(rows)]
        finally:
            con.close()

