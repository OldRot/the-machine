"""K1 istemci/ABI testleri - surucu gerekmez, sadece stdlib.

Calistir:  python -m unittest discover -s tests -v
"""
import ctypes
import re
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import k1_client as k1

K1_HEADER = Path(__file__).resolve().parent.parent / "k1" / "driver" / "machine_k1.h"


def _header_text():
    return K1_HEADER.read_text(encoding="utf-8")


def _header_defines():
    """machine_k1.h icindeki sayisal #define'lari sozluk olarak dondurur."""
    pattern = r"#define\s+(K1_\w+)\s+(0x[0-9A-Fa-f]+|\d+)\b"
    return {m.group(1): int(m.group(2), 0) for m in re.finditer(pattern, _header_text())}


def _header_event_types():
    """K1_EVENT_TYPE enum degerleri: {AD: deger}."""
    return {m.group(1): int(m.group(2))
            for m in re.finditer(r"K1_EVENT_(\w+)\s*=\s*(\d+)", _header_text())}


class TestAbiLayout(unittest.TestCase):
    """k1/driver/machine_k1.h ile birebir uyum: 560 bayt, alanlar sirayla."""

    def test_event_entry_size(self):
        self.assertEqual(ctypes.sizeof(k1.K1EventEntry), 560)
        self.assertEqual(k1.K1_EVENT_SIZE, 560)

    def test_event_entry_offsets(self):
        expected = {
            "Time": 0, "Type": 8, "ProcessId": 12, "ParentProcessId": 16,
            "ThreadId": 20, "ImageBase": 24, "ImageSize": 32, "Reserved": 36,
            "Image": 40,
        }
        for name, off in expected.items():
            field = getattr(k1.K1EventEntry, name)
            self.assertEqual(field.offset, off, name)

    def test_event_entry_alignment(self):
        self.assertEqual(ctypes.alignment(k1.K1EventEntry), 8)

    def test_image_field(self):
        # WCHAR = 2 bayt; Image tam olarak yapinin sonunu doldurur.
        self.assertEqual(ctypes.sizeof(ctypes.c_wchar), 2)
        self.assertEqual(k1.K1EventEntry.Image.offset, 40)
        self.assertEqual(k1.K1EventEntry.Image.size, k1.K1_IMAGE_CHARS * 2)
        self.assertEqual(
            k1.K1EventEntry.Image.offset + k1.K1EventEntry.Image.size,
            ctypes.sizeof(k1.K1EventEntry))

    def test_batch_header(self):
        self.assertEqual(k1.K1EventBatch.Count.offset, 0)
        self.assertEqual(k1.K1EventBatch.Dropped.offset, 4)
        self.assertEqual(k1.K1EventBatch.Events.offset, k1.K1_EVENT_OFFSET)

    def test_batch_size(self):
        self.assertEqual(ctypes.sizeof(k1.K1EventBatch),
                         k1.K1_EVENT_OFFSET + k1.K1_EVENT_SIZE)

    def test_stats_size(self):
        self.assertEqual(ctypes.sizeof(k1.K1Stats), 32)
        self.assertEqual(ctypes.alignment(k1.K1Stats), 8)

    def test_stats_offsets(self):
        expected = {
            "Pushed": 0, "Dropped": 8, "Queued": 12, "ProcessNotifyMode": 16,
            "ThreadNotify": 20, "ImageNotify": 24, "Reserved": 28,
        }
        for name, off in expected.items():
            self.assertEqual(getattr(k1.K1Stats, name).offset, off, name)


class TestIoctl(unittest.TestCase):
    """CTL_CODE sabitleri ABI'dir; degisirse surucu tarafi da degismeli."""

    def test_codes(self):
        self.assertEqual(k1.K1_IOCTL_GET_EVENTS, 0x83316004)
        self.assertEqual(k1.K1_IOCTL_GET_STATS, 0x83316008)
        self.assertEqual(k1.K1_IOCTL_CLEAR, 0x8331A00C)

    def test_ctl_code_formula(self):
        self.assertEqual(
            k1._ctl_code(k1.K1_DEVICE_TYPE, 0x801, k1.METHOD_BUFFERED, k1.FILE_READ_DATA),
            k1.K1_IOCTL_GET_EVENTS)
        self.assertEqual(
            k1._ctl_code(k1.K1_DEVICE_TYPE, 0x802, k1.METHOD_BUFFERED, k1.FILE_READ_DATA),
            k1.K1_IOCTL_GET_STATS)
        self.assertEqual(
            k1._ctl_code(k1.K1_DEVICE_TYPE, 0x803, k1.METHOD_BUFFERED, k1.FILE_WRITE_DATA),
            k1.K1_IOCTL_CLEAR)

    def test_device_type_shared(self):
        for code in (k1.K1_IOCTL_GET_EVENTS, k1.K1_IOCTL_GET_STATS, k1.K1_IOCTL_CLEAR):
            self.assertEqual((code >> 16) & 0xFFFF, k1.K1_DEVICE_TYPE)


class TestHeaderAbi(unittest.TestCase):
    """k1_client.py sabitleri machine_k1.h ile ayni olmali (tek kaynak: baslik)."""

    def setUp(self):
        if not K1_HEADER.exists():
            self.skipTest("machine_k1.h bulunamadi")

    def test_numeric_defines(self):
        defines = _header_defines()
        self.assertEqual(defines["K1_ABI_VERSION"], k1.K1_ABI_VERSION)
        self.assertEqual(defines["K1_RING_SIZE"], k1.K1_RING_SIZE)
        self.assertEqual(defines["K1_IMAGE_CHARS"], k1.K1_IMAGE_CHARS)
        self.assertEqual(defines["K1_EVENT_OFFSET"], k1.K1_EVENT_OFFSET)
        self.assertEqual(defines["K1_EVENT_SIZE"], k1.K1_EVENT_SIZE)
        self.assertEqual(defines["K1_DEVICE_TYPE"], k1.K1_DEVICE_TYPE)

    def test_event_type_enum(self):
        types = _header_event_types()
        self.assertEqual(types["NONE"], 0)
        self.assertEqual(types["PROCESS_CREATE"], k1.K1_EVENT_PROCESS_CREATE)
        self.assertEqual(types["PROCESS_EXIT"], k1.K1_EVENT_PROCESS_EXIT)
        self.assertEqual(types["THREAD_CREATE"], k1.K1_EVENT_THREAD_CREATE)
        self.assertEqual(types["THREAD_EXIT"], k1.K1_EVENT_THREAD_EXIT)
        self.assertEqual(types["IMAGE_LOAD"], k1.K1_EVENT_IMAGE_LOAD)


class TestDecode(unittest.TestCase):

    def _entry(self, **kw):
        e = k1.K1EventEntry()
        for key, val in kw.items():
            setattr(e, key, val)
        return bytes(e)

    def test_empty(self):
        self.assertEqual(k1.decode_batch(b""), [])
        self.assertEqual(k1.decode_batch(b"\x00" * 4), [])

    def test_two_events(self):
        buf = struct.pack("<II", 2, 7)
        buf += self._entry(Time=116444736000000000, Type=k1.K1_EVENT_PROCESS_CREATE,
                           ProcessId=1234, ParentProcessId=4, Image=r"C:\x\a.exe")
        buf += self._entry(Time=116444736000000000 + 10_000_000, Type=k1.K1_EVENT_IMAGE_LOAD,
                           ProcessId=1234, ImageBase=0x140000000, ImageSize=0x9000,
                           Image=r"C:\x\mod.dll")
        events = k1.decode_batch(buf)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["kind"], "k1_process_create")
        self.assertEqual(events[0]["pid"], 1234)
        self.assertEqual(events[0]["image"], r"C:\x\a.exe")
        self.assertEqual(events[0]["t"], 0.0)
        self.assertEqual(events[1]["kind"], "k1_image_load")
        self.assertEqual(events[1]["image_size"], 0x9000)
        self.assertEqual(events[1]["t"], 1.0)

    def test_count_clamped_to_buffer(self):
        # Count 5 dese de tamponda 1 olay var: fazlasini okuma.
        buf = struct.pack("<II", 5, 0)
        buf += self._entry(Type=k1.K1_EVENT_THREAD_CREATE, ProcessId=1, ThreadId=2)
        events = k1.decode_batch(buf)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "k1_thread_create")
        self.assertEqual(events[0]["tid"], 2)

    def test_partial_header(self):
        self.assertEqual(k1.decode_batch(b"\x01\x00\x00"), [])

    def test_truncated_tail_ignored(self):
        # Count 2 ama ikinci olay yarim: yalnizca tam olan okunur.
        buf = struct.pack("<II", 2, 0)
        buf += self._entry(Type=k1.K1_EVENT_PROCESS_EXIT, ProcessId=9)
        buf += b"\x00" * 100
        events = k1.decode_batch(buf)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "k1_process_exit")

    def test_unknown_kind(self):
        buf = struct.pack("<II", 1, 0) + self._entry(Type=99)
        self.assertEqual(k1.decode_batch(buf)[0]["kind"], "k1_unknown_99")

    def test_all_event_types_mapped(self):
        self.assertEqual(len(k1.K1_EVENT_KINDS), 5)
        for value in (k1.K1_EVENT_PROCESS_CREATE, k1.K1_EVENT_PROCESS_EXIT,
                      k1.K1_EVENT_THREAD_CREATE, k1.K1_EVENT_THREAD_EXIT,
                      k1.K1_EVENT_IMAGE_LOAD):
            self.assertTrue(k1.K1_EVENT_KINDS[value].startswith("k1_"))

    def test_batch_struct_roundtrip(self):
        # ctypes yapisi -> ham bayt -> decode: alan ofsetleri decode ile ayni.
        batch = k1.K1EventBatch()
        batch.Count = 1
        batch.Dropped = 3
        batch.Events[0].Type = k1.K1_EVENT_IMAGE_LOAD
        batch.Events[0].ProcessId = 77
        batch.Events[0].Image = r"C:\x\y.dll"
        events = k1.decode_batch(bytes(batch))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "k1_image_load")
        self.assertEqual(events[0]["pid"], 77)
        self.assertEqual(events[0]["image"], r"C:\x\y.dll")

    def test_filetime(self):
        self.assertEqual(k1.filetime_to_epoch(0), 0.0)
        self.assertEqual(k1.filetime_to_epoch(116444736000000000), 0.0)
        self.assertEqual(k1.filetime_to_epoch(116444736000000000 + 10_000_000), 1.0)
        self.assertLess(k1.filetime_to_epoch(1), 0)


class TestClientGraceful(unittest.TestCase):
    """Surucu yoksa/yetki yoksa istemci sessizce kullanilamaz olmali."""

    def test_closed_client_inert(self):
        client = k1.K1Client()
        self.assertFalse(client.is_open)
        self.assertEqual(client.get_events(), [])
        self.assertIsNone(client.get_stats())
        self.assertFalse(client.clear())
        client.close()

    def test_no_driver_no_crash(self):
        client = k1.K1Client()
        opened = client.open()
        self.assertIsInstance(opened, bool)
        if not opened:
            self.assertIsNotNone(client.last_error)
            self.assertEqual(client.get_events(), [])
            self.assertIsNone(client.get_stats())
            self.assertFalse(client.clear())
        else:
            # Surucu yuklu bir makinede calisiyorsa en azindan calismali.
            self.assertIsInstance(client.get_events(), list)
            client.clear()
        client.close()
        client.close()  # ikinci kez guvenli


class TestNodeEvent(unittest.TestCase):
    """k1_event_to_node: ETW ile ayni event semasina donusum."""

    def test_process_create(self):
        ev = k1.k1_event_to_node(
            {"kind": "k1_process_create", "pid": 42, "ppid": 4, "tid": 0,
             "image": r"C:\a\b.exe", "image_base": 0, "image_size": 0},
            t="2026-12-19 08:30:00")
        self.assertEqual(ev["t"], "2026-12-19 08:30:00")
        self.assertEqual(ev["kind"], "k1_process_create")
        self.assertEqual(ev["severity"], "low")
        self.assertEqual(ev["source"], "k1")
        self.assertIn("b.exe", ev["title"])
        self.assertNotIn("k1_k1_", ev["title"])
        self.assertEqual(ev["meta"]["pid"], 42)
        self.assertEqual(ev["meta"]["ppid"], 4)

    def test_image_load_temp_medium(self):
        ev = k1.k1_event_to_node({"kind": "k1_image_load", "pid": 1,
                                  "image": r"C:\Users\x\AppData\Local\Temp\y.dll"})
        self.assertEqual(ev["severity"], "medium")

    def test_image_load_normal_info(self):
        ev = k1.k1_event_to_node({"kind": "k1_image_load", "pid": 1,
                                  "image": r"C:\Windows\System32\ntdll.dll"})
        self.assertEqual(ev["severity"], "info")
        self.assertIn("0x0", ev["detail"])

    def test_thread_kind(self):
        ev = k1.k1_event_to_node({"kind": "k1_thread_create", "pid": 1, "tid": 2})
        self.assertEqual(ev["kind"], "k1_thread_create")
        self.assertEqual(ev["meta"]["tid"], 2)
        self.assertTrue(ev["t"])  # bos olmayan zaman damgasi

    def test_detail_truncated_to_260(self):
        ev = k1.k1_event_to_node({"kind": "k1_image_load", "pid": 1, "image": "x" * 500})
        self.assertLessEqual(len(ev["detail"]), 260)

    def test_exit_without_image_uses_pid_in_title(self):
        ev = k1.k1_event_to_node({"kind": "k1_process_exit", "pid": 321})
        self.assertEqual(ev["severity"], "info")
        self.assertIn("321", ev["title"])


if __name__ == "__main__":
    unittest.main()
