import tempfile
import unittest
from pathlib import Path
from unittest import mock

import machine_node as node
from memory_store import MemoryStore


class TestVectorStore(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self._d.name) / "m.db")

    def tearDown(self):
        self._d.cleanup()

    def test_vector_search_cosine(self):
        a = self.store.add("world", "t", "elma armut meyve")
        b = self.store.add("world", "t", "telefon ekran dokunmatik")
        c = self.store.add("world", "t", "bilgisayar klavye fare")
        self.store.set_embedding(a["id"], [1.0, 0.0])
        self.store.set_embedding(b["id"], [0.0, 1.0])
        self.store.set_embedding(c["id"], [0.9, 0.1])
        hits = self.store.vector_search([1.0, 0.05], limit=3)
        self.assertEqual(hits[0]["text"], "elma armut meyve")
        self.assertEqual(hits[1]["text"], "bilgisayar klavye fare")
        self.assertEqual(len(self.store.vectors_missing(10)), 0)

    def test_hybrid_search_rrf(self):
        a = self.store.add("world", "t", "kirmizi araba hizli")
        b = self.store.add("world", "t", "mavi deniz sakin")
        self.store.set_embedding(a["id"], [0.0, 1.0])
        self.store.set_embedding(b["id"], [1.0, 0.0])
        hits = self.store.search("araba", limit=2, query_vec=[1.0, 0.0])
        texts = [h["text"] for h in hits]
        self.assertIn("mavi deniz sakin", texts)  # vektör kanalı FTS dışı kaydı da getirir
        self.assertEqual(hits[0]["text"], "kirmizi araba hizli")  # iki kanalda da olan önde (RRF)

    def test_graph_neighbors_via_entity(self):
        r1 = self.store.add("self", "adb", "cihaz Redmi uzerinde calisti")
        r2 = self.store.add("self", "adb", "Redmi icin ekran goruntusu alindi")
        r3 = self.store.add("world", "web", "hava durumu yagmurlu")
        neigh = self.store.graph_neighbors([r1["id"]], limit=5)
        texts = [r["text"] for r in neigh]
        self.assertIn("Redmi icin ekran goruntusu alindi", texts)
        self.assertNotIn("hava durumu yagmurlu", texts)
        self.assertNotIn("cihaz Redmi uzerinde calisti", texts)


class TestNodeVectorWiring(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        p = mock.patch.object(node, "MEMORY_PATH", Path(self._tmp.name) / "memory.jsonl")
        p.start()
        self.addCleanup(p.stop)

    def test_memory_add_embeds_and_search_hybrid(self):
        def fake_embed(text):
            t = str(text).lower()
            return [1.0, 0.0] if "telefon" in t else [0.0, 1.0]

        with mock.patch.object(node, "embed_text", fake_embed):
            node.memory_add("world", "test", "telefon ekran parlakligi")
            node.memory_add("world", "test", "muz meyve saglikli")
            hits = node.memory_search("telefon", limit=2)
        self.assertEqual(hits[0]["text"], "telefon ekran parlakligi")

    def test_backfill_embeddings(self):
        st = node._mem_store()
        rec = st.add("world", "test", "gomme bekleyen kayit")
        self.assertEqual(len(st.vectors_missing(5)), 1)
        with mock.patch.object(node, "embed_text", lambda t: [0.5, 0.5]):
            self.assertEqual(node._backfill_embeddings(5), 1)
        self.assertEqual(st.vectors_missing(5), [])


if __name__ == "__main__":
    unittest.main()
