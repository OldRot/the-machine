"""Türkçe tokenizer kapsama analizi (Caramel-2 / docs/CARAMEL-2-TR.md).

Kullanım:
    python tools/tr_tokenizer_check.py
    python tools/tr_tokenizer_check.py --tokenizer .tts\\weights\\tokenizer.json

tokenizer.json yoksa (model indirilmemiş) bilgi verip 1 ile çıkar.
Çıktı JSON'dur: sözlük boyutu, Türkçe karakterlerin tek token olarak kapsanması,
byte_fallback bayrağı.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TOKENIZER = ROOT / ".tts" / "weights" / "tokenizer.json"

TR_CHARS = "şğıİçöüŞĞÇÖÜâîû"


def analyze_vocab(vocab: dict) -> dict:
    """Türkçe karakterlerin sözlükte tek token olarak bulunup bulunmadığını ölçer."""
    missing = [c for c in TR_CHARS if c not in vocab]
    return {
        "vocab_size": len(vocab),
        "tr_chars": len(TR_CHARS),
        "tr_missing": missing,
        "tr_covered": not missing,
    }


def analyze_tokenizer(path: Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    model = data.get("model") or {}
    result = analyze_vocab(model.get("vocab") or {})
    result["byte_fallback"] = bool(model.get("byte_fallback"))
    result["tokenizer"] = str(path)
    return result


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Türkçe tokenizer kapsama analizi")
    ap.add_argument("--tokenizer", type=Path, default=DEFAULT_TOKENIZER)
    args = ap.parse_args(argv)

    if not args.tokenizer.exists():
        print(f"tokenizer.json yok: {args.tokenizer}", file=sys.stderr)
        print("Önce model ağırlıklarını indir (bkz. k1/README veya caramel-2 kurulumu).", file=sys.stderr)
        return 1
    print(json.dumps(analyze_tokenizer(args.tokenizer), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
