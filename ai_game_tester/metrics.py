"""效能取樣：FPS／卡頓（SurfaceFlinger 畫格時間）、CPU、記憶體、網路流量。

每秒取樣一次，盡量把指令合併成一次 adb shell，減少對受測遊戲的干擾。
"""
from __future__ import annotations

import re
import statistics
import threading
import time
from dataclasses import asdict, dataclass

from .device import Device

PENDING = 9223372036854775807   # SurfaceFlinger 尚未顯示的畫格


@dataclass
class Sample:
    t: float                 # 測試開始後秒數
    fps: float
    frame_ms_p50: float
    frame_ms_max: float
    jank: int                # 這一秒內明顯卡頓的畫格數
    cpu_app: float           # 遊戲行程 CPU%（以全部核心合計為 100%）
    cpu_sys: float           # 整台 CPU%
    mem_mb: float            # 遊戲行程 PSS（無 root 時為 RSS）
    sys_avail_mb: float
    net_rx_kbs: float
    net_tx_kbs: float
    running: bool
    foreground: bool

    def to_dict(self) -> dict:
        return asdict(self)


def find_layer(dev: Device, pkg: str) -> str | None:
    """找出遊戲繪圖用的 SurfaceView 圖層名稱（Android 12～15 格式都支援）。"""
    out = dev.shell("dumpsys SurfaceFlinger --list")
    names = []
    for line in out.splitlines():
        line = line.strip()
        m = re.match(r"RequestedLayerState\{(.*?)(?: parentId=.*)?\}$", line)
        names.append(m.group(1) if m else line)
    cands = [n for n in names if pkg in n and "Background" not in n]
    for key in ("(BLAST)", "SurfaceView"):   # 優先 BLAST 圖層（真正收畫格的那層）
        hit = [n for n in cands if key in n and "SurfaceView" in n]
        if hit:
            return hit[-1]
    hit = [n for n in cands if "/" in n and not n.startswith("Bounds")]
    return hit[-1] if hit else None


class Sampler(threading.Thread):
    def __init__(self, dev: Device, pkg: str, on_sample, interval: float = 1.0):
        super().__init__(daemon=True)
        self.dev, self.pkg, self.on_sample, self.interval = dev, pkg, on_sample, interval
        self.stop_event = threading.Event()
        self.t0 = time.time()
        self.layer: str | None = None
        self._no_frames = 0
        self.last_frame_ts = 0
        self.prev_cpu: tuple[int, int, int] | None = None   # (app jiffies, total, idle)
        self.prev_net: tuple[int, int, float] | None = None
        self.pid: int | None = None
        self.fg = True
        self.n = 0
        self.frame_times: list[float] = []   # 全部畫格時間（ms），算 1% low 用

    def stop(self):
        self.stop_event.set()

    def run(self):
        while not self.stop_event.is_set():
            start = time.time()
            try:
                s = self.sample()
                if s:
                    self.on_sample(s)
            except Exception:   # noqa: BLE001 — 模擬器暫時沒回應就下一輪再試
                pass
            self.stop_event.wait(max(0.1, self.interval - (time.time() - start)))

    # ---------- 取樣 ----------

    def sample(self) -> Sample | None:
        self.n += 1
        if self.n % 5 == 1 or self.pid is None:
            self.pid = self.dev.pid_of(self.pkg)
        if self.n % 3 == 1:
            self.fg = self.dev.foreground_package() == self.pkg
        pid = self.pid
        fps, p50, fmax, jank = self._frames() if pid else (0.0, 0.0, 0.0, 0)
        cmd = ("head -1 /proc/stat; echo @; "
               + (f"cat /proc/{pid}/stat; echo @; (grep '^Pss:' /proc/{pid}/smaps_rollup 2>/dev/null"
                  f" || grep VmRSS /proc/{pid}/status); echo @; " if pid else "echo; echo @; echo; echo @; ")
               + "grep MemAvailable /proc/meminfo; echo @; cat /proc/net/dev")
        parts = self.dev.shell(cmd, timeout=15).split("@")
        if len(parts) < 5:
            return None
        cpu_app, cpu_sys = self._cpu(parts[0], parts[1])
        mem = _first_int(parts[2]) / 1024.0
        avail = _first_int(parts[3]) / 1024.0
        rx, tx = self._net(parts[4])
        if pid and not mem:      # 行程剛結束
            self.pid = None
        return Sample(round(time.time() - self.t0, 1), fps, p50, fmax, jank, cpu_app, cpu_sys,
                      round(mem, 1), round(avail, 1), rx, tx, bool(pid and mem), self.fg)

    def _frames(self) -> tuple[float, float, float, int]:
        if not self.layer or self.n % 10 == 0:
            self.layer = find_layer(self.dev, self.pkg) or self.layer
        if not self.layer:
            return 0.0, 0.0, 0.0, 0
        out = self.dev.shell(f"dumpsys SurfaceFlinger --latency '{self.layer}'", timeout=15)
        lines = out.split("\n")
        ts = []
        for line in lines[1:]:
            cols = line.split()
            if len(cols) == 3:
                v = int(cols[1])
                if 0 < v < PENDING:
                    ts.append(v)
        if not ts and len(lines) <= 2:      # 圖層換了（例如重開遊戲）→ 下次重新找
            self.layer = None
        ts.sort()
        new = [t for t in ts if t > self.last_frame_ts]
        if not new:
            # 從背景切回來時遊戲會換新圖層，舊圖層停在最後一格 → 連續 2 次沒畫格就重新找，
            # 避免讀到假的 0 FPS 而誤判凍結
            self._no_frames += 1
            if self._no_frames >= 2:
                self.layer, self._no_frames = None, 0
            return 0.0, 0.0, 0.0, 0
        self._no_frames = 0
        # 用前一個已知畫格當起點算間隔
        base = [self.last_frame_ts] if self.last_frame_ts and self.last_frame_ts > new[0] - 1e9 else []
        seq = base + new
        intervals = [(b - a) / 1e6 for a, b in zip(seq, seq[1:])]
        self.last_frame_ts = new[-1]
        span = (new[-1] - new[0]) / 1e9
        fps = (len(new) - 1) / span if span > 0.2 else float(len(new)) / self.interval
        fps = min(fps, 240.0)
        if not intervals:
            return round(fps, 1), 0.0, 0.0, 0
        self.frame_times.extend(intervals)
        if len(self.frame_times) > 200_000:
            self.frame_times = self.frame_times[-100_000:]
        med = statistics.median(intervals)
        jank = sum(1 for x in intervals if x > max(2 * med, 50))
        return round(fps, 1), round(med, 1), round(max(intervals), 1), jank

    def _cpu(self, stat_line: str, pid_stat: str) -> tuple[float, float]:
        f = stat_line.split()
        if len(f) < 5 or f[0] != "cpu":
            return 0.0, 0.0
        vals = list(map(int, f[1:]))
        total, idle = sum(vals), vals[3] + (vals[4] if len(vals) > 4 else 0)
        app = 0
        ps = pid_stat.strip()
        if ps and ")" in ps:
            rest = ps.rsplit(")", 1)[1].split()
            app = int(rest[11]) + int(rest[12])   # utime + stime
        cur = (app, total, idle)
        prev, self.prev_cpu = self.prev_cpu, cur
        if not prev or total <= prev[1]:
            return 0.0, 0.0
        dt = total - prev[1]
        cpu_app = max(0.0, (app - prev[0]) / dt * 100) if app and prev[0] else 0.0
        cpu_sys = max(0.0, 100 - (idle - prev[2]) / dt * 100)
        return round(cpu_app, 1), round(cpu_sys, 1)

    def _net(self, dev_text: str) -> tuple[float, float]:
        rx = tx = 0
        for line in dev_text.splitlines():
            if ":" not in line:
                continue
            name, data = line.split(":", 1)
            if name.strip() in ("lo",) or name.strip().startswith(("tunl", "gre", "sit", "ip6", "erspan")):
                continue
            cols = data.split()
            if len(cols) >= 9:
                rx += int(cols[0])
                tx += int(cols[8])
        now = time.time()
        prev, self.prev_net = self.prev_net, (rx, tx, now)
        if not prev or now <= prev[2]:
            return 0.0, 0.0
        dt = now - prev[2]
        return round(max(0, rx - prev[0]) / 1024 / dt, 1), round(max(0, tx - prev[1]) / 1024 / dt, 1)


def _first_int(text: str) -> int:
    m = re.search(r"\d+", text or "")
    return int(m.group()) if m else 0


def summarize(samples: list[dict], frame_times: list[float] | None = None) -> dict:
    """整段測試的效能摘要。"""
    active = [s for s in samples if s.get("running") and s.get("fps", 0) > 0]
    if not active:
        return {"samples": len(samples)}
    fps = [s["fps"] for s in active]
    cpu_rows = active[1:] or active      # 第一筆沒有前一次可比較，CPU 是 0
    out = {
        "samples": len(samples),
        "fps_avg": round(statistics.mean(fps), 1),
        "fps_min": round(min(fps), 1),
        "fps_p5": round(_pct(fps, 5), 1),
        "jank_total": sum(s.get("jank", 0) for s in active),
        "cpu_app_avg": round(statistics.mean(s["cpu_app"] for s in cpu_rows), 1),
        "cpu_app_max": round(max(s["cpu_app"] for s in cpu_rows), 1),
        "mem_peak_mb": round(max(s["mem_mb"] for s in active), 1),
        "mem_start_mb": round(active[0]["mem_mb"], 1),
        "mem_end_mb": round(active[-1]["mem_mb"], 1),
        "net_rx_avg_kbs": round(statistics.mean(s["net_rx_kbs"] for s in active), 1),
    }
    if frame_times:
        worst = sorted(frame_times)[-max(1, len(frame_times) // 100):]
        out["fps_1pct_low"] = round(1000 / statistics.mean(worst), 1)
        out["frame_ms_p99"] = round(_pct(frame_times, 99), 1)
    return out


def _pct(vals: list[float], p: float) -> float:
    v = sorted(vals)
    k = (len(v) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)
