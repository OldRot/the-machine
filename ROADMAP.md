# THE MACHINE - Yol Haritası (güncel)

> Local, Person of Interest-inspired observation node for your own computer.
> İlkeler: gerçek ölçüm (simülasyon yok) · localhost-only · kamera görüntüleri diske yazılmaz · yüz şablonu yerel · her faz kanıtla kapanır.

## Mevcut durum (v0.3.1)

- **Telemetri:** psutil süreç/port/bağlantı/CPU/RAM/disk + anomali skoru + SQLite geçmişi.
- **Yüz v2:** MediaPipe 478 landmark, yaw/pitch/roll/gaze/expression/blink; ADMIN şablonu front + fırsatçı yan pozlar; liveness (blink/mikro hareket); UNKNOWN/UNKNOWN_STATIC; görüntü saklanmaz, sadece metadata/olay.
- **Kontrol:** `/api/health`, `/api/state`, `/api/action` (suspend/resume/terminate/kill/priority), `/api/audit`, `/api/rules`, `/api/processes`, `/api/log`, `/api/autostart`, `/api/elevate`, `/api/admin_status`.
- **Relevance v2:** rules.json v2 (saat aralığı, rol, event_kind/prefix/regex, min_count/window_s, class/action). 60 sn korelasyon: anomali + UNKNOWN yüz => FLAGGED.
- **K0 ETW (admin-only, best-effort):** Kernel-Process ETW session parse/restart/backoff; olaylar ana event akışına drain edilir. Admin değilken reason görünür, user-mode çalışmaya devam eder.
- **Kalıcı veri:** `%LOCALAPPDATA%\TheMachine\data` (DB/log/çalışma verisi). Dist exe güncellenir, veri korunur.

Kanıt (son): commitler `496b949` (K0), `01cdf70` (Faz2 UI), `0221e01` (Faz3 yüz v2), `b829b94` (Faz4 relevance v2), `py_compile` PASS; kural senaryoları S1-S6 PASS.

## Faz 1 - K0 ETW gerçek sensör (v0.2.x) [KISMEN TAMAM]
- [x] ETW worker + parse (PID/PPID/image) + restart/backoff + event drain.
- [x] Health/state/log görünürlüğü.
- [ ] Admin/elevated canlı kanıt (`available=true`, count artışı, gerçek event alanları).
- [ ] Tracerpt çıktısı farklı formatlarda saha sağlamlığı (gerçek Windows varyantları).
- [ ] ETW olaylarının skor/relevance bağının canlı kanıtı.

## Faz 2 - Aksiyon v2 güvenli kontrol (v0.2.x) [KISMEN TAMAM]
- [x] suspend/resume/terminate/kill/priority API + audit DB.
- [x] UI butonları + admin gate + terminate onayı.
- [ ] Audit paneli (UI'da son aksiyonlar/filtre).
- [ ] Askıya alınan süreçler görünümü / geri alma akışı.
- [ ] Kritik süreç koruma listesinin genişletilmiş doğrulaması.

## Faz 3 - Yüz v2 güvenilir ADMIN kapısı (v0.3) [KISMEN TAMAM]
- [x] Front + yan poz şablonları (fırsatçı kayıt).
- [x] Liveness sinyali (blink/yaw/pitch).
- [x] UNKNOWN/UNKNOWN_STATIC olay kaydı (görüntüsüz).
- [ ] Eşik kalibrasyon aracı / debug hist.
- [ ] Canlı yanlış-kabul/yanlış-red doğrulaması.

## Faz 4 - Relevance v2 kural/bağlam (v0.3) [KISMEN TAMAM]
- [x] Rule schema v2 + window/min_count.
- [x] Gece vardiyası UNKNOWN kuralı.
- [x] 60 sn korelasyon (anomali + UNKNOWN yüz).
- [ ] Olay sınıfı (PRESENT/RELEVANT/FLAGGED) UI özeti.
- [ ] Canlı senaryo kanıtları (log/state ekran görüntüsü).

## Faz 5 - Ürünleşme (v0.4) [AKTIF]
- [ ] Exe boyutu küçültme (<200 MB hedef) - collect-all yerine hedefli toplama.
- [ ] İlk açılış model kontrolü/indirme yardımcısı + net hata durumu.
- [ ] İkon/sürüm gösterimi iyileştirme.
- [x] Tek tık başlat/durdur akışı - `TheMachine-Baslat.cmd`, `TheMachine-Durdur.cmd`, `serve.cmd` (node API :8798).
- [x] README/ROADMAP sürüm senkronu (bu güncelleme).

## Faz 6 - K1 Kernel sürücü (KMDF) (v0.5) [BAŞLADI]
Risk kabulü: kullanıcı 2026-12-19'da onay verdi (test-signing/Secure Boot/HVCI etkisi belgelendi).
- [x] KMDF iskelet + ring buffer + IOCTL (`k1/driver/machine_k1.c`) + ortak ABI header + INF.
- [x] Fail-safe tasarım: veto yok, legacy notify fallback, user-mode fallback.
- [x] Build hattı (vcxproj + build.ps1) - ilk `.sys` derlemesi PASS (2026-12-19).
- [x] Process/thread/image-load notify -> node (user-mode istemci: `k1_client.py` + `_k1_worker` + frontend durum satırı).
- [ ] Test imzalama + yükleme kanıtı (kullanıcı adımları: WDK, testsigning, reboot).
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
