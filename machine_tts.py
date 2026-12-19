"""THE MACHINE - TTS adaptoru (Caramel-2, kadin ses: caramel-2-female).

Agir bagimliliklar ana ortama girmez: model `.tts\\venv` icinde calisir.
Bu modul ince bir istemcidir; `.tts` kurulu degilse sessizce devre disi kalir
(fail-safe - node user-mode telemetriyle calismaya devam eder).

Kullanim (ana python):
    from machine_tts import speak, available
    if available():
        speak("Merhaba. Sistem hazir.", play=True)

CLI:
    python machine_tts.py "Merhaba dunya" [--tone normal|happy|serious|...] [--no-play]

Model yalnizca Ingilizce konusur (Caramel-2); diger dillerde ses bozuk cikar.
Uzun metin parcalanir: model uzun cevaplarda hata yapar (bkz. caramel-2 README).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent

def tts_dir() -> Path:
    """TTS kurulum klasoru: THEMACHINE_TTS_DIR ile degistirilebilir.

    Exe (frozen) modunda ROOT paket klasorudur; gercek .tts kurulumu proje
    kokunde olabilecegi icin baslatici bu degiskeni ayarlar.
    """
    return Path(os.environ.get("THEMACHINE_TTS_DIR") or (ROOT / ".tts"))

MARKER = "###TTS "
READY_MARKER = "###TTS-READY "
DEFAULT_VOICE = "caramel-2-female"

TONES = ("normal", "thinking", "happy", "excited", "serious", "shout")


def available() -> bool:
    """TTS kurulumu tam mi? (venv + model agirliklari + port kodu)"""
    d = tts_dir()
    return (
        (d / "venv" / "Scripts" / "python.exe").exists()
        and (d / "weights" / "model.safetensors").exists()
        and (d / "caramel-2-torch" / "caramel_torch.py").exists()
    )


def chunk_text(text: str, limit: int = 220) -> list[str]:
    """Uzun metni cumle sinirlarindan kisalara boler (model uzun metinde hata yapar)."""
    text = " ".join(str(text or "").split())
    if not text:
        return []
    pieces, buf = [], ""
    for ch in text:
        buf += ch
        if ch in ".!?" and len(buf) >= limit // 2:
            pieces.append(buf.strip())
            buf = ""
    if buf.strip():
        pieces.append(buf.strip())
    out = []
    for p in pieces:
        while len(p) > limit:
            cut = p.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            out.append(p[:cut].strip())
            p = p[cut:].strip()
        if p:
            out.append(p)
    return out


class TTSWorker:
    """Kalici worker sureci: model bir kez yuklenir, satirlar JSON protokoluyle islenir.

    Test icin `python`/`script` enjekte edilebilir (varsayilan: .tts venv + bu modul).
    """

    def __init__(self, python=None, script=None, cwd=None):
        self._py = str(python or (tts_dir() / "venv" / "Scripts" / "python.exe"))
        self._script = str(script or Path(__file__).resolve())
        self._cwd = str(cwd or (tts_dir() / "caramel-2-torch"))
        self._proc = None
        self._lock = threading.Lock()

    def _start(self):
        if self._proc and self._proc.poll() is None:
            return
        self._proc = subprocess.Popen(
            [self._py, self._script, "--worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=self._cwd,
        )

    def synth(self, text: str, tone: str = "normal", timeout: float = 180.0) -> dict:
        with self._lock:
            self._start()
            assert self._proc and self._proc.stdin and self._proc.stdout
            req = json.dumps({"text": text, "tone": tone}, ensure_ascii=False)
            try:
                self._proc.stdin.write(req + "\n")
                self._proc.stdin.flush()
            except OSError as e:
                self.close()
                raise RuntimeError(f"tts worker yazilamadi: {e}")
            # readline bloklayabilir: zaman asiminda sureci oldurerek okuyu serbest birak.
            timer = threading.Timer(timeout, self._proc.kill)
            timer.start()
            try:
                while True:
                    line = self._proc.stdout.readline()
                    if not line:
                        break
                    if line.startswith(MARKER):
                        return json.loads(line[len(MARKER):])
            finally:
                timer.cancel()
            self.close()
            raise RuntimeError("tts worker yanit vermedi")

    def close(self):
        if self._proc:
            try:
                self._proc.kill()
                self._proc.wait(timeout=5)
            except Exception:
                pass
            for f in (self._proc.stdin, self._proc.stdout):
                try:
                    if f:
                        f.close()
                except Exception:
                    pass
            self._proc = None


_WORKER = TTSWorker()


def _play(wav: Path, seconds: float):
    if sys.platform != "win32":
        return
    import winsound

    winsound.PlaySound(str(wav), winsound.SND_FILENAME)
    time.sleep(0.05)
    _ = seconds


def speak(text: str, tone: str = "normal", play: bool = True) -> list[Path]:
    """Metni seslendirir; uretilen wav dosyalarini dondurur. Kurulum yoksa []."""
    if not available():
        return []
    if tone not in TONES:
        tone = "normal"
    out_dir = tts_dir() / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    wavs = []
    for i, chunk in enumerate(chunk_text(text)):
        res = _WORKER.synth(chunk, tone)
        if not res.get("ok"):
            raise RuntimeError(f"tts hata: {res.get('error', '?')}")
        wav = Path(res["wav"])
        wavs.append(wav)
        if play:
            _play(wav, float(res.get("seconds") or 0))
    return wavs


def worker_main():
    """`.tts\\venv` icinde calisir: modeli yukler, stdin'den JSON satirlari isler."""
    sys.path.insert(0, str(tts_dir() / "caramel-2-torch"))
    import torch  # noqa: F401
    from caramel_torch import CaramelEngine

    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = "bf16" if device == "cuda" else "fp32"
    engine = CaramelEngine(weights_dir=tts_dir() / "weights", device=device, dtype_name=dtype)
    out_dir = tts_dir() / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    print(READY_MARKER + json.dumps({"ok": True, "ready": True, "device": device, "dtype": dtype}), flush=True)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            out = out_dir / f"tts_{int(time.time() * 1000)}.wav"
            path, seconds, took = engine.generate(
                req["text"],
                voice=DEFAULT_VOICE,
                style=req.get("tone", "normal"),
                best_of=1,
                output=out,
            )
            print(MARKER + json.dumps({"ok": True, "wav": str(path), "seconds": seconds, "took": took}), flush=True)
        except Exception as e:  # worker olmemeli: hata istemciye doner
            print(MARKER + json.dumps({"ok": False, "error": str(e)[:300]}), flush=True)


def main():
    ap = argparse.ArgumentParser(description="MACHINE TTS (Caramel-2 female)")
    ap.add_argument("text", nargs="?", help="Seslendirilecek metin")
    ap.add_argument("--tone", default="normal", choices=TONES)
    ap.add_argument("--no-play", action="store_true", help="Sadece wav uret, calma")
    ap.add_argument("--worker", action="store_true", help="(ic kullanim) kalici worker modu")
    args = ap.parse_args()

    if args.worker:
        worker_main()
        return 0
    if not args.text:
        ap.error("metin gerekli")
    if not available():
        print("TTS kurulu degil (.tts/venv veya model agirliklari yok)", file=sys.stderr)
        return 1
    wavs = speak(args.text, tone=args.tone, play=not args.no_play)
    for w in wavs:
        print(w)
    _WORKER.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

