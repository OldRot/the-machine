# K1 - Kernel sensör sürücüsü (KMDF)

Faz6'nın iskeleti. K0 (user-mode ETW) zaten çalışıyor; K1 aynı olay ailesini
çekirdekten, veto yetkisi olmadan, daha güvenilir biçimde toplamak için.

## Durum

- [x] Sürücü: `driver/machine_k1.c` (KMDF, non-PnP control device, IOCTL, ring buffer)
- [x] Ortak ABI: `driver/machine_k1.h` (user mode + kernel; Python ctypes ile birebir)
- [x] Kurulum: `install.ps1` (test sertifikası + imza + `sc create/start`); INF gerekmez
- [x] Build hattı dosyaları: `driver/machine_k1.vcxproj` + `build.ps1`
- [x] İlk derleme kanıtı: `build\k1\x64\Debug\machine_k1.sys` (12.288 bayt, KMDF/Universal)
- [ ] User-mode istemci: `machine_node.py` içinde K1 okuma (ctypes, admin kontrolü) - istemci hazır (`k1_client.py`), node'a bağlı
- [x] Test imzalama + yükleme kanıtı: `MachineK1` RUNNING, `k1_client` aygıtı açtı

## Mimari

```
process/thread/image notify (kernel)
        -> ring buffer (spinlock, 512 olay, düşen olay sayacı)
        -> \\.\TheMachineK1  (IOCTL_GET_EVENTS / GET_STATS / CLEAR)
        -> machine_node.py (ctypes) -> mevcut event akışı (etw_* ile aynı aile)
```

Olay türleri: `K1_EVENT_PROCESS_CREATE/EXIT`, `THREAD_CREATE/EXIT`, `IMAGE_LOAD`.
Her olay: 100ns UTC zaman, PID/PPID/TID, image base/size, image adı (260 WCHAR).

## Fail-safe tasarım

- Hiçbir olay **engellenmez** (veto yok) - sürücü yalnız gözlemci.
- `PsSetCreateProcessNotifyRoutineEx` başarısız olursa legacy rutine düşer,
  ikisi de olmazsa node user-mode telemetriyle çalışmaya devam eder.
- Ring dolarsa en yeni olay düşürülür; `Dropped` sayacı IOCTL ile bildirilir.
- Sürücü kaldırılırken tüm geri çağırmalar tek tek kaldırılır.
- IOCTL yüzeyi varsayılan control-device SDDL ile **yalnız yönetici** erişiminde.

## Risk kapısı (ROADMAP Faz6)

Kullanıcı 2026-12-19'da kernel işine izin verdi. Ortam (bu makine, 2026-12-19):

| Öğe | Durum | Gerekli adım (kullanıcı) |
|---|---|---|
| WDK 10.0.26100.6584 | Kurulu (km header + lib doğrulandı) | - |
| VS 2022 "Windows Driver Kit" bileşeni | Eksikti - VS Installer ile ekleniyor | UAC onayı |
| Secure Boot | Açık | Test imzalı sürücü için kapatma gerekebilir |
| HVCI / Memory Integrity | Açık | Kapatmadan test sürücüsü yüklenmeyebilir |
| test-signing | Kapalı (varsayılan) | `bcdedit /set testsigning on` + yeniden başlatma |

Bu adımlar elle yapılır; döngü bu güvenlik ayarlarını değiştirmez. Test imzalı
sürücü asla production gibi imzalanmaz.

## Build

Önkoşul: VS 2022 + "Desktop development with C++", WDK 10.0.26100 ve VS içinde
"Windows Driver Kit" bileşeni (VS Installer → Individual components).

```powershell
powershell -ExecutionPolicy Bypass -File k1\build.ps1
# cikti: build\k1\x64\Debug\machine_k1.sys  (build/ gitignore'da)
```

Bilinen durumlar (2026-12-19):
- İmzalama ve katalog kapalı (`SignMode=Off`, `EnableInf2cat=false`) - test imzalama kurulumu kullanıcı adımı.
- Spectre kitaplıkları bu makinede yok → `SpectreMitigation=false` (test sürücüsü).
- InfVerif aracı bu WDK kurulumunda yok → `SkipPackageVerification=true`.

## Yükleme (test)

Önkoşullar (senin adımların): test-signing açık (`bcdedit /set testsigning on`, yönetici),
Secure Boot/HVCI engelliyorsa kapatma kararı, yeniden başlatma. Sonra yönetici olarak:

```powershell
powershell -ExecutionPolicy Bypass -File k1\install.ps1
# kaldirma:
powershell -ExecutionPolicy Bypass -File k1\install.ps1 -Uninstall
```

Script `devcon install ... root\machine_k1` ile aygıtı oluşturur, `k1_client` ile açılışı doğrular;
güvenlik ayarlarını değiştirmez, yalnız kontrol eder. Kaldırma sonrası paket depoda kalabilir:
`pnputil /enum-drivers` → `pnputil /delete-driver oemXX.inf /uninstall`.

## Açık işler

- vcxproj + build.ps1 (WDK gerektirir).
- Python ctypes istemcisi ve node entegrasyonu.
- Image notify'ta system-mode görselleri ayıklama / işaretleme.
- Yük testi: ring dolum davranışı, Dropped sayacı doğrulaması.

