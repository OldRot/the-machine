"""THE MACHINE — voice katmani (ayri surec, NORMAL oncelikte calismali).

Zincir: mikrofon -> wake word -> VAD -> STT -> guven kapisi -> hands API.
Indirme gerekmez: faster-whisper / sounddevice / openwakeword kurulu
degilse `--demo` modu metin girisiyle ucundan uca calisir (test icin).

Kullanim:
    python machine_voice.py --demo          # metin yaz, intent uretilsin
    python machine_voice.py                 # gercek mikrofon zinciri (opsiyonel bagimliliklar)
"""
import argparse
import json
import math
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from voice_core import (AuditWriter, CommandBook, gate_intent, load_config,  # noqa: E402
                        normalize_tr)

CONFIG = load_config()
AUDIT = AuditWriter()
BOOK = CommandBook()


def chat_turn(text):
    """Sohbet turu: node /api/chat (Turkce yanit; TTS Ingilizce seslendirir).

    wait=True: node yaniti TTS bitene kadar bekletir; boylece donusumuzde
    mikrofon tamponu guvenle temizlenir (yanki korumasi).
    """
    body = json.dumps({"text": text, "speak": True, "wait": True}).encode()
    req = urllib.request.Request(
        CONFIG["node_api"] + "/api/chat", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read())


def print_chat(text):
    try:
        res = chat_turn(text)
    except Exception as e:
        print(f"[voice] sohbet yaniti alinamadi ({e})", flush=True)
        return
    if res.get("ok"):
        print(f"[voice] MACHINE> {res.get('answer','')}", flush=True)
    else:
        print(f"[voice] sohbet hatasi: {res.get('error','?')}", flush=True)


# ------------------------------------------------------------------ STT
class FakeSTT:
    """Test/demo: transkripti dogrudan alir, guven hep yuksek."""

    name = "fake"

    def transcribe_text(self, text):
        return text.strip(), 0.99


def stt_confidence(segments):
    """Whisper segmentlerinin avg_logprob'undan 0..1 guven uret.

    avg_logprob her zaman <= 0'dir; exp() token basina geometrik ortalama
    olasiligi verir. Eski 0.5 + logprob/2 formulu hicbir zaman 0.5'i gecemez
    ve varsayilan min_stt_confidence=0.55 kapisindan asla gecmezdi.
    """
    if not segments:
        return 0.0
    mean_lp = sum(float(s.avg_logprob) for s in segments) / len(segments)
    return max(0.0, min(1.0, math.exp(mean_lp)))


class FasterWhisperSTT:
    """Tembel yukleme. Kurulum icin bkz. docs/VOICE-INFRA.md (simdi indirme yok)."""

    name = "faster-whisper"

    def __init__(self):
        from faster_whisper import WhisperModel  # noqa: F401

        self._model_cls = WhisperModel
        self._model = None

    def _load(self):
        if self._model is None:
            self._model = self._model_cls(
                CONFIG.get("whisper_model", "large-v3-turbo"),
                device=CONFIG.get("whisper_device", "cuda"),
                compute_type=CONFIG.get("whisper_compute", "int8_float16"),
            )

    def transcribe_audio(self, samples, sample_rate=16000):
        """samples: float32 numpy dizi (sounddevice yolunda)."""
        self._load()
        segments, info = self._model.transcribe(
            samples, language="tr", vad_filter=True,
            initial_prompt="THE MACHINE, sesli komutlar: pencere, uygulama, kapat, aç, kilitle.",
        )
        segs = list(segments)
        text = " ".join(s.text.strip() for s in segs).strip()
        return text, stt_confidence(segs)


def make_stt():
    if CONFIG.get("backend_stt") == "fake":
        return FakeSTT()
    try:
        return FasterWhisperSTT()
    except Exception as e:
        print(f"[voice] faster-whisper yok ({e}); FakeSTT'ye dustu (--demo ayni yol)", flush=True)
        return FakeSTT()


# ------------------------------------------------------------------ pipeline
class VoicePipeline:
    """Metin -> intent -> hands API. Testler bunu dogrudan kullanir."""

    def __init__(self, book=None, config=None):
        self.book = book or BOOK
        self.config = config or CONFIG

    def process_text(self, text, stt_confidence=0.99):
        match = self.book.match(text, min_score=self.config.get("min_match_score", 0.72))
        intent, reason = gate_intent(
            match, text, stt_confidence,
            min_stt=self.config.get("min_stt_confidence", 0.55))
        if intent is None:
            AUDIT.write("rejected", {"transcript": text, "reason": reason,
                                     "stt_confidence": stt_confidence})
            print(f"[voice] RED ({reason}): {text!r}", flush=True)
            return None
        return intent

    def send_to_hands(self, intent):
        body = json.dumps({"intent": intent.to_dict(),
                           "transcript": intent.transcript}).encode()
        req = urllib.request.Request(
            self.config["hands_api"] + "/intent", data=body,
            headers={"Content-Type": "application/json",
                     "X-Machine-Token": self.config.get("hands_token", "")},
            method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())

    def confirm_pending(self, text):
        """Onay sozu ise hands'e ilet (bekleyen destructive intent calisir).

        Onay sozu DEGILSE None doner; boylece cagiran taraf normal komut
        yoluna devam eder. CommandBook "evet/onayla"yi komut olarak bilmedigi
        icin bu yol olmadan onay akisi uctan uca hic calismiyordu.
        """
        phrases = {normalize_tr(p) for p in self.config.get("confirm_phrases", [])}
        key = normalize_tr(text)
        if not key or key not in phrases:
            return None
        body = json.dumps({"transcript": text}).encode()
        req = urllib.request.Request(
            self.config["hands_api"] + "/intent", data=body,
            headers={"Content-Type": "application/json",
                     "X-Machine-Token": self.config.get("hands_token", "")},
            method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())


def demo_loop(pipe: VoicePipeline, chat=False):
    print("[voice] DEMO modu: komut yaz (orn. 'chrome penceresine odaklan'), "
          "cikmak icin bos satir + Ctrl+C", flush=True)
    print("[voice] eller ayri surecte calismiyorsa intent sadece audit'e duser", flush=True)
    try:
        while True:
            try:
                line = input("komut> ").strip()
            except EOFError:
                break
            if not line:
                continue
            try:
                confirm = pipe.confirm_pending(line)
            except Exception as e:
                print(f"[voice] hands'a ulasilamadi ({e}); onay iletilmedi", flush=True)
                continue
            if confirm is not None:
                print(f"[voice] onay yaniti: {confirm}", flush=True)
                continue
            intent = pipe.process_text(line)
            if intent is None:
                if chat:
                    print_chat(line)
                continue
            print(f"[voice] intent: {intent.command_id} score={intent.score:.2f} "
                  f"action={intent.action}", flush=True)
            try:
                res = pipe.send_to_hands(intent)
                print(f"[voice] hands yaniti: {res}", flush=True)
            except Exception as e:
                print(f"[voice] hands'a ulasilamadi ({e}); intent audit'te", flush=True)
                AUDIT.write("intent_undelivered", intent.to_dict())
    except KeyboardInterrupt:
        print("\n[voice] cikis", flush=True)


def _energy_vad(samples, threshold=None):
    """Basit enerji VAD (indirimsiz). samples: float32 numpy."""
    import numpy as np

    if samples is None or len(samples) == 0:
        return False
    if threshold is None:
        threshold = float(CONFIG.get("energy_vad_threshold", 0.012))
    rms = float(np.sqrt(np.mean(np.square(samples.astype(np.float32)))))
    return rms >= threshold


class SileroVAD:
    """Silero VAD ONNX - model dosyasi yerelde varsa kullanir, yoksa None.

    Modeli indirmiyoruz. Dosya yolu: data/silero_vad.onnx veya config silero_vad_path.
    """

    def __init__(self, model_path: str):
        import onnxruntime as ort
        import numpy as np

        self.ort = ort
        self.np = np
        self.sess = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
        self.reset()

    def reset(self):
        self._h = self.np.zeros((2, 1, 64), dtype=self.np.float32)
        self._c = self.np.zeros((2, 1, 64), dtype=self.np.float32)

    def is_speech(self, chunk_f32, sr=16000, threshold=0.45):
        # chunk 512 sample (32ms @16k) bekler; farkliysa pad/trim.
        n = 512 if sr == 16000 else 256
        x = chunk_f32.astype(self.np.float32).flatten()
        if len(x) < n:
            x = self.np.pad(x, (0, n - len(x)))
        elif len(x) > n:
            x = x[:n]
        inp = {"input": x.reshape(1, -1),
               "h": self._h, "c": self._c,
               "sr": self.np.array(sr, dtype=self.np.int64)}
        out, self._h, self._c = self.sess.run(None, inp)
        prob = float(out.flatten()[0])
        return prob >= threshold, prob


def make_vad():
    path = CONFIG.get("silero_vad_path") or str(Path(__file__).resolve().parent / "data" / "silero_vad.onnx")
    if Path(path).exists():
        try:
            vad = SileroVAD(path)
            print(f"[voice] Silero VAD ONNX yuklendi: {path}", flush=True)
            return ("silero", vad)
        except Exception as e:
            print(f"[voice] Silero VAD yuklenemedi ({e}); enerji VAD'a dusuldu", flush=True)
    return ("energy", None)


class VadSegmenter:
    """VAD callback mantigi (numpy'siz, test edilebilir).

    feed(chunk, is_speech) her ses blogunda cagrilir. Bir konusma segmenti
    bittiginde (sessizlik ya da azami sure) segmentin bloklarini liste olarak
    doner; aksi halde None. Birlestirme cagiran tarafta yapilir.
    """

    def __init__(self, sr, min_speech=0.35, max_silence=0.8, max_speech=8.0):
        self.sr = sr
        self.min_speech = min_speech
        self.max_silence = max_silence
        self.max_speech = max_speech
        self.buf = []
        self.speaking = False
        self.silence = 0.0
        self.speech_s = 0.0

    def feed(self, chunk, is_speech):
        dur = len(chunk) / self.sr
        if is_speech:
            self.speaking = True
            self.silence = 0.0
            self.speech_s += dur
            self.buf.append(chunk)
            # Azami sure konusma SURERKEN de zorlanir; yoksa kesintisiz
            # konusmada tampon hic bosalmaz ve transkript gecikirdi.
            if self.speech_s >= self.max_speech:
                return self._flush()
            return None
        if not self.speaking:
            if self.buf:
                self.buf = []
            return None
        self.silence += dur
        self.buf.append(chunk)
        if self.silence >= self.max_silence:
            return self._flush()
        return None

    def _flush(self):
        seg = self.buf if self.speech_s >= self.min_speech else []
        self.buf = []
        self.speaking = False
        self.silence = 0.0
        self.speech_s = 0.0
        return seg or None

    def reset(self):
        """Tamponu ve konusma durumunu sifirla (yanki sonrasi temiz baslangic)."""
        self.buf = []
        self.speaking = False
        self.silence = 0.0
        self.speech_s = 0.0


def live_loop(pipe: VoicePipeline, *, ptt=False, wav_path=None, model_name=None, chat=False):
    """Gercek mikrofon zinciri.

    - faster-whisper kurulu (bu makinede var). ILK CALISTIRMADA model
      indirilebilir; bu yuzden model adi config'den gelir ve kullanici
      bilincli olarak calistirir.
    - sounddevice yoksa net hata verir (indirme yapmaz).
    - Wake word yoksa: --ptt ile Enter'a bas-konus / Enter'a bas-bitir,
      ya da surekli enerji/Silero VAD ile otomatik segment.
    """
    try:
        import numpy as np
    except Exception as e:
        print(f"[voice] numpy eksik: {e}", flush=True)
        return

    stt = make_stt()
    if not isinstance(stt, FasterWhisperSTT):
        print("[voice] Canli STT icin faster-whisper gerekli (pip install faster-whisper).", flush=True)
        return
    if model_name:
        CONFIG["whisper_model"] = model_name

    # Tek seferlik wav testi (mikrofon gerekmez)
    if wav_path:
        wp = Path(wav_path)
        if not wp.exists():
            print(f"[voice] wav bulunamadi: {wp}", flush=True)
            return
        print(f"[voice] wav test: {wp} (model={CONFIG.get('whisper_model')})", flush=True)
        print("[voice] NOT: model yerelde yoksa faster-whisper ilk seferde indirebilir.", flush=True)
        try:
            stt._load()
            # faster-whisper dosya yolunu da kabul eder
            segments, info = stt._model.transcribe(str(wp), language="tr", vad_filter=True)
            segs = list(segments)
        except Exception as e:
            print(f"[voice] wav transkripsiyonu basarisiz ({e})", flush=True)
            return
        text = " ".join(s.text.strip() for s in segs).strip()
        conf = stt_confidence(segs)
        print(f"[voice] transcript conf={conf:.2f}: {text!r}", flush=True)
        intent = pipe.process_text(text, stt_confidence=conf)
        if intent:
            print(f"[voice] intent: {intent.command_id} {intent.action}", flush=True)
        elif chat:
            print_chat(text)
        return

    try:
        import sounddevice as sd
    except Exception as e:
        print(f"[voice] Canli mikrofon icin sounddevice eksik: {e}", flush=True)
        print("[voice] Kurulum (onayla): pip install sounddevice", flush=True)
        print("[voice] Alternatif: python machine_voice.py --wav kayit.wav  (mikrofon gerekmez)", flush=True)
        return

    vad_kind, vad = make_vad()
    sr = 16000
    block = 512 if vad_kind == "silero" else 1024
    print(f"[voice] CANLI dinleme: model={CONFIG.get('whisper_model')} device={CONFIG.get('whisper_device')} vad={vad_kind}", flush=True)
    print("[voice] NOT: model yerelde yoksa ilk yuklemede indirebilir (bilincli calistirma).", flush=True)
    if ptt:
        print("[voice] PTT modu: Enter'a bas -> konus -> Enter'a bas (Ctrl+C cikis)", flush=True)
    else:
        print("[voice] Otomatik VAD modu: konusunca yakalar, sessizlikte gonderir (Ctrl+C cikis)", flush=True)

    try:
        stt._load()  # bilincli: kullanici canli modu baslatti
    except Exception as e:
        print(f"[voice] STT modeli yuklenemedi ({e}); cikiliyor", flush=True)
        return

    def handle_audio(samples):
        if samples is None or len(samples) < sr * 0.3:
            return
        # normalize
        peak = float(np.max(np.abs(samples))) or 1.0
        audio = (samples / peak).astype(np.float32) if peak > 1.0 else samples.astype(np.float32)
        try:
            text, conf = stt.transcribe_audio(audio, sample_rate=sr)
        except Exception as e:
            # STT hatasi (CUDA yok, OOM...) dinleme dongusunu oldurmesin.
            print(f"[voice] STT hatasi ({e}); segment atlandi", flush=True)
            return
        if not text:
            print("[voice] (bos transkript)", flush=True)
            return
        print(f"[voice] duydu conf={conf:.2f}: {text!r}", flush=True)
        try:
            confirm = pipe.confirm_pending(text)
        except Exception as e:
            print(f"[voice] hands'a ulasilamadi ({e}); onay iletilmedi", flush=True)
            return
        if confirm is not None:
            print(f"[voice] onay yaniti: {confirm}", flush=True)
            return
        intent = pipe.process_text(text, stt_confidence=conf)
        if intent is None:
            if chat:
                if conf < float(CONFIG.get("min_stt_confidence", 0.55)):
                    # Dusuk guvenli metinle sohbete girme: model anlamsiz metni
                    # buyutup kendi kendine konusma dongusu yaratabiliyordu.
                    print(f"[voice] dusuk guven ({conf:.2f}); sohbet atlandi", flush=True)
                    return
                print_chat(text)
                # Yanki korumasi: TTS bitti (wait modu); kendi sesimizin
                # kaydettigi segmentleri at ve segmenteri sifirla.
                pending.clear()
                segmenter.reset()
            return
        print(f"[voice] intent: {intent.command_id} score={intent.score:.2f} action={intent.action}", flush=True)
        try:
            res = pipe.send_to_hands(intent)
            print(f"[voice] hands: {res}", flush=True)
        except Exception as e:
            print(f"[voice] hands'a ulasilamadi ({e}); intent audit'te", flush=True)
            AUDIT.write("intent_undelivered", intent.to_dict())

    if ptt:
        while True:
            try:
                input("[voice] KAYIT icin Enter... ")
            except EOFError:
                break
            print("[voice] dinleniyor... (Enter ile bitir)", flush=True)
            buf = []

            def cb(indata, frames, tinfo, status):
                buf.append(indata.copy().reshape(-1))

            with sd.InputStream(samplerate=sr, channels=1, dtype="float32", blocksize=block, callback=cb):
                try:
                    input()
                except EOFError:
                    break
            if not buf:
                continue
            handle_audio(np.concatenate(buf))
        return

    # Otomatik VAD modu
    segmenter = VadSegmenter(sr, min_speech=0.35, max_silence=0.8, max_speech=8.0)

    def cb(indata, frames, tinfo, status):
        chunk = indata.copy().reshape(-1)
        if vad_kind == "silero" and vad is not None:
            is_sp, _prob = vad.is_speech(chunk, sr=sr)
        else:
            is_sp = _energy_vad(chunk)
        seg = segmenter.feed(chunk, is_sp)
        if seg:
            if vad_kind == "silero" and vad is not None:
                vad.reset()
            # callback icinde agir is yapma; kuyruga koy
            pending.append(np.concatenate(seg))

    pending = []
    with sd.InputStream(samplerate=sr, channels=1, dtype="float32", blocksize=block, callback=cb):
        while True:
            try:
                if pending:
                    handle_audio(pending.pop(0))
                else:
                    time.sleep(0.05)
            except KeyboardInterrupt:
                print("\n[voice] cikis", flush=True)
                break


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", help="metin girisiyle calistir")
    ap.add_argument("--ptt", action="store_true", help="canli mod: Enter ile bas-konus")
    ap.add_argument("--wav", default="", help="tek wav dosyasini transkribe et (mikrofon yok)")
    ap.add_argument("--model", default="", help="whisper model adi (config override)")
    ap.add_argument("--chat", action="store_true", help="eslesmeyen konusmalari sohbet olarak yanitla (Ollama + TTS)")
    args = ap.parse_args()
    pipe = VoicePipeline()
    stt = make_stt()
    print(f"[voice] komut sayisi={len(pipe.book.commands)} stt={stt.name}", flush=True)
    if args.demo:
        demo_loop(pipe, chat=args.chat)
    else:
        live_loop(pipe, ptt=args.ptt, wav_path=args.wav or None, model_name=args.model or None, chat=args.chat)


if __name__ == "__main__":
    main()

