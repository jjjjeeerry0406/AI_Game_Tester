"""MuMu 內建的截圖／觸控介面（external_renderer_ipc.dll，俗稱 nemu IPC）。

這個 DLL 隨 MuMu 一起安裝，直接從模擬器讀畫面、送觸控，不經過 adb：
  - 截圖約 5 ms／張（adb screencap 約 500 ms）
  - 觸控約 10 ms／次（adb input 約 300 ms），而且支援真正的多指
  - 座標以「目前方向」的畫面為準（橫向遊戲就是橫向座標），旋轉換算 DLL 會處理

Device 會在自己的 MuMu 實例上優先用它，失敗時自動退回 adb。
只支援 Windows 上的 MuMu；其他模擬器、實體手機一律走 adb。
"""
from __future__ import annotations

import ctypes
import io
import os
import threading
import time
from pathlib import Path

import numpy as np

DLL_NAME = "external_renderer_ipc.dll"
MAX_FINGERS = 10
_lib_cache: dict[str, object] = {}
_lib_lock = threading.Lock()


class NemuError(RuntimeError):
    pass


class NemuDllMissing(NemuError):
    """找不到 DLL：這台電腦沒有 MuMu 或版本太舊，重試也沒用。"""


def disabled() -> bool:
    """設定環境變數 AGT_NO_NEMU=1 可以強制全部改走 adb。"""
    return os.environ.get("AGT_NO_NEMU", "").strip() not in ("", "0")


def find_dll(manager: Path | None) -> Path | None:
    """依 MuMuManager.exe 的位置找 DLL（MuMu 國際版在 nx_main\\sdk，MuMu 12 在 shell\\sdk）。"""
    if manager is None:
        return None
    base = Path(manager).parent
    cands = [base / "sdk" / DLL_NAME, base.parent / "shell" / "sdk" / DLL_NAME]
    cands += sorted((base.parent / "nx_device").glob(f"*/shell/sdk/{DLL_NAME}"))
    return next((p for p in cands if p.exists()), None)


def _load(path: Path):
    key = str(path)
    with _lib_lock:
        if key in _lib_cache:
            return _lib_cache[key]
        lib = ctypes.CDLL(key)
        i, p = ctypes.c_int, ctypes.POINTER(ctypes.c_int)
        lib.nemu_connect.argtypes = [ctypes.c_wchar_p, i]
        lib.nemu_connect.restype = i
        lib.nemu_disconnect.argtypes = [i]
        lib.nemu_disconnect.restype = None
        lib.nemu_capture_display.argtypes = [i, ctypes.c_uint, i, p, p, ctypes.c_void_p]
        lib.nemu_capture_display.restype = i
        lib.nemu_input_event_finger_touch_down.argtypes = [i, i, i, i, i]
        lib.nemu_input_event_finger_touch_down.restype = i
        lib.nemu_input_event_finger_touch_up.argtypes = [i, i, i]
        lib.nemu_input_event_finger_touch_up.restype = i
        _lib_cache[key] = lib
        return lib


class Nemu:
    """連到一台 MuMu 實例（用實例編號）。thread-safe；用完記得 close()。"""

    def __init__(self, index: int | str, manager: Path | None = None, lib=None, display: int = 0):
        self.index = int(index)
        self.display = display
        if lib is None:
            dll = find_dll(manager)
            if dll is None:
                raise NemuDllMissing(f"找不到 {DLL_NAME}（MuMu 版本太舊或不是 MuMu）")
            lib = _load(dll)
            roots = [str(Path(manager).parent.parent), str(Path(manager).parent)]
        else:
            roots = [str(Path(manager).parent.parent) if manager else ""]
        self.lib = lib
        self._lock = threading.Lock()
        self._fingers: set[int] = set()
        self._buf = None
        self.w = self.h = 0
        self.handle = 0
        for root in roots:
            self.handle = lib.nemu_connect(root, self.index)
            if self.handle:
                break
        if not self.handle:
            raise NemuError(f"nemu_connect 失敗（mumu-{self.index} 沒開，或 DLL 不相容）")

    def close(self) -> None:
        with self._lock:
            if self.handle:
                for f in list(self._fingers):
                    self.lib.nemu_input_event_finger_touch_up(self.handle, self.display, f)
                self._fingers.clear()
                self.lib.nemu_disconnect(self.handle)
                self.handle = 0

    # ---------- 畫面 ----------

    def _query_size(self) -> None:
        w, h = ctypes.c_int(), ctypes.c_int()
        r = self.lib.nemu_capture_display(self.handle, self.display, 0, ctypes.byref(w), ctypes.byref(h), None)
        if r != 0 or w.value <= 0 or h.value <= 0:
            raise NemuError(f"取得畫面大小失敗（ret={r}）")
        self.w, self.h = w.value, h.value
        self._buf = (ctypes.c_ubyte * (self.w * self.h * 4))()

    def capture(self) -> np.ndarray:
        """目前畫面，RGB、shape (高, 寬, 3)。轉向或改解析度時會自動重抓大小。"""
        with self._lock:
            if not self.handle:
                raise NemuError("已中斷連線")
            for attempt in range(2):
                if self._buf is None or attempt:
                    self._query_size()
                w, h = ctypes.c_int(self.w), ctypes.c_int(self.h)
                r = self.lib.nemu_capture_display(self.handle, self.display, len(self._buf),
                                                  ctypes.byref(w), ctypes.byref(h), self._buf)
                if r == 0 and (w.value, h.value) == (self.w, self.h):
                    a = np.frombuffer(self._buf, np.uint8).reshape(self.h, self.w, 4)
                    return np.ascontiguousarray(a[::-1, :, :3])   # DLL 給的是 RGBA、上下顛倒
            raise NemuError(f"截圖失敗（ret={r}）")

    def png(self) -> bytes:
        from PIL import Image
        bio = io.BytesIO()
        Image.fromarray(self.capture()).save(bio, "PNG", compress_level=1)
        return bio.getvalue()

    # ---------- 觸控（每個手勢自動分配一根手指，所以可以同時進行） ----------

    def _finger(self) -> int:
        with self._lock:
            for f in range(1, MAX_FINGERS + 1):
                if f not in self._fingers:
                    self._fingers.add(f)
                    return f
        raise NemuError("同時觸控的手指太多")

    def _down(self, f: int, x, y) -> None:
        with self._lock:
            r = self.lib.nemu_input_event_finger_touch_down(self.handle, self.display, f, int(x), int(y))
        if r != 0:
            raise NemuError(f"觸控失敗（ret={r}）")

    def _up(self, f: int) -> None:
        with self._lock:
            self._fingers.discard(f)
            if self.handle:
                self.lib.nemu_input_event_finger_touch_up(self.handle, self.display, f)

    def tap(self, x, y, ms: int = 40) -> None:
        self.swipe(x, y, x, y, ms)

    def swipe(self, x1, y1, x2, y2, ms: int = 300, step_ms: int = 10, hold_ms: int = 0) -> None:
        """按下 → 每 step_ms 移動一點 →（在終點停 hold_ms）→ 放開。起終點相同就是長按。

        卡牌類遊戲（如皇室戰爭）要手指在放開前於終點停一下，才會認定落點。"""
        f = self._finger()
        try:
            self._down(f, x1, y1)
            n = max(1, int(ms) // step_ms)
            t0 = time.perf_counter()
            for i in range(1, n + 1):
                delay = t0 + ms / 1000 * i / n - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
                if (x1, y1) != (x2, y2) or i == n:
                    self._down(f, x1 + (x2 - x1) * i / n, y1 + (y2 - y1) * i / n)
            end = time.perf_counter() + hold_ms / 1000
            while time.perf_counter() < end:
                time.sleep(min(step_ms / 1000, max(0.0, end - time.perf_counter())))
                self._down(f, x2, y2)
        finally:
            self._up(f)

    def swipe_async(self, x1, y1, x2, y2, ms: int = 300) -> threading.Thread:
        """在背景執行滑動（例如按住搖桿），同時還能點其他地方。"""
        t = threading.Thread(target=self.swipe, args=(x1, y1, x2, y2, ms), daemon=True)
        t.start()
        return t
