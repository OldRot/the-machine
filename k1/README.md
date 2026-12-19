# K1 - Kernel sensör sürücüsü (KMDF)

Faz6'nın iskeleti. K0 (user-mode ETW) zaten çalışıyor; K1 aynı olay ailesini
çekirdekten, veto yetkisi olmadan, daha güvenilir biçimde toplamak için.

## Durum

- [x] Sürücü iskeleti: `driver/machine_k1.c` (KMDF, control/root aygıt, IOCTL, ring buffer)
- [x] Ortak ABI: `driver/machine_k1.h` (user mode + kernel; Python ctypes ile birebir)
- [x] Kurulum tanımı: `driver/machine_k1.inf` (root\machine_k1, KMDF servis)
- [x] Build hattı dosyaları: `driver/machine_k1.vcxproj` + `build.ps1`
- [ ] İlk derleme kanıtı - VS 2022'ye "Windows Driver Kit" bileşeni eklenince (kurulum sürüyor)
- [ ] User-mode istemci: `machine_node.py` içinde K1 okuma (ctypes, admin kontrolü) - istemci hazır (`k1_client.py`), node'a bağlı
- [ ] Test imzalama + yükleme kanıtı (kullanıcı adımı)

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

## Build (WDK kurulduktan sonra)

1. VS 2022 + "Desktop development with C++" ve WDK 10.0.26100 (VSIX dahil).
2. `machine_k1.vcxproj` (KMDF Driver, boş şablon) eklenecek; `build.ps1` msbuild çağıracak.
3. Çıktı: `machine_k1.sys` + `.inf` + `.cat` (test imzası `inf2cat` + `signtool`).

## Yükleme (test)

```powershell
# yönetici + test-signing açık + yeniden başlatılmış olmalı
pnputil /add-driver machine_k1.inf /install
# veya
devcon install machine_k1.inf root\machine_k1
```

Kaldırma: `pnputil /delete-driver oemXX.inf /uninstall` (oem numarasını `pnputil /enum-drivers` verir).

## Açık işler

- vcxproj + build.ps1 (WDK gerektirir).
- Python ctypes istemcisi ve node entegrasyonu.
- Image notify'ta system-mode görselleri ayıklama / işaretleme.
- Yük testi: ring dolum davranışı, Dropped sayacı doğrulaması.
