"""adb 包裝：shell、截圖、觸控輸入、前景 App。

給了 MuMu 實例編號、而且是測試台自己的實例時，截圖和觸控改走 MuMu 內建介面（nemu.py），
快一百倍以上；連不上或出錯就自動退回 adb。
"""
from __future__ import annotations

import io
import subprocess
import threading
import time

import numpy as np

from . import mumu, nemu

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class AdbError(RuntimeError):
    pass


class Device:
    def __init__(self, serial: str, index: str | int | None = None, log=None):
        self.serial = serial
        self.adb_exe = mumu.adb_path()
        self.index = None if index is None else str(index)
        self._log = log or (lambda msg: None)
        self._nemu: nemu.Nemu | None = None
        self._nemu_state = "off" if self.index is None or nemu.disabled() else "unknown"
        self._nemu_lock = threading.Lock()
        self._nemu_retry_at = 0.0

    # ---------- MuMu 內建介面（快速截圖／觸控） ----------

    NEMU_RETRY_S = 30.0

    def fast(self) -> nemu.Nemu | None:
        """回傳可用的 Nemu 連線；第一次呼叫時才連線。連不上就先用 adb，30 秒後再試；
        不是測試台實例／找不到 DLL 則永久用 adb。"""
        if self._nemu_state == "on":
            return self._nemu
        if self._nemu_state != "unknown" or time.time() < self._nemu_retry_at:
            return None
        with self._nemu_lock:
            if self._nemu_state == "unknown" and time.time() >= self._nemu_retry_at:
                try:
                    self._nemu = self._connect_nemu()
                    self._nemu_state = "on"
                    self._log(f"截圖／觸控改用 MuMu 內建介面（{self._nemu.w}x{self._nemu.h}）")
                except (PermissionError, nemu.NemuDllMissing) as e:
                    self._nemu_state = "off"
                    self._log(f"不使用 MuMu 內建介面：{e}")
                except Exception as e:   # noqa: BLE001
                    self._nemu = None
                    self._nemu_retry_at = time.time() + self.NEMU_RETRY_S
                    self._log(f"MuMu 內建介面暫時無法使用，先用 adb：{e}")
        return self._nemu if self._nemu_state == "on" else None

    def _connect_nemu(self) -> nemu.Nemu:
        n = self._nemu_open()
        try:
            self._verify_same_device(n)
        except Exception:
            n.close()
            raise
        return n

    def _nemu_open(self) -> nemu.Nemu:
        # 隔離：只有測試台自己建立的實例才會連（使用者自己的 MuMu 實例絕不碰）
        if not mumu.is_own(self.index):
            raise PermissionError(f"mumu-{self.index} 不是測試台的實例")
        return nemu.Nemu(self.index, mumu.manager())

    def _verify_same_device(self, n: nemu.Nemu) -> None:
        """確認 DLL 連到的就是這個 adb serial 的那台（比對兩邊截圖）。"""
        from PIL import Image

        def small(img):
            return np.asarray(img.convert("L").resize((64, 64)), np.float32)

        # adb 截圖要半秒，畫面變化快時（例如對戰中）DLL 只抓一張常會對不上：
        # 在 adb 截圖前後各抓一張，adb 的畫面跟其中一張夠像就算同一台
        diff = 999.0
        for _ in range(4):
            before = small(Image.fromarray(n.capture()))
            ref = small(Image.open(io.BytesIO(self._adb_screenshot())))
            after = small(Image.fromarray(n.capture()))
            diff = min(float(np.abs(before - ref).mean()), float(np.abs(after - ref).mean()))
            if diff < 20:
                return
        raise RuntimeError(f"DLL 畫面與 adb 畫面不一致（差異 {diff:.0f}），可能連到別台")

    def _nemu_failed(self, e: Exception) -> None:
        with self._nemu_lock:
            if self._nemu_state == "on":
                self._nemu_state = "unknown"
                self._nemu_retry_at = time.time() + self.NEMU_RETRY_S
                self._log(f"MuMu 內建介面出錯，先改用 adb，稍後重連：{e}")
                try:
                    self._nemu.close()
                except Exception:   # noqa: BLE001
                    pass
                self._nemu = None

    def close(self) -> None:
        with self._nemu_lock:
            if self._nemu:
                self._nemu.close()
                self._nemu = None
            self._nemu_state = "off"

    # ---------- 基本 ----------

    def adb(self, *args: str, timeout: int = 60, binary: bool = False, check: bool = True):
        r = subprocess.run([self.adb_exe, "-s", self.serial, *args], capture_output=True,
                           timeout=timeout, creationflags=_NO_WINDOW)
        if check and r.returncode != 0:
            raise AdbError(f"adb {' '.join(args)} 失敗：{r.stderr.decode(errors='replace').strip()}")
        return r.stdout if binary else r.stdout.decode("utf-8", errors="replace")

    def shell(self, cmd: str, timeout: int = 30, check: bool = False) -> str:
        return self.adb("shell", cmd, timeout=timeout, check=check)

    def is_root(self) -> bool:
        return self.shell("id -u").strip() == "0"

    def ensure_root(self) -> bool:
        """MuMu 開了 root_permission 後，還要 `adb root` 讓 adbd 以 root 執行（之後要重新 connect）。"""
        if self.is_root():
            return True
        self.adb("root", check=False, timeout=20)
        for _ in range(20):
            time.sleep(1)
            try:
                mumu.connect(self.serial)
                if self.is_root():
                    return True
            except (subprocess.TimeoutExpired, AdbError):
                pass
        return False

    def popen(self, *args: str) -> subprocess.Popen:
        return subprocess.Popen([self.adb_exe, "-s", self.serial, *args], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)

    # ---------- 畫面 ----------

    def screenshot_png(self) -> bytes:
        n = self.fast()
        if n:
            try:
                return n.png()
            except Exception as e:   # noqa: BLE001
                self._nemu_failed(e)
        return self._adb_screenshot()

    def screenshot_array(self) -> np.ndarray:
        """RGB 陣列 (高, 寬, 3)；走 MuMu 內建介面時不必編解碼 PNG，最快。"""
        n = self.fast()
        if n:
            try:
                return n.capture()
            except Exception as e:   # noqa: BLE001
                self._nemu_failed(e)
        from PIL import Image
        return np.asarray(Image.open(io.BytesIO(self._adb_screenshot())).convert("RGB"))

    def _adb_screenshot(self) -> bytes:
        data = self.adb("exec-out", "screencap -p", binary=True, timeout=30)
        if not data.startswith(b"\x89PNG"):
            raise AdbError("截圖失敗")
        return data

    def screen_size(self) -> tuple[int, int]:
        """目前方向下的畫面大小（寬, 高）。"""
        out = self.shell("wm size")
        size = out.strip().splitlines()[-1].split(":")[-1].strip()
        w, h = map(int, size.split("x"))
        rot = self.shell("dumpsys input | grep -m1 -i 'SurfaceOrientation'")
        if any(f"SurfaceOrientation: {r}" in rot for r in ("1", "3")):
            w, h = h, w
        return w, h

    # ---------- 輸入 ----------

    def _fast_input(self, fn, *args) -> bool:
        n = self.fast()
        if not n:
            return False
        try:
            getattr(n, fn)(*args)
            return True
        except Exception as e:   # noqa: BLE001
            self._nemu_failed(e)
            return False

    def tap(self, x: int, y: int) -> None:
        if not self._fast_input("tap", x, y):
            self.shell(f"input tap {int(x)} {int(y)}")

    def long_press(self, x: int, y: int, ms: int = 800) -> None:
        if not self._fast_input("swipe", x, y, x, y, ms):
            self.shell(f"input swipe {int(x)} {int(y)} {int(x)} {int(y)} {int(ms)}")

    def swipe(self, x1, y1, x2, y2, ms: int = 300, background: bool = False) -> None:
        """background=True 時不等滑動結束（走 MuMu 介面時可以同時再點別處＝多指）。"""
        if self._fast_input("swipe_async" if background else "swipe", x1, y1, x2, y2, ms):
            return
        cmd = f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}"
        self.shell(cmd + " &" if background else cmd)

    def drag(self, x1, y1, x2, y2, ms: int = 300, hold_ms: int = 150) -> None:
        """拖曳並在終點停 hold_ms 再放開（拖卡牌、拖物件用）。adb 備援時以長一點的 swipe 近似。"""
        n = self.fast()
        if n is not None:
            try:
                n.swipe(x1, y1, x2, y2, ms, hold_ms=hold_ms)
                return
            except Exception as e:
                self._nemu_failed(e)
        self.shell(f"input draganddrop {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms + hold_ms)}")

    def rapid_tap(self, x: int, y: int, count: int = 20) -> None:
        """連點（壓力測試用）。"""
        count = max(1, min(int(count), 200))
        n = self.fast()
        if n:
            try:
                for _ in range(count):
                    n.tap(x, y, 30)
                    time.sleep(0.02)
                return
            except Exception as e:   # noqa: BLE001
                self._nemu_failed(e)
        self.shell(f"for i in $(seq {count}); do input tap {int(x)} {int(y)}; done", timeout=120)

    def key(self, code: str) -> None:
        self.shell(f"input keyevent {code}")

    def text(self, s: str) -> None:
        safe = "".join(c for c in s if c.isalnum() or c in " .,!?-_")
        self.shell("input text " + safe.replace(" ", "%s"))

    # ---------- App ----------

    def is_installed(self, pkg: str) -> bool:
        return f"package:{pkg}" in self.shell(f"pm list packages {pkg}").split()

    def pid_of(self, pkg: str) -> int | None:
        out = self.shell(f"pidof {pkg}").split()
        return int(out[0]) if out and out[0].isdigit() else None

    def foreground_package(self) -> str:
        out = self.shell("dumpsys window | grep -m1 mCurrentFocus")
        # mCurrentFocus=Window{… u0 com.pkg/com.pkg.Activity}
        try:
            return out.split(" u0 ")[1].split("/")[0].strip()
        except IndexError:
            return ""

    def launch_app(self, pkg: str) -> None:
        self.shell(f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1")

    def force_stop(self, pkg: str) -> None:
        self.shell(f"am force-stop {pkg}")

    def open_uri(self, uri: str) -> None:
        self.shell(f"am start -a android.intent.action.VIEW -d '{uri}'")

    def wait_boot(self, timeout: int = 120) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if self.shell("getprop sys.boot_completed").strip() == "1":
                return
            time.sleep(2)
        raise AdbError("等待開機逾時")
