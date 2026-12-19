"""K1 kernel sensor user-mode istemcisi (ctypes).

`k1/driver/machine_k1.h` ABI'sinin birebir Python aynasi:
  K1_EVENT_ENTRY 560 bayt (8 hizalama), K1_EVENT_BATCH 8 bayt baslik + n*560.

Surucu yuklu degilse ya da surec yonetici degilse sessizce "kullanilamaz"
duruma duser; node user-mode telemetriyle calismaya devam eder (fail-safe).
Bu modul indirme yapmaz, sistem ayari degistirmez.

Kullanim:
    from k1_client import K1Client
    with K1Client() as k1:
        if k1.is_open:
            for ev in k1.get_events():
                ...
"""
import ctypes
import struct
import time
from ctypes import wintypes

K1_ABI_VERSION = 1
K1_USER_PATH = r"\\.\TheMachineK1"
K1_RING_SIZE = 512
K1_IMAGE_CHARS = 260
K1_EVENT_SIZE = 560
K1_EVENT_OFFSET = 8
K1_DEVICE_TYPE = 0x8331

# K1_EVENT_TYPE
K1_EVENT_PROCESS_CREATE = 1
K1_EVENT_PROCESS_EXIT = 2
K1_EVENT_THREAD_CREATE = 3
K1_EVENT_THREAD_EXIT = 4
K1_EVENT_IMAGE_LOAD = 5

K1_EVENT_KINDS = {
    K1_EVENT_PROCESS_CREATE: "k1_process_create",
    K1_EVENT_PROCESS_EXIT: "k1_process_exit",
    K1_EVENT_THREAD_CREATE: "k1_thread_create",
    K1_EVENT_THREAD_EXIT: "k1_thread_exit",
    K1_EVENT_IMAGE_LOAD: "k1_image_load",
}


def _ctl_code(device_type, function, method=0, access=0):
    """winioctl.h CTL_CODE ile ayni: (DeviceType<<16)|(Access<<14)|(Function<<2)|Method."""
    return (device_type << 16) | (access << 14) | (function << 2) | method


METHOD_BUFFERED = 0
FILE_READ_DATA = 1
FILE_WRITE_DATA = 2

K1_IOCTL_GET_EVENTS = _ctl_code(K1_DEVICE_TYPE, 0x801, METHOD_BUFFERED, FILE_READ_DATA)
K1_IOCTL_GET_STATS = _ctl_code(K1_DEVICE_TYPE, 0x802, METHOD_BUFFERED, FILE_READ_DATA)
K1_IOCTL_CLEAR = _ctl_code(K1_DEVICE_TYPE, 0x803, METHOD_BUFFERED, FILE_WRITE_DATA)


class K1EventEntry(ctypes.Structure):
    _fields_ = [
        ("Time", ctypes.c_uint64),
        ("Type", ctypes.c_uint32),
        ("ProcessId", ctypes.c_uint32),
        ("ParentProcessId", ctypes.c_uint32),
        ("ThreadId", ctypes.c_uint32),
        ("ImageBase", ctypes.c_uint64),
        ("ImageSize", ctypes.c_uint32),
        ("Reserved", ctypes.c_uint32),
        ("Image", ctypes.c_wchar * K1_IMAGE_CHARS),
    ]


class K1EventBatch(ctypes.Structure):
    _fields_ = [
        ("Count", ctypes.c_uint32),
        ("Dropped", ctypes.c_uint32),
        ("Events", K1EventEntry * 1),
    ]


class K1Stats(ctypes.Structure):
    _fields_ = [
        ("Pushed", ctypes.c_uint64),
        ("Dropped", ctypes.c_uint32),
        ("Queued", ctypes.c_uint32),
        ("ProcessNotifyMode", ctypes.c_uint32),
        ("ThreadNotify", ctypes.c_uint32),
        ("ImageNotify", ctypes.c_uint32),
        ("Reserved", ctypes.c_uint32),
    ]


def filetime_to_epoch(t):
    """100ns FILETIME birimini unix epoch saniyesine cevirir (kaydirilmis kayan) ."""
    if not t:
        return 0.0
    return (t - 116444736000000000) / 10_000_000.0


def decode_batch(buf):
    """K1_EVENT_BATCH ham baytlarini olay sozlukleri listesine cevirir."""
    if not buf or len(buf) < K1_EVENT_OFFSET:
        return []
    count, _dropped = struct.unpack_from("<II", buf, 0)
    n = min(count, (len(buf) - K1_EVENT_OFFSET) // K1_EVENT_SIZE)
    out = []
    for i in range(n):
        start = K1_EVENT_OFFSET + i * K1_EVENT_SIZE
        e = K1EventEntry.from_buffer_copy(buf[start:start + K1_EVENT_SIZE])
        out.append({
            "t": filetime_to_epoch(e.Time),
            "kind": K1_EVENT_KINDS.get(e.Type, "k1_unknown_%d" % e.Type),
            "pid": e.ProcessId,
            "ppid": e.ParentProcessId,
            "tid": e.ThreadId,
            "image": e.Image,
            "image_base": e.ImageBase,
            "image_size": e.ImageSize,
            "source": "k1",
        })
    return out


def k1_event_to_node(raw, t=None):
    """Ham K1 olayini node event semasina cevirir (ETW olaylariyla ayni aile).

    Dondurulen sozluk: t, kind, severity, title, detail, meta, source.
    """
    if t is None:
        t = time.strftime("%Y-%m-%d %H:%M:%S")
    kind = raw.get("kind") or "k1_unknown"
    short = kind[3:] if kind.startswith("k1_") else kind
    image = raw.get("image") or ""
    pid = raw.get("pid")
    sev = "info"
    if kind == "k1_process_create":
        sev = "low"
    elif kind == "k1_image_load" and (("\\temp\\" in image.lower()) or ("\\appdata\\" in image.lower())):
        sev = "medium"
    detail = "pid=%s ppid=%s tid=%s image=%s base=0x%x size=%s" % (
        pid, raw.get("ppid"), raw.get("tid"), image,
        raw.get("image_base") or 0, raw.get("image_size") or 0)
    return {
        "t": t,
        "kind": kind,
        "severity": sev,
        "title": "K1 %s %s" % (short, image or pid or "?"),
        "detail": detail[:260],
        "meta": {
            "pid": pid, "ppid": raw.get("ppid"), "tid": raw.get("tid"),
            "image": image, "image_base": raw.get("image_base"),
            "image_size": raw.get("image_size"),
        },
        "source": "k1",
    }


class K1Client:
    """\\\\.\\TheMachineK1 kontrol aygitina erisim. Basarisizlikta sessiz kalir."""

    def __init__(self):
        self._handle = None
        self.last_error = None
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k32.CreateFileW.restype = wintypes.HANDLE
        self._k32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        self._k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._k32.DeviceIoControl.restype = wintypes.BOOL
        self._k32.DeviceIoControl.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
            wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]

    @property
    def is_open(self):
        return self._handle is not None

    def open(self):
        if self._handle is not None:
            return True
        handle = self._k32.CreateFileW(
            K1_USER_PATH,
            0x80000000 | 0x40000000,  # GENERIC_READ | GENERIC_WRITE
            0, None, 3, 0, None,  # OPEN_EXISTING
        )
        if handle == wintypes.HANDLE(-1).value or not handle:
            self.last_error = ctypes.get_last_error()
            return False
        self._handle = handle
        return True

    def close(self):
        if self._handle is not None:
            self._k32.CloseHandle(self._handle)
            self._handle = None

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def _ioctl(self, code, in_buf, in_len, out_buf, out_len):
        returned = wintypes.DWORD(0)
        ok = self._k32.DeviceIoControl(
            self._handle, code, in_buf, in_len, out_buf, out_len,
            ctypes.byref(returned), None,
        )
        if not ok:
            self.last_error = ctypes.get_last_error()
            return None
        self.last_error = None
        return returned.value

    def get_events(self, max_events=64):
        """Ring buffer'dan en fazla max_events olay ceker (FIFO)."""
        if not self.is_open or max_events <= 0:
            return []
        size = K1_EVENT_OFFSET + max_events * K1_EVENT_SIZE
        buf = ctypes.create_string_buffer(size)
        n = self._ioctl(K1_IOCTL_GET_EVENTS, None, 0, buf, size)
        if n is None or n < K1_EVENT_OFFSET:
            return []
        return decode_batch(buf.raw[:n])

    def get_stats(self):
        if not self.is_open:
            return None
        stats = K1Stats()
        n = self._ioctl(K1_IOCTL_GET_STATS, None, 0, ctypes.byref(stats), ctypes.sizeof(stats))
        if n is None or n < ctypes.sizeof(stats):
            return None
        return {
            "pushed": stats.Pushed,
            "dropped": stats.Dropped,
            "queued": stats.Queued,
            "process_notify_mode": stats.ProcessNotifyMode,
            "thread_notify": bool(stats.ThreadNotify),
            "image_notify": bool(stats.ImageNotify),
        }

    def clear(self):
        if not self.is_open:
            return False
        return self._ioctl(K1_IOCTL_CLEAR, None, 0, None, 0) is not None
