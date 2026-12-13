"""adb 包裝：shell、截圖、觸控輸入、前景 App。"""
from __future__ import annotations

import subprocess
import time

from . import mumu

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class AdbError(RuntimeError):
    pass


class Device:
    def __init__(self, serial: str):
        self.serial = serial
        self.adb_exe = mumu.adb_path()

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

    def tap(self, x: int, y: int) -> None:
        self.shell(f"input tap {int(x)} {int(y)}")

    def long_press(self, x: int, y: int, ms: int = 800) -> None:
        self.shell(f"input swipe {int(x)} {int(y)} {int(x)} {int(y)} {int(ms)}")

    def swipe(self, x1, y1, x2, y2, ms: int = 300, background: bool = False) -> None:
        cmd = f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}"
        self.shell(cmd + " &" if background else cmd)

    def rapid_tap(self, x: int, y: int, count: int = 20) -> None:
        """一次 adb 連線內連點（壓力測試用，比逐次呼叫快很多）。"""
        count = max(1, min(int(count), 200))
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
