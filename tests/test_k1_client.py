"""K1 istemci/ABI testleri - surucu gerekmez, sadece stdlib.

Calistir:  python -m unittest discover -s tests -v
"""
import ctypes
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import k1_client as k1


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

    def test_batch_header(self):
        self.assertEqual(k1.K1EventBatch.Count.offset, 0)
        self.assertEqual(k1.K1EventBatch.Dropped.offset, 4)
        self.assertEqual(k1.K1EventBatch.Events.offset, k1.K1_EVENT_OFFSET)

    def test_stats_size(self):
        self.assertEqual(ctypes.sizeof(k1.K1Stats), 32)


class TestIoctl(unittest.TestCase):
    """CTL_CODE sabitleri ABI'dir; degisirse surucu tarafi da degismeli."""

    def test_codes(self):
        self.assertEqual(k1.K1_IOCTL_GET_EVENTS, 0x83316004)
        self.assertEqual(k1.K1_IOCTL_GET_STATS, 0x83316008)
        self.assertEqual(k1.K1_IOCTL_CLEAR, 0x8331A00C)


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

    def test_filetime(self):
        self.assertEqual(k1.filetime_to_epoch(0), 0.0)
        self.assertEqual(k1.filetime_to_epoch(116444736000000000), 0.0)
        self.assertEqual(k1.filetime_to_epoch(116444736000000000 + 10_000_000), 1.0)


class TestClientGraceful(unittest.TestCase):
    """Surucu yoksa/yetki yoksa istemci sessizce kullanilamaz olmali."""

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


if __name__ == "__main__":
    unittest.main()
