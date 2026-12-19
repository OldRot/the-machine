//
// machine_k1.c - THE MACHINE K1 kernel sensörü (KMDF, non-PnP control device).
//
// Amaç: process/thread/image-load olaylarını çekirdekten toplayıp ring buffer'a
// yazmak ve IOCTL ile user mode'a (machine_node.py) vermek.
//
// Fail-safe ilkeleri:
//  - Veto yok: hiçbir olay engellenmez, yalnızca gözlemlenir.
//  - Her geri çağırma kendi hatasını yutar; kayıt başarısızsa node user-mode
//    telemetriyle çalışmaya devam eder (K0 ETW gibi).
//  - Ring dolarsa en yeni olay düşürülür ve Dropped sayacı artar.
//
// Kurulum (INF gerekmez):  sc create MachineK1 type= kernel binPath= machine_k1.sys
//                          sc start MachineK1
//

#include <ntddk.h>
#include <wdf.h>
#include <wdmsec.h>
#include "machine_k1.h"

#define K1_TAG '1mKT'

typedef struct _K1_CONTEXT {
    KSPIN_LOCK Lock;
    ULONG Head;              // yazma indeksi
    ULONG Tail;              // okuma indeksi
    ULONG Dropped;
    ULONG Queued;
    ULONGLONG Pushed;
    ULONG ProcessNotifyMode; // 0 = Ex, 1 = legacy, 2 = yok
    ULONG ThreadNotify;
    ULONG ImageNotify;
} K1_CONTEXT, *PK1_CONTEXT;

// Tek örnekli sürücü: tüm geri çağırmalar bu global halkaya yazar.
static K1_CONTEXT g_K1;
static K1_EVENT_ENTRY g_Ring[K1_RING_SIZE];
static WDFDEVICE g_Device;

static VOID K1Push(_In_ const K1_EVENT_ENTRY *Event)
{
    KIRQL irql;
    ULONG next;

    KeAcquireSpinLock(&g_K1.Lock, &irql);
    next = (g_K1.Head + 1) % K1_RING_SIZE;
    if (next == g_K1.Tail) {
        g_K1.Dropped++;
    } else {
        g_Ring[g_K1.Head] = *Event;
        g_K1.Head = next;
        g_K1.Queued = (g_K1.Head + K1_RING_SIZE - g_K1.Tail) % K1_RING_SIZE;
        g_K1.Pushed++;
    }
    KeReleaseSpinLock(&g_K1.Lock, irql);
}

static VOID K1FillImage(_Out_ K1_EVENT_ENTRY *Event, _In_opt_ const UNICODE_STRING *Name)
{
    ULONG chars;

    if (Name == NULL || Name->Buffer == NULL) {
        return;
    }
    chars = Name->Length / sizeof(WCHAR);
    if (chars >= K1_IMAGE_CHARS) {
        chars = K1_IMAGE_CHARS - 1;
    }
    RtlCopyMemory(Event->Image, Name->Buffer, chars * sizeof(WCHAR));
    Event->Image[chars] = 0;
}

// ------------------------- process / thread / image -------------------------

static VOID K1ProcessNotifyEx(
    _In_ PEPROCESS Process,
    _In_ HANDLE ProcessId,
    _In_opt_ PPS_CREATE_NOTIFY_INFO CreateInfo)
{
    K1_EVENT_ENTRY e;

    UNREFERENCED_PARAMETER(Process);
    RtlZeroMemory(&e, sizeof(e));
    KeQuerySystemTimePrecise((PLARGE_INTEGER)&e.Time);
    e.ProcessId = (UINT32)(ULONG_PTR)ProcessId;

    if (CreateInfo != NULL) {
        e.Type = K1_EVENT_PROCESS_CREATE;
        e.ParentProcessId = (UINT32)(ULONG_PTR)CreateInfo->ParentProcessId;
        K1FillImage(&e, CreateInfo->ImageFileName);
    } else {
        e.Type = K1_EVENT_PROCESS_EXIT;
    }
    K1Push(&e);
}

static VOID K1ProcessNotifyLegacy(
    _In_ HANDLE ParentId,
    _In_ HANDLE ProcessId,
    _In_ BOOLEAN Create)
{
    K1_EVENT_ENTRY e;

    RtlZeroMemory(&e, sizeof(e));
    KeQuerySystemTimePrecise((PLARGE_INTEGER)&e.Time);
    e.Type = Create ? K1_EVENT_PROCESS_CREATE : K1_EVENT_PROCESS_EXIT;
    e.ProcessId = (UINT32)(ULONG_PTR)ProcessId;
    e.ParentProcessId = (UINT32)(ULONG_PTR)ParentId;
    K1Push(&e);
}

static VOID K1ThreadNotify(
    _In_ HANDLE ProcessId,
    _In_ HANDLE ThreadId,
    _In_ BOOLEAN Create)
{
    K1_EVENT_ENTRY e;

    RtlZeroMemory(&e, sizeof(e));
    KeQuerySystemTimePrecise((PLARGE_INTEGER)&e.Time);
    e.Type = Create ? K1_EVENT_THREAD_CREATE : K1_EVENT_THREAD_EXIT;
    e.ProcessId = (UINT32)(ULONG_PTR)ProcessId;
    e.ThreadId = (UINT32)(ULONG_PTR)ThreadId;
    K1Push(&e);
}

static VOID K1ImageNotify(
    _In_opt_ PUNICODE_STRING FullImageName,
    _In_ HANDLE ProcessId,
    _In_ PIMAGE_INFO ImageInfo)
{
    K1_EVENT_ENTRY e;

    if (ImageInfo == NULL) {
        return;
    }
    RtlZeroMemory(&e, sizeof(e));
    KeQuerySystemTimePrecise((PLARGE_INTEGER)&e.Time);
    e.Type = K1_EVENT_IMAGE_LOAD;
    e.ProcessId = (UINT32)(ULONG_PTR)ProcessId;
    e.ImageBase = (UINT64)(ULONG_PTR)ImageInfo->ImageBase;
    e.ImageSize = (UINT32)ImageInfo->ImageSize;
    K1FillImage(&e, FullImageName);
    K1Push(&e);
}

// ------------------------------- IOCTL yüzü -------------------------------

static VOID K1EvtIoDeviceControl(
    _In_ WDFQUEUE Queue,
    _In_ WDFREQUEST Request,
    _In_ size_t OutputBufferLength,
    _In_ size_t InputBufferLength,
    _In_ ULONG IoControlCode)
{
    NTSTATUS status = STATUS_INVALID_DEVICE_REQUEST;
    size_t info = 0;
    KIRQL irql;

    UNREFERENCED_PARAMETER(Queue);
    UNREFERENCED_PARAMETER(InputBufferLength);
    UNREFERENCED_PARAMETER(OutputBufferLength);

    switch (IoControlCode) {
    case K1_IOCTL_GET_EVENTS: {
        PVOID out = NULL;
        size_t outLen = 0;

        status = WdfRequestRetrieveOutputBuffer(Request, K1_EVENT_OFFSET, &out, &outLen);
        if (NT_SUCCESS(status)) {
            PK1_EVENT_BATCH batch = (PK1_EVENT_BATCH)out;
            ULONG maxCount = (ULONG)((outLen - K1_EVENT_OFFSET) / K1_EVENT_SIZE);
            ULONG count = 0;

            if (maxCount > K1_RING_SIZE) {
                maxCount = K1_RING_SIZE;
            }
            KeAcquireSpinLock(&g_K1.Lock, &irql);
            batch->Dropped = g_K1.Dropped;
            while (count < maxCount && g_K1.Tail != g_K1.Head) {
                batch->Events[count++] = g_Ring[g_K1.Tail];
                g_K1.Tail = (g_K1.Tail + 1) % K1_RING_SIZE;
            }
            g_K1.Queued = (g_K1.Head + K1_RING_SIZE - g_K1.Tail) % K1_RING_SIZE;
            KeReleaseSpinLock(&g_K1.Lock, irql);

            batch->Count = count;
            info = K1_EVENT_OFFSET + (size_t)count * K1_EVENT_SIZE;
        }
        break;
    }
    case K1_IOCTL_GET_STATS: {
        PVOID out = NULL;
        size_t outLen = 0;

        status = WdfRequestRetrieveOutputBuffer(Request, sizeof(K1_STATS), &out, &outLen);
        if (NT_SUCCESS(status)) {
            PK1_STATS stats = (PK1_STATS)out;

            KeAcquireSpinLock(&g_K1.Lock, &irql);
            stats->Pushed = g_K1.Pushed;
            stats->Dropped = g_K1.Dropped;
            stats->Queued = g_K1.Queued;
            KeReleaseSpinLock(&g_K1.Lock, irql);
            stats->ProcessNotifyMode = g_K1.ProcessNotifyMode;
            stats->ThreadNotify = g_K1.ThreadNotify;
            stats->ImageNotify = g_K1.ImageNotify;
            stats->Reserved = 0;
            info = sizeof(K1_STATS);
        }
        break;
    }
    case K1_IOCTL_CLEAR: {
        KeAcquireSpinLock(&g_K1.Lock, &irql);
        g_K1.Tail = g_K1.Head;
        g_K1.Dropped = 0;
        g_K1.Queued = 0;
        KeReleaseSpinLock(&g_K1.Lock, irql);
        status = STATUS_SUCCESS;
        break;
    }
    default:
        break;
    }

    WdfRequestCompleteWithInformation(Request, status, info);
}

// ------------------------------ yaşam döngüsü ------------------------------

static VOID K1UnregisterCallbacks(VOID)
{
    if (g_K1.ProcessNotifyMode == 0) {
        PsSetCreateProcessNotifyRoutineEx(K1ProcessNotifyEx, TRUE);
    } else if (g_K1.ProcessNotifyMode == 1) {
        PsSetCreateProcessNotifyRoutine(K1ProcessNotifyLegacy, TRUE);
    }
    if (g_K1.ThreadNotify) {
        PsRemoveCreateThreadNotifyRoutine(K1ThreadNotify);
    }
    if (g_K1.ImageNotify) {
        PsRemoveLoadImageNotifyRoutine(K1ImageNotify);
    }
}

static VOID K1EvtDriverUnload(_In_ WDFDRIVER Driver)
{
    UNREFERENCED_PARAMETER(Driver);
    K1UnregisterCallbacks();
    if (g_Device != NULL) {
        WdfObjectDelete(g_Device);  // sembolik baglanti da silinir
        g_Device = NULL;
    }
}

NTSTATUS DriverEntry(_In_ PDRIVER_OBJECT DriverObject, _In_ PUNICODE_STRING RegistryPath)
{
    NTSTATUS status;
    WDF_DRIVER_CONFIG config;
    WDFDRIVER driver;
    PWDFDEVICE_INIT deviceInit;
    WDF_IO_QUEUE_CONFIG queueConfig;
    UNICODE_STRING devName;
    UNICODE_STRING symlink;

    KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL, "machine_k1: DriverEntry\n"));

    RtlZeroMemory(&g_K1, sizeof(g_K1));
    KeInitializeSpinLock(&g_K1.Lock);

    status = PsSetCreateProcessNotifyRoutineEx(K1ProcessNotifyEx, FALSE);
    if (NT_SUCCESS(status)) {
        g_K1.ProcessNotifyMode = 0;
    } else {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_WARNING_LEVEL,
                   "machine_k1: Ex process notify basarisiz (0x%08X), legacy denenecek\n", status));
        status = PsSetCreateProcessNotifyRoutine(K1ProcessNotifyLegacy, FALSE);
        g_K1.ProcessNotifyMode = NT_SUCCESS(status) ? 1 : 2;
    }

    status = PsSetCreateThreadNotifyRoutine(K1ThreadNotify);
    g_K1.ThreadNotify = NT_SUCCESS(status) ? 1 : 0;

    status = PsSetLoadImageNotifyRoutine(K1ImageNotify);
    g_K1.ImageNotify = NT_SUCCESS(status) ? 1 : 0;

    WDF_DRIVER_CONFIG_INIT(&config, WDF_NO_EVENT_CALLBACK);
    config.DriverInitFlags |= WdfDriverInitNonPnpDriver;
    config.EvtDriverUnload = K1EvtDriverUnload;

    status = WdfDriverCreate(DriverObject, RegistryPath, WDF_NO_OBJECT_ATTRIBUTES, &config, &driver);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL,
                   "machine_k1: WdfDriverCreate basarisiz (0x%08X)\n", status));
        K1UnregisterCallbacks();
        return status;
    }

    // Non-PnP kontrol aygiti: \Device\TheMachineK1 + \DosDevices\TheMachineK1
    deviceInit = WdfControlDeviceInitAllocate(driver, &SDDL_DEVOBJ_SYS_ALL_ADM_ALL);
    if (deviceInit == NULL) {
        K1UnregisterCallbacks();
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    WdfDeviceInitSetIoType(deviceInit, WdfDeviceIoBuffered);
    WdfDeviceInitSetDeviceType(deviceInit, FILE_DEVICE_UNKNOWN);
    RtlInitUnicodeString(&devName, K1_DEVICE_NAME);
    status = WdfDeviceInitAssignName(deviceInit, &devName);
    if (!NT_SUCCESS(status)) {
        WdfDeviceInitFree(deviceInit);
        K1UnregisterCallbacks();
        return status;
    }
    status = WdfDeviceCreate(&deviceInit, WDF_NO_OBJECT_ATTRIBUTES, &g_Device);
    if (!NT_SUCCESS(status)) {
        WdfDeviceInitFree(deviceInit);
        K1UnregisterCallbacks();
        return status;
    }
    RtlInitUnicodeString(&symlink, K1_SYMLINK_NAME);
    status = WdfDeviceCreateSymbolicLink(g_Device, &symlink);
    if (!NT_SUCCESS(status)) {
        WdfObjectDelete(g_Device);
        g_Device = NULL;
        K1UnregisterCallbacks();
        return status;
    }

    WDF_IO_QUEUE_CONFIG_INIT_DEFAULT_QUEUE(&queueConfig, WdfIoQueueDispatchSequential);
    queueConfig.EvtIoDeviceControl = K1EvtIoDeviceControl;
    status = WdfIoQueueCreate(g_Device, &queueConfig, WDF_NO_OBJECT_ATTRIBUTES, WDF_NO_HANDLE);
    if (!NT_SUCCESS(status)) {
        WdfObjectDelete(g_Device);
        g_Device = NULL;
        K1UnregisterCallbacks();
        return status;
    }

    WdfControlFinishInitializing(g_Device);
    return STATUS_SUCCESS;
}
