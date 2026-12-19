"""tools/tr_tokenizer_check testleri - model dosyasi gerekmez."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import tr_tokenizer_check as ttc


class TestAnalyzeVocab(unittest.TestCase):

    def test_missing_detected(self):
        r = ttc.analyze_vocab({"a": 1, "ş": 2})
        self.assertFalse(r["tr_covered"])
        self.assertIn("ğ", r["tr_missing"])
        self.assertEqual(r["vocab_size"], 2)

    def test_all_covered(self):
        vocab = {c: i for i, c in enumerate(ttc.TR_CHARS)}
        r = ttc.analyze_vocab(vocab)
        self.assertTrue(r["tr_covered"])
        self.assertEqual(r["tr_missing"], [])

    def test_empty(self):
        r = ttc.analyze_vocab({})
        self.assertFalse(r["tr_covered"])
        self.assertEqual(len(r["tr_missing"]), len(ttc.TR_CHARS))


if __name__ == "__main__":
    unittest.main()
