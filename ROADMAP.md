# THE MACHINE - Yol Haritası (güncel)

> Local, autonomous AI node for your own computer: observes, remembers, reasons and improves itself - measured, localhost-only.
> İlkeler: gerçek ölçüm (simülasyon yok) · localhost-only · her faz kanıtla kapanır.

## Mevcut durum (v0.4.0)

- **Telemetri:** psutil süreç/port/bağlantı/CPU/RAM/disk + anomali skoru + SQLite geçmişi.
- **Kontrol:** `/api/health`, `/api/state`, `/api/action` (suspend/resume/terminate/kill/priority), `/api/audit`, `/api/rules`, `/api/processes`, `/api/log`, `/api/autostart`, `/api/elevate`, `/api/admin_status`, `/api/speak`.
- **Ses çıkışı:** `machine_tts.py` (Caramel-2, `caramel-2-female`) + `/api/speak`; kurulum yoksa pasif.
- **Relevance v2:** rules.json v2 (saat aralığı, event_kind/prefix/regex, min_count/window_s, class/action).
- **K0 ETW (admin-only, best-effort):** Kernel-Process ETW session parse/restart/backoff; olaylar ana event akışına drain edilir. Admin değilken reason görünür, user-mode çalışmaya devam eder.
- **Kalıcı veri:** `%LOCALAPPDATA%\TheMachine\data` (DB/log/çalışma verisi). Dist exe güncellenir, veri korunur.
- **Kamera/yüz katmanı KALDIRILDI (2026-12-19):** kamera, MediaPipe yüz algılama, yüz kapısı ve MJPEG akışı projeden tamamen çıkarıldı.

Kanıt (son): commitler `496b949` (K0), `01cdf70` (Faz2 UI), `0221e01` (Faz3 yüz v2), `b829b94` (Faz4 relevance v2), `py_compile` PASS; kural senaryoları S1-S6 PASS.

## Faz 1 - K0 ETW gerçek sensör (v0.2.x) [KISMEN TAMAM]
- [x] ETW worker + parse (PID/PPID/image) + restart/backoff + event drain.
- [x] Health/state/log görünürlüğü.
- [ ] Admin/elevated canlı kanıt (`available=true`, count artışı, gerçek event alanları).
- [ ] Tracerpt çıktısı farklı formatlarda saha sağlamlığı (gerçek Windows varyantları).
- [ ] ETW olaylarının skor/relevance bağının canlı kanıtı.

## Faz 2 - Aksiyon v2 güvenli kontrol (v0.2.x) [KISMEN TAMAM]
- [x] suspend/resume/terminate/kill/priority API + audit DB.
- [x] UI butonları + terminate onayı.
- [x] Askıya alınan süreçler görünümü / geri alma akışı.
- [ ] Audit paneli (UI'da son aksiyonlar/filtre).
- [ ] Kritik süreç koruma listesinin genişletilmiş doğrulaması.

## Faz 3 - Yüz v2 güvenilir ADMIN kapısı [KALDIRILDI]
- Kamera/yüz katmanı 2026-12-19'da projeden tamamen çıkarıldı (kullanıcı kararı).
- Yerine geçen koruma işi: API tarafında köken (Origin) denetimi ve CORS daraltması - Faz 2'ye taşındı.

## Faz 4 - Relevance v2 kural/bağlam (v0.3) [KISMEN TAMAM]
- [x] Rule schema v2 + window/min_count.
- [x] Kural motoru (saat aralığı, kind/prefix/regex, severity, min_count/window_s).
- [ ] Olay sınıfı (PRESENT/RELEVANT/FLAGGED) UI özeti.
- [ ] Canlı senaryo kanıtları (log/state ekran görüntüsü).

## Faz 5 - Ürünleşme (v0.4) [AKTIF]
- [x] Kamera/MediaPipe/OpenCV bağımlılığı tamamen kaldırıldı - exe küçültme yolu açıldı.
- [x] Exe boyutu: **99.2 MB** (432 MB idi) - spec excludes ile hedef <200 MB aşıldı; exe smoke testi PASS.
- [x] API güvenliği: CORS `*` kaldırıldı, Origin denetimi + OPTIONS preflight (tarayıcı CSRF'i kapalı).
- [x] Sesli sohbet: `/api/chat` (Ollama, kısa bağlam, akışlı NDJSON yanıt) + Caramel TTS (yalnız ilk cümle) + `machine_voice.py --chat` (mikrofon, whisper small).
- [x] Tek tık başlat/durdur akışı - `TheMachine-Baslat.cmd`, `TheMachine-Durdur.cmd`, `serve.cmd` (node API :8798).
- [x] README/ROADMAP sürüm senkronu (bu güncelleme).
- [x] Yankı koruması: TTS çalarken mikrofon tamponu temizlenir (wait modu, busy durumu).
- [ ] İlk açılış model kontrolü/indirme yardımcısı + net hata durumu.
- [ ] İkon/sürüm gösterimi iyileştirme.

## Faz 6 - K1 Kernel sürücü (KMDF) (v0.5) [ÇALIŞIYOR]
Risk kabulü: kullanıcı 2026-12-19'da onay verdi (test-signing/Secure Boot/HVCI etkisi belgelendi; Secure Boot ve HVCI kullanıcı tarafından kapatıldı).
- [x] KMDF çekirdek sensörü (control device, non-PnP) + ring buffer + IOCTL (`k1/driver/machine_k1.c`) + ortak ABI header.
- [x] Fail-safe tasarım: veto yok, legacy notify fallback, user-mode fallback.
- [x] Build hattı (vcxproj + build.ps1) - `.sys` derlemesi PASS.
- [x] Process/thread/image-load notify -> node (user-mode istemci: `k1_client.py` + `_k1_worker` + frontend durum satırı).
- [x] **Test imzalama + yükleme kanıtı**: test sertifikası (CN=THE MACHINE TEST) oluşturuldu, `.sys` imzalandı, `sc create MachineK1` + `sc start` -> RUNNING; `k1_client` aygıtı açtı (`pushed=63`, ABI doğrulandı).
- [x] Node entegrasyonu canlı: yükseltilmiş node K1 olaylarını işliyor (`k1: True`, count artıyor).
- [ ] Ring buffer yük testi: hızlı tüketimle dropped sayacının doğrulanması.
- [ ] Self-protect (ObRegisterCallbacks) sadece kendi süreç.

## Faz 7 - K2 Genişletme (v0.9) [K1 sonrası]
- Minifilter (dosya olayları).
- WFP callout (ağ izin/red; admin + açık onay).

## v1.0 Çıkış kriterleri
- K0 stabil ve kanıtlı (admin çalıştırmada).
- Aksiyon katmanı güvenli (onay + audit + koruma).
- Yüz v2 + relevance v2 ölçümle doğrulanmış.
- Paket/kurulum temiz, sürüm dokümanları tutarlı.
- GitHub release + site kartı + kanıt seti.

