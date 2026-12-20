"""MuMu 內建截圖／觸控介面（nemu.py）與 Device 退回 adb 的單元測試（用假 DLL，不需要模擬器）。"""
from __future__ import annotations

import ctypes
import io
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from ai_game_tester import device, mumu, nemu

_RealNemu = nemu.Nemu   # 測試裡會 patch 掉 nemu.Nemu，這裡留住原本的類別


class FakeLib:
    """模仿 external_renderer_ipc.dll：畫面是 RGBA、上下顛倒；觸控記錄成事件。"""

    def __init__(self, w=8, h=6, connect_ok=True):
        self.connect_ok = connect_ok
        self.set_size(w, h)
        self.events: list[tuple] = []
        self.connected_with: list[tuple] = []
        self.disconnected = False
        self.fail_touch = False
        self.fail_capture = False
        self._lock = threading.Lock()

    def set_size(self, w, h):
        self.w, self.h = w, h
        self.frame = (np.arange(h * w * 4) % 251).astype(np.uint8).reshape(h, w, 4)

    def expected(self):
        return self.frame[::-1, :, :3]

    def nemu_connect(self, root, index):
        self.connected_with.append((root, index))
        return 7 if self.connect_ok else 0

    def nemu_disconnect(self, handle):
        self.disconnected = True

    def nemu_capture_display(self, handle, display, size, pw, ph, buf):
        if self.fail_capture:
            return -1
        pw._obj.value, ph._obj.value = self.w, self.h
        need = self.w * self.h * 4
        if buf is None or size == 0:
            return 0
        if size < need:
            return 1
        ctypes.memmove(buf, self.frame.tobytes(), need)
        return 0

    def nemu_input_event_finger_touch_down(self, handle, display, finger, x, y):
        with self._lock:
            self.events.append(("down", finger, x, y))
        return -1 if self.fail_touch else 0

    def nemu_input_event_finger_touch_up(self, handle, display, finger):
        with self._lock:
            self.events.append(("up", finger))
        return 0


class TestNemu(unittest.TestCase):
    def test_capture_flips_and_drops_alpha(self):
        lib = FakeLib()
        n = nemu.Nemu(2, lib=lib)
        img = n.capture()
        self.assertEqual(img.shape, (6, 8, 3))
        np.testing.assert_array_equal(img, lib.expected())
        self.assertEqual((n.w, n.h), (8, 6))

    def test_capture_follows_rotation(self):
        lib = FakeLib(8, 6)
        n = nemu.Nemu(2, lib=lib)
        n.capture()
        lib.set_size(6, 8)                    # 轉成直向／改解析度
        img = n.capture()
        self.assertEqual(img.shape, (8, 6, 3))
        np.testing.assert_array_equal(img, lib.expected())

    def test_capture_failure_raises(self):
        lib = FakeLib()
        lib.fail_capture = True
        with self.assertRaises(nemu.NemuError):
            nemu.Nemu(2, lib=lib).capture()

    def test_png_roundtrip(self):
        lib = FakeLib()
        png = nemu.Nemu(2, lib=lib).png()
        self.assertTrue(png.startswith(b"\x89PNG"))
        np.testing.assert_array_equal(np.asarray(Image.open(io.BytesIO(png))), lib.expected())

    def test_connect_failure(self):
        with self.assertRaises(nemu.NemuError):
            nemu.Nemu(2, lib=FakeLib(connect_ok=False))

    def test_connect_uses_given_index_only(self):
        lib = FakeLib()
        nemu.Nemu("2", lib=lib)
        self.assertEqual([i for _, i in lib.connected_with], [2])

    def test_tap(self):
        lib = FakeLib()
        nemu.Nemu(2, lib=lib).tap(100, 200, ms=20)
        self.assertEqual(lib.events[0], ("down", 1, 100, 200))
        self.assertEqual(lib.events[-1], ("up", 1))
        self.assertTrue(all(e[1] == 1 for e in lib.events))

    def test_swipe_interpolates_to_target(self):
        lib = FakeLib()
        nemu.Nemu(2, lib=lib).swipe(0, 0, 100, 50, ms=50, step_ms=10)
        downs = [e for e in lib.events if e[0] == "down"]
        self.assertEqual(downs[0][2:], (0, 0))
        self.assertEqual(downs[-1][2:], (100, 50))
        xs = [d[2] for d in downs]
        self.assertEqual(xs, sorted(xs))
        self.assertEqual(len(downs), 6)       # 按下 + 5 次移動
        self.assertEqual(lib.events[-1], ("up", 1))

    def test_multi_touch_uses_separate_fingers(self):
        lib = FakeLib()
        n = nemu.Nemu(2, lib=lib)
        th = n.swipe_async(10, 10, 60, 10, ms=200)   # 例如按住搖桿
        time.sleep(0.05)
        n.tap(500, 300, ms=20)                       # 同時放技能
        th.join(2)
        fingers = {e[1] for e in lib.events}
        self.assertEqual(fingers, {1, 2})
        tap_down = next(e for e in lib.events if e[0] == "down" and e[2:] == (500, 300))
        self.assertEqual(tap_down[1], 2)
        self.assertEqual(sum(1 for e in lib.events if e[0] == "up"), 2)
        self.assertEqual(n._fingers, set())

    def test_touch_error_releases_finger(self):
        lib = FakeLib()
        lib.fail_touch = True
        n = nemu.Nemu(2, lib=lib)
        with self.assertRaises(nemu.NemuError):
            n.tap(1, 1)
        self.assertEqual(lib.events[-1], ("up", 1))
        self.assertEqual(n._fingers, set())

    def test_close_releases_held_fingers(self):
        lib = FakeLib()
        n = nemu.Nemu(2, lib=lib)
        f = n._finger()
        n._down(f, 5, 5)
        n.close()
        self.assertIn(("up", f), lib.events)
        self.assertTrue(lib.disconnected)
        with self.assertRaises(nemu.NemuError):
            n.capture()

    def test_find_dll_layouts(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            mgr = root / "nx_main" / "MuMuManager.exe"
            self.assertIsNone(nemu.find_dll(mgr))
            self.assertIsNone(nemu.find_dll(None))
            dev_dll = root / "nx_device" / "15.0" / "shell" / "sdk" / nemu.DLL_NAME
            dev_dll.parent.mkdir(parents=True)
            dev_dll.touch()
            self.assertEqual(nemu.find_dll(mgr), dev_dll)
            main_dll = root / "nx_main" / "sdk" / nemu.DLL_NAME          # MuMu 國際版優先
            main_dll.parent.mkdir(parents=True)
            main_dll.touch()
            self.assertEqual(nemu.find_dll(mgr), main_dll)
        with tempfile.TemporaryDirectory() as d:                           # MuMu 12
            mgr = Path(d) / "shell" / "MuMuManager.exe"
            dll = Path(d) / "shell" / "sdk" / nemu.DLL_NAME
            dll.parent.mkdir(parents=True)
            dll.touch()
            self.assertEqual(nemu.find_dll(mgr), dll)


def _png(arr: np.ndarray) -> bytes:
    bio = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(arr)).save(bio, "PNG")
    return bio.getvalue()


class TestDeviceFastPath(unittest.TestCase):
    def setUp(self):
        self.lib = FakeLib(64, 32)
        self.shell_cmds: list[str] = []
        self.adb_shots = 0
        patches = [
            mock.patch.object(device.Device, "shell", lambda s, cmd, **k: self.shell_cmds.append(cmd) or ""),
            mock.patch.object(device.Device, "_adb_screenshot", self._adb_shot),
            mock.patch.dict(os.environ, {"AGT_NO_NEMU": ""}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.adb_frame = self.lib.expected()

    def _adb_shot(self, _self=None):
        self.adb_shots += 1
        return _png(self.adb_frame)

    def _dev(self, index="2", own=True):
        d = device.Device("127.0.0.1:16448", index=index, log=lambda m: None)
        p1 = mock.patch.object(mumu, "is_own", lambda i: own)
        p2 = mock.patch.object(nemu, "Nemu", lambda idx, mgr: _RealNemu(idx, lib=self.lib))
        for p in (p1, p2):
            p.start()
            self.addCleanup(p.stop)
        return d

    def test_no_index_never_uses_dll(self):
        d = device.Device("127.0.0.1:5555")
        with mock.patch.object(mumu, "is_own", side_effect=AssertionError("不該查")):
            self.assertIsNone(d.fast())
            d.tap(1, 2)
        self.assertEqual(self.shell_cmds, ["input tap 1 2"])

    def test_not_own_instance_never_connects(self):
        d = device.Device("127.0.0.1:16384", index="0", log=lambda m: None)
        with mock.patch.object(mumu, "is_own", return_value=False), \
                mock.patch.object(nemu, "Nemu", side_effect=AssertionError("不可連使用者的實例")):
            self.assertIsNone(d.fast())
            d.tap(3, 4)
            self.assertIsNone(d.fast())          # 永久停用，不會再試
        self.assertEqual(d._nemu_state, "off")
        self.assertEqual(self.shell_cmds, ["input tap 3 4"])

    def test_env_disables(self):
        with mock.patch.dict(os.environ, {"AGT_NO_NEMU": "1"}):
            d = self._dev()
        self.assertIsNone(d.fast())

    def test_own_instance_uses_dll(self):
        d = self._dev()
        np.testing.assert_array_equal(d.screenshot_array(), self.lib.expected())
        self.assertTrue(d.screenshot_png().startswith(b"\x89PNG"))
        d.tap(10, 20)
        d.long_press(5, 6, ms=20)
        d.swipe(0, 0, 30, 0, ms=20)
        self.assertEqual(self.shell_cmds, [])                # 都沒走 adb input
        self.assertIn(("down", 1, 10, 20), self.lib.events)
        self.assertEqual(self.adb_shots, 1)                  # 只有連線時比對身分用了一次 adb 截圖
        d.close()
        self.assertTrue(self.lib.disconnected)

    def test_background_swipe_is_concurrent(self):
        d = self._dev()
        t0 = time.perf_counter()
        d.swipe(0, 0, 50, 0, ms=300, background=True)
        self.assertLess(time.perf_counter() - t0, 0.2)
        d.tap(9, 9)
        time.sleep(0.4)
        self.assertEqual({e[1] for e in self.lib.events}, {1, 2})

    def test_mismatched_screen_falls_back_and_retries_later(self):
        self.adb_frame = 255 - self.lib.expected()           # adb 看到的是別的畫面
        d = self._dev()
        d.tap(1, 1)
        self.assertEqual(self.shell_cmds, ["input tap 1 1"])
        self.assertTrue(self.lib.disconnected)
        self.assertEqual(d._nemu_state, "unknown")
        self.assertGreater(d._nemu_retry_at, time.time())
        self.adb_frame = self.lib.expected()
        d._nemu_retry_at = 0
        d.tap(2, 2)
        self.assertEqual(self.shell_cmds, ["input tap 1 1"])  # 重試成功，第二次改走 DLL
        self.assertIn(("down", 1, 2, 2), self.lib.events)

    def test_verify_tolerates_fast_changing_screen(self):
        """對戰中畫面一直變：adb 截圖（半秒）跟 DLL 截圖前那張對不上，但跟之後那張對得上 → 仍算同一台。"""
        frames = [255 - self.lib.expected(), self.lib.expected()]
        calls = {"n": 0}
        real_capture = self.lib.nemu_capture_display

        def changing(handle, display, size, pw, ph, buf):
            r = real_capture(handle, display, size, pw, ph, buf)
            if buf is not None and size:
                f = frames[calls["n"] % 2]
                calls["n"] += 1
                ctypes.memmove(buf, np.ascontiguousarray(np.concatenate(
                    [f[::-1], np.full(f.shape[:2] + (1,), 255, np.uint8)], axis=2)).tobytes(), len(f.tobytes()) // 3 * 4)
            return r
        self.lib.nemu_capture_display = changing
        d = self._dev()
        self.assertIsNotNone(d.fast())
        self.assertEqual(self.adb_shots, 1)

    def test_runtime_error_falls_back_to_adb(self):
        d = self._dev()
        d.tap(1, 1)
        self.lib.fail_touch = True
        d.tap(7, 8)                                          # 這次 DLL 失敗 → 同一次改用 adb
        self.assertEqual(self.shell_cmds, ["input tap 7 8"])
        self.lib.fail_capture = True
        np.testing.assert_array_equal(d.screenshot_array(), self.adb_frame)


if __name__ == "__main__":
    unittest.main()
