"""TTS adaptoru testleri - model/venv gerekmez, sadece stdlib.

Calistir:  python -m unittest discover -s tests -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import machine_tts as tts


class TestChunkText(unittest.TestCase):

    def test_empty(self):
        self.assertEqual(tts.chunk_text(""), [])
        self.assertEqual(tts.chunk_text(None), [])

    def test_short_single(self):
        self.assertEqual(tts.chunk_text("Merhaba dunya."), ["Merhaba dunya."])

    def test_splits_sentences(self):
        text = "Birinci cumle." + " x" * 120 + ". Ikinci cumle."
        chunks = tts.chunk_text(text, limit=220)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 220 for c in chunks))

    def test_hard_split_long_token(self):
        chunks = tts.chunk_text("a" * 500, limit=100)
        self.assertTrue(all(len(c) <= 100 for c in chunks))
        self.assertEqual("".join(chunks), "a" * 500)

    def test_whitespace_normalized(self):
        self.assertEqual(tts.chunk_text("  a   b  "), ["a b"])


class TestAvailable(unittest.TestCase):

    def test_bool(self):
        self.assertIsInstance(tts.available(), bool)


if __name__ == "__main__":
    unittest.main()
