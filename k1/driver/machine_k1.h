#pragma once
//
// machine_k1.h - K1 kernel sensör sürücüsü ile user mode arasındaki ortak ABI.
//
// Bu başlık hem çekirdekte (WDK) hem user mode'da (windows.h/winioctl.h) derlenir.
// Python tarafı (ctypes) bu yapıların BİREBİR aynısını kullanmak zorundadır:
//   K1_EVENT_ENTRY : 560 bayt, 8 bayt hizalama
//   K1_EVENT_BATCH : 8 bayt başlık + n * 560 bayt
// ABI değişirse K1_ABI_VERSION artırılır.
//

#ifdef _KERNEL_MODE
#include <ntddk.h>
#else
#include <windows.h>
#include <winioctl.h>
#endif

#define K1_ABI_VERSION      1

#define K1_DEVICE_NAME      L"\\Device\\TheMachineK1"
#define K1_SYMLINK_NAME     L"\\DosDevices\\TheMachineK1"
#define K1_USER_PATH        "\\\\.\\TheMachineK1"

#define K1_RING_SIZE        512
#define K1_IMAGE_CHARS      260

typedef enum _K1_EVENT_TYPE {
    K1_EVENT_NONE = 0,
    K1_EVENT_PROCESS_CREATE = 1,
    K1_EVENT_PROCESS_EXIT   = 2,
    K1_EVENT_THREAD_CREATE  = 3,
    K1_EVENT_THREAD_EXIT    = 4,
    K1_EVENT_IMAGE_LOAD     = 5
} K1_EVENT_TYPE;

// Zaman: KeQuerySystemTimePrecise (100ns birim, UTC - FILETIME ile aynı taban).
typedef struct _K1_EVENT_ENTRY {
    UINT64 Time;             // 0
    UINT32 Type;             // 8   K1_EVENT_TYPE
    UINT32 ProcessId;        // 12
    UINT32 ParentProcessId;  // 16
    UINT32 ThreadId;         // 20
    UINT64 ImageBase;        // 24
    UINT32 ImageSize;        // 32
    UINT32 Reserved;         // 36
    WCHAR  Image[K1_IMAGE_CHARS]; // 40
} K1_EVENT_ENTRY, *PK1_EVENT_ENTRY;

typedef struct _K1_EVENT_BATCH {
    UINT32 Count;
    UINT32 Dropped;
    K1_EVENT_ENTRY Events[1];
} K1_EVENT_BATCH, *PK1_EVENT_BATCH;

#define K1_EVENT_OFFSET     8    // FIELD_OFFSET(K1_EVENT_BATCH, Events)
#define K1_EVENT_SIZE       560  // sizeof(K1_EVENT_ENTRY)

// IOCTL tampon aritmetiği bu sabitlere dayalı: yapıdan koparsa derleme kırılır.
#ifdef _KERNEL_MODE
C_ASSERT(sizeof(K1_EVENT_ENTRY) == K1_EVENT_SIZE);
C_ASSERT(FIELD_OFFSET(K1_EVENT_BATCH, Events) == K1_EVENT_OFFSET);
#endif

typedef struct _K1_STATS {
    UINT64 Pushed;
    UINT32 Dropped;
    UINT32 Queued;
    UINT32 ProcessNotifyMode; // 0 = Ex, 1 = legacy, 2 = yok
    UINT32 ThreadNotify;
    UINT32 ImageNotify;
    UINT32 Reserved;
} K1_STATS, *PK1_STATS;

#define K1_DEVICE_TYPE 0x8331

// IOCTL'ler yalnızca yönetici erişimine açıktır (control device varsayılan SDDL).
#define K1_IOCTL_GET_EVENTS CTL_CODE(K1_DEVICE_TYPE, 0x801, METHOD_BUFFERED, FILE_READ_DATA)
#define K1_IOCTL_GET_STATS  CTL_CODE(K1_DEVICE_TYPE, 0x802, METHOD_BUFFERED, FILE_READ_DATA)
#define K1_IOCTL_CLEAR      CTL_CODE(K1_DEVICE_TYPE, 0x803, METHOD_BUFFERED, FILE_WRITE_DATA)
