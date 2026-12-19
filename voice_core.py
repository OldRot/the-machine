"""THE MACHINE — ses katmani cekirdegi (sadece stdlib).

Bu modul indirme gerektirmez. faster-whisper / pywinauto gibi agir
bagimliliklar yalnizca ilgili kod yolu calisirken tembel (lazy) yuklenir;
yoksa net hata mesajiyla geri dusulur.

Sorumluluklar:
  - Turkce metin normalizasyonu ve fuzzy komut eslesmesi
  - STT guven kapisi (dusuk guven -> eylem yok, tekrar iste)
  - commands.json yukleme ve Intent/ActionPlan semalari
  - Kendi eylemlerinin PID'lerini izleme (ETW/rule gurultusunu bastirma)
  - JSONL audit logu (sqlite'a dokunmaz, kilitlenme yok)
"""
import difflib
import json
import re
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

BASE = Path(__file__).resolve().parent
COMMANDS_PATH = BASE / "commands.json"
CONFIG_PATH = BASE / "voice_config.json"
AUDIT_PATH = BASE / "data" / "voice_audit.jsonl"
AGENT_PIDS_PATH = BASE / "data" / "agent_pids.json"

_TR_MAP = str.maketrans({"İ": "i", "I": "i", "ı": "i", "Ş": "s", "Ğ": "g",
                         "Ü": "u", "Ö": "o", "Ç": "c",
                         # Kucuk harfler de katlanir: translate().lower()'dan
                         # ONCE calistigi icin yoksa "aç" -> "a" olur ve
                         # ornegin onay sozu "onayla" "{arg} aç"a eslesir.
                         "ş": "s", "ğ": "g", "ü": "u", "ö": "o", "ç": "c",
                         # Turkce duzeltme isaretleri kelimeyi bolmesin.
                         "â": "a", "î": "i", "û": "u"})


def normalize_tr(text: str) -> str:
    """Fuzzy eslesme anahtari: kucuk harf, turkce-duz ASCII, alfasayisal."""
    t = (text or "").translate(_TR_MAP).lower()
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


_ARG_SUFFIXES = (" penceresi", " penceresini", " penceresine", " uygulamasi",
                 " uygulamasini", " uygulamasina", " programi", " programini")


def normalize_arg(arg: str) -> str:
    """'cmd penceresi' gibi ifadelerden pencere/uygulama ekini atar."""
    a = str(arg or "").strip()
    changed = True
    while changed:
        changed = False
        for suf in _ARG_SUFFIXES:
            if a.endswith(suf):
                a = a[: -len(suf)].strip()
                changed = True
    return a


@dataclass
class Intent:
    phrase: str                 # eslesen komut kalibi (normalize edilmemis)
    command_id: str
    action: dict                # commands.json'daki eylem tanimi
    score: float                # fuzzy skor 0..1
    transcript: str = ""
    stt_confidence: float = 1.0
    t: float = field(default_factory=time.time)

    def to_dict(self):
        return asdict(self)


class CommandBook:
    """commands.json -> normalize edilmis kalip listesi + fuzzy arama."""

    def __init__(self, path=COMMANDS_PATH):
        self.path = Path(path)
        self.commands = []
        self._load()

    def _load(self):
        if not self.path.exists():
            self.commands = []
            return
        data = json.loads(self.path.read_text(encoding="utf-8"))
        for cmd in data.get("commands", []):
            phrases = [p for p in cmd.get("phrases", []) if p]
            if not phrases:
                continue
            self.commands.append({
                "id": cmd.get("id", ""),
                "phrases": phrases,
                "keys": [normalize_tr(p) for p in phrases],
                "action": cmd.get("action", {}),
                "destructive": bool(cmd.get("destructive", False)),
                "params": cmd.get("params", {}),
            })

    def match(self, text: str, min_score: float = 0.72):
        """En iyi fuzzy eslesmeyi don. Eslesen yoksa None."""
        key = normalize_tr(text)
        if not key:
            return None
        best = None
        for cmd in self.commands:
            for phrase, pkey in zip(cmd["phrases"], cmd["keys"]):
                literal = pkey == key
                if literal:
                    score = 1.0
                elif key in pkey or pkey in key:
                    score = 0.92
                else:
                    score = difflib.SequenceMatcher(None, key, pkey).ratio()
                # Parametreli kalip: "{arg} penceresine odaklan" gibi.
                # normalize_tr() {}'leri sildigi icin placeholder 'arg'
                # token'i olarak kalir; once onu coz, skoru somut kalip uzerinden.
                arg = None
                if " arg" in pkey or pkey.startswith("arg "):
                    cand = self._extract_arg(key, pkey)
                    if not cand:
                        # Parametreli kalip arg olmadan eslesmesin; yoksa
                        # "kapat" gibi eksik cumle arg'siz bir intent uretir.
                        continue
                    concrete = pkey.replace("arg", cand, 1)
                    score = difflib.SequenceMatcher(None, key, concrete).ratio()
                    if key == concrete:
                        score = 1.0
                    arg = cand
                    literal = False
                # Esit skorda birebir kalip, {arg} desenine tercih edilir:
                # "sesi aç" -> unmute (open-app "sesi" degil).
                if score >= min_score and (best is None or score > best["score"]
                                           or (score == best["score"] and literal
                                               and not best["literal"])):
                    best = {"cmd": cmd, "phrase": phrase, "score": score,
                            "arg": arg, "literal": literal}
        return best

    @staticmethod
    def _extract_arg(key: str, pkey: str):
        # pkey'de placeholder 'arg' token'i olarak durur (bkz. match()).
        if " arg " in pkey:
            pre, post = pkey.split(" arg ", 1)
        elif pkey.startswith("arg "):
            pre, post = "", pkey[4:]
        elif pkey.endswith(" arg"):
            pre, post = pkey[:-4], ""
        else:
            return None
        rest = key
        if pre and rest.startswith(pre):
            rest = rest[len(pre):].strip()
        elif pre:
            return None
        if post and rest.endswith(post):
            rest = rest[: -len(post)].strip()
        elif post:
            return None
        return rest or None


def gate_intent(match, transcript: str, stt_confidence: float, min_stt: float = 0.55):
    """Guven kapisi. Dusuk STT guveni veya eslesme yoksa eylem yapma.

    Donus: (Intent|None, reason)
    """
    if match is None:
        return None, "no_match"
    if stt_confidence < min_stt:
        return None, f"low_stt_confidence:{stt_confidence:.2f}<{min_stt}"
    cmd = match["cmd"]
    params = dict(cmd["action"].get("params", {}))
    params.update(cmd.get("params", {}))
    if match.get("arg"):
        params["arg"] = normalize_arg(match["arg"])
    action = dict(cmd["action"])
    action["params"] = params
    action["destructive"] = bool(cmd.get("destructive", False))
    intent = Intent(
        phrase=match["phrase"],
        command_id=cmd["id"],
        action=action,
        score=match["score"],
        transcript=transcript,
        stt_confidence=stt_confidence,
    )
    return intent, "ok"


class SelfNoiseRegistry:
    """Ajanin kendi baslattigi PID'ler. ETW/rule bastirma buradan okur."""

    def __init__(self, path=AGENT_PIDS_PATH):
        self.path = Path(path)
        self._pids = set()
        self.load()

    def load(self):
        try:
            if self.path.exists():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self._pids = set(int(p) for p in data.get("pids", []))
        except Exception:
            self._pids = set()

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps({"pids": sorted(self._pids), "t": time.time()}),
                encoding="utf-8",
            )
        except Exception:
            pass

    def register(self, pid):
        if pid and int(pid) > 0:
            self._pids.add(int(pid))
            self.save()

    def discard(self, pid):
        try:
            self._pids.discard(int(pid))
        except (TypeError, ValueError):
            return
        self.save()

    def is_mine(self, pid):
        try:
            return int(pid) in self._pids
        except Exception:
            return False

    def all(self):
        return sorted(self._pids)


class AuditWriter:
    """JSONL append-only audit. sqlite'a dokunmaz."""

    def __init__(self, path=AUDIT_PATH):
        self.path = Path(path)

    def write(self, kind: str, payload: dict):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            rec = {"t": time.time(), "kind": kind, **payload}
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass


def load_config(path=CONFIG_PATH):
    cfg = {
        "backend_stt": "auto",          # auto | fake | faster-whisper
        "backend_hands": "dry-run",     # dry-run | uia
        "whisper_model": "small",
        "whisper_device": "cuda",
        "whisper_compute": "int8_float16",
        "min_stt_confidence": 0.55,
        "min_match_score": 0.72,
        "energy_vad_threshold": 0.012,
        "node_api": "http://127.0.0.1:8798",
        "hands_api": "http://127.0.0.1:8799",
        "hands_token": "CHANGE-ME-LOCAL-TOKEN",
        "confirm_phrases": ["evet", "onayla", "eminim"],
        "destructive_ttl_s": 30,
    }
    p = Path(path)
    if p.exists():
        try:
            cfg.update(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            pass
    return cfg
