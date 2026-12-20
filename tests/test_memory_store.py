import datetime as dt
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from memory_store import MemoryStore


class TestMemoryStore(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.dir = Path(self._d.name)
        self.store = MemoryStore(self.dir / "m.db")

    def tearDown(self):
        self._d.cleanup()

    def test_add_recent_order(self):
        self.store.add("world", "test", "bir kayıt")
        self.store.add("self", "curiosity", "ikinci kayıt")
        recs = self.store.recent(10)
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[0]["text"], "bir kayıt")
        self.assertEqual(recs[0]["kind"], "world")

    def test_text_cap_4000(self):
        rec = self.store.add("world", "t", "x" * 5000)
        self.assertEqual(len(rec["text"]), 4000)
        self.assertEqual(len(self.store.recent(1)[0]["text"]), 4000)

    def test_search_fts_and_reinforce(self):
        self.store.add("self", "adb", "telefon modeli Redmi")
        self.store.add("world", "web", "hava durumu yagmurlu")
        hits = self.store.search("telefon", limit=5)
        self.assertEqual(hits[0]["text"], "telefon modeli Redmi")
        self.assertEqual(hits[0]["uses"], 1)  # erişim pekiştirildi

    def test_search_fallback_recent(self):
        self.store.add("world", "test", "sadece bu var")
        hits = self.store.search("alakasizkelime", limit=5)
        self.assertEqual(len(hits), 1)

    def test_hash_chain(self):
        self.store.add("world", "a", "bir")
        self.store.add("world", "b", "iki")
        ok, n = self.store.verify_chain()
        self.assertTrue(ok)
        self.assertEqual(n, 2)

    def test_migrate_jsonl_idempotent(self):
        jl = self.dir / "memory.jsonl"
        jl.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in (
            {"t": "2026-01-01 10:00:00 +0300", "kind": "self", "source": "eski", "text": "bir", "trust": 0.9},
            {"t": "2026-01-02 10:00:00 +0300", "kind": "world", "source": "eski", "text": "iki", "trust": 0.5},
        )) + "\n", encoding="utf-8")
        self.assertEqual(self.store.migrate_jsonl(jl), 2)
        self.assertEqual(self.store.migrate_jsonl(jl), 0)
        self.assertEqual(self.store.count(), 2)

    def test_entities_edges(self):
        self.assertIsNotNone(self.store.entity_add("telefon"))
        self.assertTrue(self.store.entity_link("telefon", "bagli", "adb"))

    def test_consolidated_flags(self):
        a = self.store.add("world", "t", "birinci ham")
        self.store.add("world", "t", "ikinci ham")
        self.store.add("summary", "dream-loop", "ozet satiri")
        pending = self.store.unconsolidated(10)
        self.assertEqual([r["text"] for r in pending], ["birinci ham", "ikinci ham"])
        self.store.mark_consolidated([a["id"]])
        self.assertEqual(len(self.store.unconsolidated(10)), 1)
        self.assertEqual(self.store.recent_by_kind("summary", 3)[0]["text"], "ozet satiri")

    def test_messages_unsummarized_window(self):
        sid = self.store.start_session()
        for i in range(10):
            self.store.add_message(sid, "user", f"m{i}")
        old = self.store.messages_unsummarized(keep_last=8, limit=40)
        self.assertEqual(len(old), 2)  # son 8 canlı bağlamda kalır
        self.store.mark_messages_summarized(old[-1]["id"])
        self.assertEqual(self.store.messages_unsummarized(keep_last=8), [])
        self.store.set_session_summary(sid, "ozet metni")
        con = self.store._connect()
        try:
            r = con.execute("SELECT summary FROM sessions WHERE id=?", (sid,)).fetchone()
            self.assertEqual(r[0], "ozet metni")
        finally:
            con.close()

    def test_milestone_snapshot(self):
        g = self.store.add_goal("tamamlanacak is", priority=5)
        self.store.update_goal(g["id"], status="completed")
        self.store.add_skill("beceri ornegi", [{"type": "note", "action": "x"}])
        ch = self.store.add_change("personality", "personality.json", "neden", "{}")
        self.store.set_change(ch["id"], "accepted")
        p = self.store.add_prediction(None, "note", "a", "e", 0.8)
        self.store.resolve_prediction(p, True, "ok")
        snap = self.store.milestone_snapshot()
        self.assertEqual(snap["goals_completed"]["count"], 1)
        self.assertEqual(snap["skills"]["count"], 1)
        self.assertEqual(snap["changes_accepted"]["count"], 1)
        self.assertEqual(snap["predictions"]["fulfilled"], 1)
        self.assertEqual(snap["skills"]["latest"]["name"], "beceri ornegi")

    def test_messages_persist(self):
        sid = self.store.start_session()
        self.store.add_message(sid, "user", "merhaba")
        self.store.add_message(sid, "assistant", "selam")
        self.assertEqual(self.store.recent_messages(4),
                         [("user", "merhaba"), ("assistant", "selam")])


class TestGoalCooldown(unittest.TestCase):
    """Anti-thrashing: goals column migration + cooldown filtering."""

    def test_migration_adds_stall_columns(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "old.db"
            con = sqlite3.connect(str(p))
            con.execute("""CREATE TABLE goals(
                id INTEGER PRIMARY KEY AUTOINCREMENT, t TEXT NOT NULL, text TEXT NOT NULL,
                drive TEXT NOT NULL DEFAULT 'curiosity', detail TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active', priority REAL NOT NULL DEFAULT 5.0,
                progress INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
                last_outcome TEXT, updated_t TEXT, parent_id INTEGER)""")
            con.execute("INSERT INTO goals(t,text) VALUES('x','eski hedef')")
            con.commit()
            con.close()
            st = MemoryStore(p)  # migration on open
            g = st.get_goal(1)
            self.assertEqual(g["stalls"], 0)
            self.assertIsNone(g["cooldown_until"])

    def test_active_goals_skips_cooldown(self):
        with tempfile.TemporaryDirectory() as d:
            st = MemoryStore(Path(d) / "m.db")
            g1 = st.add_goal("soguyacak", priority=9)
            g2 = st.add_goal("secilecek", priority=8)
            future = (dt.datetime.now().astimezone() + dt.timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S %z")
            st.update_goal(g1["id"], cooldown_until=future, stalls=3)
            ids = [x["id"] for x in st.active_goals(5)]
            self.assertNotIn(g1["id"], ids)   # cooldown'daki secime alinmaz
            self.assertIn(g2["id"], ids)
            st.update_goal(g2["id"], stalls=2)
            self.assertEqual(st.get_goal(g2["id"])["stalls"], 2)


if __name__ == "__main__":
    unittest.main()
