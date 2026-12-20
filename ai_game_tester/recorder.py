"""把模擬器畫面錄成 mp4（用 MuMu 內建介面截圖，沒有 adb screenrecord 3 分鐘的上限）。

影片長度等於實際經過的時間：截圖跟不上設定的 fps 時會重複上一格補足。
畫面轉向（直↔橫）時會另開一個檔案。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import numpy as np


class Recorder:
    def __init__(self, capture, path: str | Path, fps: float = 20, long_side: int = 1280, clock=time.perf_counter):
        self.capture, self.path, self.fps, self.long_side = capture, Path(path), fps, long_side
        self.clock = clock
        self.files: list[Path] = []
        self.frames = 0
        self.error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "Recorder":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(target=self._run, daemon=True, name="recorder")
        self._thread.start()
        return self

    def stop(self, timeout: float = 10) -> list[Path]:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)
        return self.files

    def _size(self, img: np.ndarray) -> tuple[int, int]:
        h, w = img.shape[:2]
        s = self.long_side / max(w, h)
        return max(2, round(w * s) // 2 * 2), max(2, round(h * s) // 2 * 2)

    def _run(self) -> None:
        import cv2
        writer, size, t0 = None, None, self.clock()
        try:
            while not self._stop.is_set():
                img = self.capture()
                cur = self._size(img)
                if writer is None or cur != size:
                    if writer:
                        writer.release()
                    size = cur
                    p = self.path if not self.files else self.path.with_name(
                        f"{self.path.stem}_{len(self.files)}{self.path.suffix}")
                    writer = cv2.VideoWriter(str(p), cv2.VideoWriter_fourcc(*"mp4v"), self.fps, size)
                    if not writer.isOpened():
                        raise RuntimeError(f"無法建立影片檔 {p}")
                    self.files.append(p)
                frame = cv2.cvtColor(cv2.resize(img, size, interpolation=cv2.INTER_AREA), cv2.COLOR_RGB2BGR)
                due = int((self.clock() - t0) * self.fps) + 1
                while self.frames < due:
                    writer.write(frame)
                    self.frames += 1
                wait = t0 + self.frames / self.fps - self.clock()
                if wait > 0:
                    self._stop.wait(wait)
        except Exception as e:   # noqa: BLE001
            self.error = str(e)
        finally:
            if writer:
                writer.release()
