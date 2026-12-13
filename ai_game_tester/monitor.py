"""即時監看 logcat：閃退（Java／原生）、ANR、行程死亡、低記憶體被殺、遊戲自己的錯誤訊息。"""
from __future__ import annotations

import collections
import re
import threading
import time

from .device import Device


class LogMonitor(threading.Thread):
    def __init__(self, dev: Device, pkg: str, on_event, error_patterns: list[str] | None = None,
                 get_pid=None):
        super().__init__(daemon=True)
        self.dev, self.pkg, self.on_event = dev, pkg, on_event
        self.patterns = [p.lower() for p in (error_patterns or [])]
        self.get_pid = get_pid or (lambda: None)
        self.buffer: collections.deque[str] = collections.deque(maxlen=500)
        self.stop_event = threading.Event()
        self.proc = None
        self._seen: dict[str, float] = {}
        self._crash_lines: list[str] | None = None
        self._crash_deadline = 0.0

    def stop(self):
        self.stop_event.set()
        if self.proc:
            try:
                self.proc.kill()
            except OSError:
                pass

    def tail(self, n: int = 200) -> list[str]:
        return list(self.buffer)[-n:]

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.proc = self.dev.popen("logcat", "-v", "threadtime", "-T", "1")
                for raw in self.proc.stdout:
                    if self.stop_event.is_set():
                        break
                    self._line(raw.decode("utf-8", errors="replace").rstrip())
            except Exception:   # noqa: BLE001
                pass
            self.stop_event.wait(2)   # adb 斷線 → 重連

    # ---------- 判斷 ----------

    def _emit(self, kind: str, line: str, context: list[str] | None = None, key: str | None = None,
              cooldown: float = 30):
        key = key or kind + ":" + re.sub(r"\d+", "#", line)[-120:]
        now = time.time()
        if now - self._seen.get(key, 0) < cooldown:
            return
        self._seen[key] = now
        self.on_event({"kind": kind, "line": line, "context": context or self.tail(80), "time": now})

    def _is_game_line(self, line: str) -> bool:
        """這行 log 是不是遊戲行程發出的。
        libc 的 Fatal signal 行只寫行程名稱的最後 15 個字（例如 "(redpixeldungeon)"），
        所以除了完整套件名稱，也比對 pid 欄位和截斷後的名稱。"""
        if self.pkg in line or f"({self.pkg[-15:]})" in line:
            return True
        pid = self.get_pid()
        cols = line.split()
        return bool(pid and len(cols) > 3 and cols[2] == str(pid))

    def _line(self, line: str):
        self.buffer.append(line)
        low = line.lower()
        pkg = self.pkg

        # 收集閃退堆疊（FATAL EXCEPTION 後面幾十行）
        if self._crash_lines is not None:
            self._crash_lines.append(line)
            if time.time() > self._crash_deadline or len(self._crash_lines) > 60:
                lines, self._crash_lines = self._crash_lines, None
                self._emit("crash", lines[0], lines + ["", "---- 前後 log ----"] + self.tail(60),
                           key="crash:" + lines[0][-80:], cooldown=10)
            return

        if "FATAL EXCEPTION" in line or ("AndroidRuntime" in line and f"Process: {pkg}" in line):
            self._crash_lines = [line]
            self._crash_deadline = time.time() + 1.5
            return
        if "Fatal signal" in line and self._is_game_line(line):
            self._emit("native_crash", line, cooldown=10)
            return
        if f"ANR in {pkg}" in line:
            self._emit("anr", line, cooldown=20)
            return
        if ("lowmemorykiller" in low or "lmkd" in low) and pkg in line:
            self._emit("oom_kill", line, cooldown=20)
            return
        if f"Process {pkg} (pid" in line and "has died" in line:
            self._emit("died", line, cooldown=10)
            return
        if self.patterns:
            pid = self.get_pid()
            cols = line.split()
            from_game = (pid and len(cols) > 3 and cols[2] == str(pid)) or pkg.split(".")[-1] in low
            # 警告等級的記錄不算錯誤：logcat 等級 V/D/W，或遊戲自己標成 Warning（Roblox 全用 I 等級輸出）
            level = cols[4] if len(cols) > 4 else ""
            msg = line.split(": ", 1)[-1].lower()
            is_warning = level in ("V", "D", "W") or "warning" in msg
            if from_game and not is_warning:
                for p in self.patterns:
                    if p in low:
                        self._emit("game_error", line, cooldown=60)
                        break
