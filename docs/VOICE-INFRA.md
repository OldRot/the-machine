# THE MACHINE — Ses Katmanı Altyapısı (indirme yok)

Bu turda **hiçbir şey indirilmedi**. Tüm kod stdlib ile yazıldı; ağır
bağımlılıklar (faster-whisper, pywinauto, sounddevice, openWakeWord)
yalnızca ilgili kod yolu çalışırken tembel yükleniyor ve yoksa net
hata + dry-run/fake geri düşüşü üretiyor.

## Dosyalar

| Dosya | Rol |
|---|---|
| `voice_core.py` | Çekirdek: TR normalizasyon, fuzzy komut eşleme, güven kapısı, self-noise kaydı, JSONL audit |
| `commands.json` | Sesli komut kalıpları (`{arg}` yakalama + `destructive` onay bayrağı) |
| `voice_config.json` | Backend/model/eşik ayarları (token buraya) |
| `machine_voice.py` | Ayrı süreç: STT zinciri + yüz kapısı + hands'e intent gönderme |
| `machine_hands.py` | Ayrı süreç (elevated): UIA executor, her eylemi **geri okuyarak doğrular** |
| `TheMachine-Voice-Baslat.cmd` | Demo başlatıcı (metin girişi) |
| `TheMachine-Hands-Baslat.cmd` | Hands başlatıcı (kendini yönetici yapar) |
| `tests/test_voice_infra.py` | stdlib unittest (47 test): eşleme, güven kapısı, onay zinciri, self-noise, VAD segmenter, hands sunucusu |

## `machine_node.py` entegrasyonu (minimal dokunuş)

1. `AGENT_STATE` + `_agent_active()` + `_agent_pids()` yardımcıları.
2. `GET/POST /api/agent-state` — hands katmanı görev başında `active:true`
   gönderir; node face döngüsünü 30→~12 FPS'e çeker, JPEG'i her 3 karede
   bire indirir.
3. ETW worker: `data/agent_pids.json`'daki PID'ler `self` olarak işaretlenir
   ve ana olay akışına (kurallar tetiklenmesin diye) **eklenmez**.

## Zincir

```
mic ─> wake word ─> VAD ─> faster-whisper-turbo ─> güven kapısı
    ─> commands.json fuzzy ─> yüz kapısı (ADMIN?) ─> hands (UIA, doğrula)
    ─> audit (data/voice_audit.jsonl)
```

Kural: düşük STT güveni → eylem yok, tekrar iste. Destructive komut →
sesli onay ("evet/onayla/eminim") + 30 sn TTL. `shutdown/restart` hands
katmanından **bilerek engellenir**; gerçek kapatma ayrı bilinçli komutta.

## Denetim düzeltmeleri (2026-12-19)

- **TR küçük harf katlama**: ç/ğ/ö/ş/ü `lower()` öncesi eşlenmediğinden regex'te siliniyordu; "onayla" yanlışlıkla `open-app("onayl")` oluyordu.
- **Kalıp önceliği**: parametreli kalıp arg yakalayamazsa atlanır; eşit skorda birebir kalıp desenden önce gelir ("sesi aç" → `unmute`).
- **STT güveni**: `0.5 + avg_logprob/2` matematiksel olarak kapıdan (`min_stt_confidence=0.55`) hiç geçemiyordu → `exp(avg_logprob)` (`stt_confidence()`).
- **Onay zinciri uçtan uca**: "evet" daha önce hiçbir komuta eşleşmiyordu; artık `VoicePipeline.confirm_pending()` ile eller'deki bekleyen intent çalıştırılıyor. Noktalama/büyük harf tolere edilir (`is_confirm_phrase`), süresi dolan onay audit'e yazılır.
- **VAD `max_speech`**: kesintisiz konuşmada tampon sınırsız büyüyordu; `VadSegmenter` (numpy'siz, test edilebilir) sınırı her durumda zorluyor.
- **Hands `/stop`**: `STOP_EVENT` set ediliyor ama okunmuyordu → `run_server()`; gerçek süreçle doğrulandı.
- **UIA odak doğrulaması**: kurulu pywinauto sürümünde olmayan `window_with_title` → `is_active()`.
- **Hata yolları**: boş intent `ok=True` sayılmıyor; STT/model yükleme hataları döngüyü öldürmüyor; dict olmayan JSON gövdesi 400.

## Şimdi dene (indirme yok)

`powershell
python -m unittest discover -s tests -v      # hepsi dry-run, risksiz
python machine_voice.py --demo               # metinle komut yaz
python machine_hands.py                      # 8799'da dinler (dry-run)
python tools/measure_baseline.py --minutes 5 # THE MACHINE calisirken 5 dk temel olcum
`

Canli mod (bu makinede faster-whisper/pywinauto/onnxruntime/numpy kurulu; sounddevice eksik):
`powershell
python machine_voice.py --wav kayit.wav      # mikrofon yok, wav uzerinden STT testi
python machine_voice.py --ptt                # sounddevice kuruluysa Enter-ile-konus
python machine_voice.py                      # sounddevice+VAD ile otomatik dinleme
`
NOT: faster-whisper modeli yerelde yoksa ilk yuklemede indirebilir; bilincli calistirin.

## Sonraki tur (indirmeli) — sadece o zaman

1. `pip install faster-whisper pywinauto sounddevice openwakeword`
2. `voice_config.json`: `"backend_hands": "uia"`, gerçek token
3. İlk ölçüm: projenin kendi telemetrisiyle 5 dk boşta CPU/RAM kaydı al,
   VRAM bütçesini (6 GB: ~1 GB OS/WebView2 rezervi) ona göre kesinleştir.
4. Canlı mikrofon döngüsünü `live_loop()` içindeki TODO noktasına doldur.

## Bilinen sınırlar

- Gerçek mikrofon/PTT akışı ve Silero VAD ONNX yolu canlı denenmedi; UIA eylemleri canlı pencerede test edilmedi; faster-whisper çıkarımı model indirmemek için yüklenmedi.
- FaceLandmarker CPU delegate ile çalışıyor; bu bilinçli (VRAM'i modele bırakmak için).
- Hands elevated çalışmalı; voice normal seviyede kalıp intent gönderir (UIPI).
