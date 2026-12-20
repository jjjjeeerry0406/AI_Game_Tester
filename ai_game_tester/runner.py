"""一台模擬器的一次測試：啟動遊戲 → 效能取樣＋log 監看＋（Claude／隨機）操作 → 自動判定 bug → 摘要。

模式：
- ai      ：Claude 看畫面操作、探索所有功能並壓測，同時回報畫面上看到的 bug
- monkey  ：隨機壓測（不需要 Claude 憑證）
- hybrid  ：Claude 每一步之後接一段隨機壓測（覆蓋率＋強度）
"""
from __future__ import annotations

import collections
import csv
import dataclasses
import io
import json
import re
import statistics
import threading
import time
import subprocess
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from . import actions as act
from . import usage as usage_mod
from . import config, monkey, profiles
from .bugs import BugStore
from .device import AdbError, Device
from .games import Game
from .knowledge import FEATURE_STEPS, VERIFY_STEPS, GameKnowledge
from .metrics import Sample, Sampler, summarize
from .monitor import LogMonitor


@dataclass
class RunOptions:
    mode: str = "hybrid"                 # ai / monkey / hybrid
    target: str = ""                     # 例如 Roblox place ID
    duration_min: float = 30
    model: str = config.DEFAULT_MODEL
    effort: str = config.DEFAULT_EFFORT
    focus: str = ""                      # 給 Claude 的測試重點
    intensity: str = "medium"            # 隨機壓測強度
    burst_seconds: float = 8             # hybrid：每步 Claude 之後的隨機壓測秒數
    disruptive: bool = True              # 允許切背景／斷網／重開
    apply_runtime_profile: bool = True   # 套用規格的網路與背景負載


@dataclass
class Status:
    state: str = "準備中"
    step: int = 0
    elapsed: float = 0
    fps: float = 0
    cpu: float = 0
    mem: float = 0
    bugs: int = 0
    restarts: int = 0
    actions: int = 0                     # 已執行的操作數（Claude＋隨機）
    plan: str = ""
    feature: str = ""
    cost: float = 0
    coverage: dict = field(default_factory=dict)


class TestRun(threading.Thread):
    def __init__(self, index: str, serial: str, game: Game, profile_id: str | None, opts: RunOptions,
                 run_dir: Path, log=print, knowledge: GameKnowledge | None = None):
        super().__init__(daemon=True)
        # 同一次工作階段的所有實例共用同一份知識庫（分工、重現驗證都靠它）
        self.knowledge = knowledge or GameKnowledge(game.package, opts.target, game.name)
        self.run_id = Path(run_dir).name
        self.assignment: dict | None = None
        # 遊戲預設：沒填測試重點就用遊戲的預設任務；不允許干擾性操作的遊戲一律關掉
        opts = dataclasses.replace(opts, focus=opts.focus.strip() or game.default_focus,
                                   disruptive=opts.disruptive and game.allow_disruptive)
        self.index, self.serial, self.game, self.opts = str(index), serial, game, opts
        self.profile = profiles.PROFILES.get(profile_id or "")
        self.name_ = f"mumu-{index}"
        self.dir = Path(run_dir) / f"{self.name_}_{self.profile.id if self.profile else 'default'}"
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "steps").mkdir(exist_ok=True)
        self._log = log
        self.dev = Device(serial, index=index, log=self.log)
        self.bugs = BugStore(self.dir, self.name_, self.profile.name if self.profile else "預設")
        self.status = Status()
        self.samples: list[dict] = []
        self.history: collections.deque[str] = collections.deque(maxlen=14)
        self.coverage: dict[str, dict] = {}
        self.stop_event = threading.Event()
        self.screen = (0, 0)
        self.sampler: Sampler | None = None
        self.monitor: LogMonitor | None = None
        self.agent = None
        self.last_crash_time = 0.0
        self._last_px: list | None = None
        self._same_screens = 0
        self._same_since = 0.0
        self._black_since = 0.0
        self._left_to = ""               # 遊戲被帶離前景時，目前前景的 App
        self._rule_state: dict = {}
        self._net_grace_until = 0.0      # 刻意斷網後的寬限期：此期間的斷線訊息不算 bug
        self._resume_grace_until = 0.0   # 切背景／重開後的寬限期：此期間不判定凍結
        self._csv = None
        self.t0 = time.time()

    # ---------- 工具 ----------

    def log(self, msg: str):
        line = f"[{time.strftime('%H:%M:%S')}] {self.name_}：{msg}"
        try:
            self._log(line)
        except Exception:   # noqa: BLE001 — 顯示失敗（例如主控台編碼）不能讓測試中止
            pass
        with open(self.dir / "run.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def stop(self):
        self.stop_event.set()

    def _screenshot(self) -> bytes | None:
        try:
            return self.dev.screenshot_png()
        except Exception:   # noqa: BLE001
            return None

    def _metrics_snapshot(self) -> dict:
        return dict(self.samples[-1]) if self.samples else {}

    def add_bug(self, **kw):
        if "screenshot_png" not in kw:
            kw["screenshot_png"] = self._screenshot()
        kw.setdefault("metrics", self._metrics_snapshot())
        bug, new = self.bugs.add(**kw)
        self.status.bugs = len(self.bugs.bugs)
        if new:
            self.log(f"發現 {bug.id}［{bug.severity}/{bug.category}］{bug.title}")
            # 重現步驟裡有 Claude 的操作才能交給別台照著重現（隨機點擊無法重現）
            can_verify = any(s.startswith("[step") for s in bug.repro_steps)
            try:
                self.knowledge.record_bug(self.name_, bug, can_verify)
            except Exception as e:   # noqa: BLE001 — 知識庫出錯不影響測試
                self.log(f"知識庫記錄失敗：{e}")
        return bug

    # ---------- 遊戲啟動 ----------

    def launch_game(self):
        uri = self.game.uri_for(self.opts.target)
        if uri:
            self.dev.open_uri(uri)
        else:
            self.dev.launch_app(self.game.package)

    def relaunch(self):
        self.dev.force_stop(self.game.package)
        time.sleep(1.5)
        self.launch_game()
        self.status.restarts += 1
        time.sleep(3)

    # ---------- 回呼 ----------

    def on_sample(self, s: Sample):
        d = s.to_dict()
        self.samples.append(d)
        if self._csv is None:
            f = open(self.dir / "metrics.csv", "w", newline="", encoding="utf-8")
            self._csv = (f, csv.DictWriter(f, fieldnames=list(d)))
            self._csv[1].writeheader()
        self._csv[1].writerow(d)
        self._csv[0].flush()
        self.status.fps, self.status.cpu, self.status.mem = s.fps, s.cpu_app, s.mem_mb
        self._check_rules(s)

    def on_log_event(self, ev: dict):
        kind, line = ev["kind"], ev["line"]
        if kind in ("crash", "native_crash", "anr", "oom_kill"):
            self.last_crash_time = time.time()
        steps = list(self.history)[-6:]
        if kind == "crash":
            exc = next((l.split(": ", 1)[-1] for l in ev["context"][1:8] if "Exception" in l or "Error" in l), line)
            self.add_bug(category="crash", severity="critical", title=f"遊戲閃退：{exc[:120]}",
                         description="logcat 偵測到 Java 未處理例外，遊戲行程結束。完整堆疊見附檔 log。",
                         repro_steps=steps, log_lines=ev["context"])
        elif kind == "native_crash":
            m = re.search(r"Fatal signal \d+ \((\w+)\)", line)
            signame = m.group(1) if m else "signal"
            tomb = self._read_tombstone()
            frame = next((l for l in tomb if re.match(r"\s*#00 ", l)), "")
            where = ""
            if frame:   # "#00 pc 0000… /vendor/lib64/egl/libEGL_kona.so (glUtilsPackPointerData+633)"
                lib = re.search(r"(/\S+\.so)", frame)
                fn = re.search(r"\(([^()+]+)", frame.split(".so", 1)[-1])
                where = f" 於 {Path(lib.group(1)).name if lib else '?'}" + (f"（{fn.group(1)}）" if fn else "")
            desc = "logcat 偵測到原生（C/C++／引擎）崩潰訊號，遊戲行程結束。"
            if tomb:
                desc += "崩潰報告（tombstone）摘要附在 log 最前面。"
            if re.search(r"/egl/|libGLES\w*_enc|libOpenglSystem|libvulkan_enc|goldfish|libEGL_emulation", frame):
                desc += ("崩潰位置在模擬器的繪圖轉譯層（GPU 驅動），可能是模擬器與遊戲的相容性問題，"
                         "建議換其他規格或用實機確認是否為遊戲本身的 bug。")
            self.add_bug(category="crash", severity="critical", title=f"原生程式閃退：{signame}{where}"[:120],
                         description=desc, repro_steps=steps,
                         log_lines=(["---- tombstone ----"] + tomb + ["", "---- logcat ----"] if tomb else [])
                         + ev["context"])
        elif kind == "anr":
            self.add_bug(category="freeze", severity="critical", title="ANR：遊戲無回應",
                         description="系統回報 Application Not Responding（主執行緒卡住超過 5 秒）。",
                         repro_steps=steps, log_lines=ev["context"])
        elif kind == "oom_kill":
            self.add_bug(category="memory", severity="critical", title="遊戲被系統低記憶體機制終止",
                         description=f"lowmemorykiller 終止了遊戲行程。此規格記憶體："
                                     f"{self.profile.mem_gb if self.profile else '?'} GB。",
                         repro_steps=steps, log_lines=ev["context"])
        elif kind == "died":
            if time.time() - self.last_crash_time > 10:
                self.add_bug(category="crash", severity="major", title="遊戲行程意外結束",
                             description="遊戲行程結束但沒有明確的閃退堆疊（可能被系統終止或自行退出）。",
                             repro_steps=steps, log_lines=ev["context"])
        elif kind == "game_error":
            low = line.lower()
            if time.time() < self._net_grace_until and any(k in low for k in ("connect", "network", "timeout")):
                self.log("刻意斷網期間的斷線訊息，不列為 bug")
                return
            self.add_bug(category="network" if "connect" in line.lower() else "other", severity="major",
                         title=f"遊戲錯誤訊息：{line.split(': ', 1)[-1][:100]}",
                         description="遊戲在 logcat 輸出錯誤訊息。", repro_steps=steps,
                         log_lines=ev["context"])

    def _read_tombstone(self, wait: float = 4.0) -> list[str]:
        """讀剛產生的原生崩潰報告（需要 root）。只取 60 秒內、屬於這個遊戲的那一份。"""
        pkg = self.game.package
        cmd = ("f=$(ls -t /data/tombstones/tombstone_?? 2>/dev/null | head -1); "
               "[ -n \"$f\" ] || exit 0; "
               "[ $(( $(date +%s) - $(stat -c %Y $f) )) -lt 60 ] || exit 0; "
               f"grep -q '>>> {pkg} <<<' $f || exit 0; "
               "grep -E '^Timestamp|^pid:|^signal|^Abort|^Cause| +#[0-9]+ ' $f | head -40")
        deadline = time.time() + wait
        while True:
            try:
                out = self.dev.shell(cmd, timeout=15)
            except Exception:   # noqa: BLE001
                return []
            lines = [l.rstrip() for l in out.splitlines() if l.strip()]
            if lines or time.time() > deadline:
                return lines
            time.sleep(1)

    def _note_disruptive(self, a: dict):
        """執行干擾性操作前記下寬限期，避免把測試自己造成的現象當成 bug。"""
        t, ms = a.get("type"), (a.get("ms") or 0) / 1000
        now = time.time()
        if t == "network_drop":
            self._net_grace_until = max(self._net_grace_until, now + ms + 15)
        elif t in ("background_resume", "relaunch"):
            self._resume_grace_until = max(self._resume_grace_until, now + ms + 10)

    # ---------- 自動規則 ----------

    def _window(self, seconds: float) -> list[dict]:
        if not self.samples:
            return []
        t_end = self.samples[-1]["t"]
        return [x for x in self.samples if x["t"] >= t_end - seconds and x["running"] and x["foreground"]]

    def _check_rules(self, s: Sample):
        if not (s.running and s.foreground) or s.t < 20:   # 開場 20 秒載入期不判定
            return
        st = self._rule_state
        # 遊戲引擎通常每一幀都繪製；先確認「持續輸出畫格」過（連續 10 秒有畫格），
        # 之後的 0 FPS 才算凍結。只在畫面變化時才繪製的 App 不會誤判。
        st["streak"] = st.get("streak", 0) + 1 if s.fps > 0 else 0
        if st["streak"] >= 10:
            st["continuous"] = True
        w = self._window(config.LOW_FPS_SECONDS)
        drawn = [x["fps"] for x in w if x["fps"] > 0]   # 0 FPS 交給凍結規則
        if st.get("continuous") and len(drawn) >= config.LOW_FPS_SECONDS * 0.8:
            avg = statistics.mean(drawn)
            if avg < config.LOW_FPS:
                self.add_bug(category="performance", severity="major", title=f"FPS 持續低於 {config.LOW_FPS}",
                             description=f"連續 {config.LOW_FPS_SECONDS} 秒平均 {avg:.1f} FPS"
                                         f"（規格：{self.profile.summary() if self.profile else '預設'}）。"
                                         f"當時在測：{self.status.feature or '未知'}。",
                             repro_steps=list(self.history)[-6:])
        w = self._window(config.FREEZE_SECONDS)
        if (st.get("continuous") and time.time() >= self._resume_grace_until
                and len(w) >= config.FREEZE_SECONDS * 0.8 and all(x["fps"] == 0 for x in w)):
            self.add_bug(category="freeze", severity="critical", title="畫面凍結（沒有新畫格）",
                         description=f"遊戲在前景，但 {config.FREEZE_SECONDS} 秒以上沒有輸出任何畫格。",
                         repro_steps=list(self.history)[-6:])
        w = self._window(20)
        if len(w) >= 16 and all(x["cpu_app"] > config.HIGH_CPU for x in w):
            self.add_bug(category="performance", severity="minor", title="CPU 使用率持續過高",
                         description=f"遊戲行程 CPU 連續 20 秒超過 {config.HIGH_CPU}%（全核心合計）。",
                         repro_steps=list(self.history)[-6:])
        # 記憶體成長：以 60～120 秒的中位數為基準
        if "mem_base" not in st and s.t > 120:
            base = [x["mem_mb"] for x in self.samples if 60 <= x["t"] <= 120 and x["running"]]
            if base:
                st["mem_base"] = statistics.median(base)
        base = st.get("mem_base")
        if base and s.mem_mb > base + config.MEM_GROWTH_MB:
            self.add_bug(category="memory", severity="major", title="記憶體持續成長（疑似洩漏）",
                         description=f"記憶體由基準 {base:.0f} MB 成長到 {s.mem_mb:.0f} MB"
                                     f"（+{s.mem_mb - base:.0f} MB）。",
                         repro_steps=list(self.history)[-8:])
        if s.sys_avail_mb and s.sys_avail_mb < 150:
            self.add_bug(category="memory", severity="minor", title="系統可用記憶體過低",
                         description=f"系統可用記憶體只剩 {s.sys_avail_mb:.0f} MB，可能導致遊戲被終止。")

    def _check_screen(self, png: bytes) -> bool:
        """畫面全黑、或連續多步畫面完全沒變（且有送出操作）。
        只在遊戲位於前景時判斷；回傳 False 表示遊戲已不在前景（被帶到別的 App）。"""
        fg = self.dev.foreground_package()
        if fg and fg != self.game.package:
            if fg != self._left_to:
                self.log(f"操作把遊戲帶離前景，目前在：{fg}（不判斷畫面）")
                self.history.append(f"[系統] 離開遊戲，前景變成 {fg}")
            self._left_to = fg
            self._black_since, self._same_screens, self._last_px = 0.0, 0, None
            self._same_since = 0.0
            return False
        self._left_to = ""
        im = Image.open(io.BytesIO(png)).convert("L").resize((64, 64))
        px = list(im.getdata())
        now = time.time()
        # 黑底的遊戲畫面（選單、地城）平均亮度也很低；要「幾乎每個像素都是黑的」才算全黑
        dark = sum(1 for p in px if p < 12) / len(px)
        if dark >= 0.995 and max(px) < 40:
            self._black_since = self._black_since or now
            if now - self._black_since > config.BLACK_SCREEN_SECONDS:
                self.add_bug(category="visual", severity="major", title="畫面全黑",
                             description=f"遊戲在前景，但畫面全黑超過 {config.BLACK_SCREEN_SECONDS} 秒。",
                             screenshot_png=png, repro_steps=list(self.history)[-6:])
        else:
            self._black_since = 0.0
        if self._last_px is not None:
            prev = self._last_px
            diff = sum(abs(a - b) for a, b in zip(px, prev)) / len(px)
            if diff < 0.5:
                self._same_screens += 1
                self._same_since = self._same_since or now
            else:
                self._same_screens, self._same_since = 0, 0.0
            if (self._same_screens >= config.FREEZE_SAME_SCREENS
                    and now - self._same_since >= config.FREEZE_SECONDS):
                self.add_bug(category="freeze", severity="major", title="畫面對操作沒有反應",
                             description=f"連續 {self._same_screens} 次操作、{now - self._same_since:.0f} 秒"
                                         "畫面完全沒有變化（可能卡死或輸入失效）。",
                             screenshot_png=png, repro_steps=list(self.history)[-6:])
                self._same_screens, self._same_since = 0, 0.0
        self._last_px = px
        return True

    # ---------- 主流程 ----------

    def run(self):
        try:
            self._run()
        except Exception as e:   # noqa: BLE001
            self.log(f"測試中止：{e}")
            (self.dir / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
            self.status.state = f"錯誤：{e}"
        finally:
            self._finish()

    def _run(self):
        o, pkg = self.opts, self.game.package
        self.log(f"開始測試 {self.game.name}（模式 {o.mode}，{o.duration_min:g} 分鐘，規格 "
                 f"{self.profile.name if self.profile else '預設'}）")
        if not self.dev.is_installed(pkg):
            raise RuntimeError(f"{pkg} 尚未安裝在 {self.name_}（先在控制台按「安裝遊戲」）")
        self.knowledge.join(self.name_, self.profile.id if self.profile else None)
        self.dev.ensure_root()   # 有 root 才能讀精確的 PSS 記憶體
        if self.profile and o.apply_runtime_profile:
            profiles.apply_runtime(self.dev, self.profile, self.log)

        self.launch_game()
        for _ in range(30):
            if self.dev.pid_of(pkg):
                break
            time.sleep(1)
        self.screen = self.dev.screen_size()

        self.sampler = Sampler(self.dev, pkg, self.on_sample)
        self.monitor = LogMonitor(self.dev, pkg, self.on_log_event, self.game.error_patterns,
                                  get_pid=lambda: self.sampler.pid if self.sampler else None)
        self.sampler.start()
        self.monitor.start()

        if o.mode in ("ai", "hybrid"):
            from .agent import ClaudeTester
            self.agent = ClaudeTester(self.game, o.model, o.effort, o.focus, self.log)

        end = self.t0 + o.duration_min * 60
        self.status.state = "測試中"
        failures = 0
        while not self.stop_event.is_set() and time.time() < end:
            self.status.elapsed = time.time() - self.t0
            try:
                self._iteration(pkg)
                failures = 0
            except (subprocess.TimeoutExpired, AdbError, OSError) as e:
                failures += 1
                self.log(f"adb 沒有回應（{failures}）：{e}")
                self._reconnect(failures)
        self.status.state = "收尾中"

    def _reconnect(self, failures: int):
        from . import mumu
        mumu.connect(self.serial)
        if failures >= 3:
            try:   # 經由 MuMuManager 自己的通道還原網路（例如斷網測試中途 adb 斷線）
                profiles.recover_network(self.index)
                self.log("已透過 MuMuManager 還原網路設定")
            except Exception as e:   # noqa: BLE001
                self.log(f"還原網路失敗：{e}")
        if failures == 5:
            self.add_bug(category="freeze", severity="critical", title="模擬器失去回應",
                         description="連續 5 次 adb 指令逾時，模擬器或遊戲可能整個卡死。",
                         screenshot_png=None, repro_steps=list(self.history)[-8:])
        time.sleep(min(30, 3 * failures))

    def _iteration(self, pkg: str):
        o = self.opts
        if not self.dev.pid_of(pkg):
            self.log("遊戲沒有在執行，重新啟動")
            if time.time() - self.last_crash_time > 15 and self.status.actions > 0:
                self.on_log_event({"kind": "died", "line": "game process not running",
                                   "context": self.monitor.tail(80)})
            self.relaunch()
            return
        if self.dev.foreground_package() != pkg:   # 被 back／home 帶離遊戲 → 拉回前景
            self.dev.launch_app(pkg)
            time.sleep(2)
        if self.agent and not self.agent.disabled_reason:
            self._ai_step()
            if o.mode == "hybrid" and not self.stop_event.is_set():
                self._monkey_for(o.burst_seconds)
        else:
            if self.agent and self.agent.disabled_reason and self.status.state != "隨機壓測（無 Claude）":
                self.log(f"{self.agent.disabled_reason}，改為隨機壓測")
                self.status.state = "隨機壓測（無 Claude）"
            self._monkey_for(10)

    def _monkey_for(self, seconds: float):
        end = time.time() + seconds
        while time.time() < end and not self.stop_event.is_set():
            w, h = self.screen
            for a in monkey.actions(w, h, self.opts.intensity, allow_disruptive=self.opts.disruptive):
                if self.stop_event.is_set():
                    return
                try:
                    self._note_disruptive(a)
                    desc = act.execute(self.dev, a, self.screen, self.game.package, self.relaunch)
                    self.history.append(f"[隨機] {desc}")
                    self.status.actions += 1
                except Exception:   # noqa: BLE001
                    pass
            png = self._screenshot()
            if png and not self._check_screen(png) and self.dev.pid_of(self.game.package):
                self.dev.launch_app(self.game.package)   # 隨機點擊點出遊戲外 → 拉回遊戲
                time.sleep(2)

    def _assignment_text(self) -> str:
        a = self.assignment
        if not a:
            return "Your assignment: none. Explore freely; discover features and learn the controls."
        if a["kind"] == "verify":
            steps = "\n".join(f"  {i + 1}. {s}" for i, s in enumerate(a.get("repro_steps") or [])) or "  (no steps)"
            return (f"Your assignment: VERIFY bug \"{a['name']}\" (found on {a.get('origin', '?')}). "
                    f"Try to reproduce it on this device ({a['steps']}/{VERIFY_STEPS} steps used). "
                    f"Original steps:\n{steps}")
        how = f" How to reach it: {a['how_to_reach']}" if a.get("how_to_reach") else ""
        return (f"Your assignment: test feature \"{a['name']}\" ({a['steps']}/{FEATURE_STEPS} steps used).{how}")

    def _context(self) -> str:
        s = self._metrics_snapshot()
        lines = [
            f"Step {self.status.step + 1}, elapsed {int(time.time() - self.t0)} s of "
            f"{int(self.opts.duration_min * 60)} s. Game: {self.game.name}. You are instance {self.name_}.",
            f"Device profile: {self.profile.name + ' - ' + self.profile.summary() if self.profile else 'default'}.",
            f"Live metrics: FPS {s.get('fps', '?')}, frame p50 {s.get('frame_ms_p50', '?')} ms, "
            f"max {s.get('frame_ms_max', '?')} ms, game CPU {s.get('cpu_app', '?')}%, "
            f"memory {s.get('mem_mb', '?')} MB, restarts so far {self.status.restarts}.",
            "",
            self._assignment_text(),
            "",
            self.knowledge.prompt_context(self.name_),
            "",
            "Recent actions (oldest first):",
            *(list(self.history) or ["(none)"]),
            "",
            "Bugs found by this instance in this session:",
            *([f"- {b.title}" for b in self.bugs.list()] or ["(none)"]),
        ]
        if not self.disruptive_allowed():
            lines.append("\nDisruptive actions (relaunch, background_resume, network_drop) are disabled for this run.")
        return "\n".join(lines)

    def disruptive_allowed(self) -> bool:
        return self.opts.disruptive

    def _ai_step(self):
        png = self._screenshot()
        if not png:
            time.sleep(2)
            return
        self._check_screen(png)
        self.assignment = self.knowledge.assignment(self.name_)
        decision, scale = self.agent.decide(png, self._context())
        self.status.cost = self.agent.cost_usd()
        if decision is None:
            if not self.agent.disabled_reason:
                self._monkey_for(5)
            return
        self.status.step += 1
        step = self.status.step
        self.status.plan, self.status.feature = decision.get("plan", ""), decision.get("feature", "")
        feat = (decision.get("feature") or "").strip()
        if feat:
            c = self.coverage.setdefault(feat, {"count": 0, "first_step": step})
            c["count"] += 1
        for f in decision.get("features_seen", []):
            if f and f.strip():
                self.coverage.setdefault(f.strip(), {"count": 0, "first_step": step})
        self.status.coverage = {k: v["count"] for k, v in self.coverage.items()}
        # 共用知識庫：覆蓋率、學到的東西、任務結果
        kn = self.knowledge
        kn.record_step(self.name_, feat, decision.get("features_seen", []))
        if decision.get("learned"):
            kn.learn(decision["learned"], self.name_)
        result = decision.get("assignment_result", "in_progress")
        if self.assignment and result != "in_progress":
            kn.finish_assignment(self.name_, result)
            self.log(f"任務「{self.assignment['name']}」結果：{result}")

        # 存一張小截圖給報告時間軸用
        try:
            im = Image.open(io.BytesIO(png)).convert("RGB")
            im.thumbnail((480, 480))
            im.save(self.dir / "steps" / f"{step:04d}.jpg", quality=70)
        except OSError:
            pass

        for b in decision.get("bugs", []):
            self.add_bug(category=b.get("category", "other"), severity=b.get("severity", "major"),
                         title=b.get("title", "未命名問題"), description=b.get("description", ""),
                         repro_steps=b.get("repro_steps") or list(self.history)[-6:], source="ai",
                         screenshot_png=png)

        done = []
        for a in decision["actions"]:
            if self.stop_event.is_set():
                break
            if a["type"] in ("relaunch", "background_resume", "network_drop") and not self.opts.disruptive:
                continue
            real = dict(a)
            for k in ("x", "y", "x2", "y2"):
                real[k] = int(round((a.get(k) or 0) * scale))
            self._note_disruptive(real)
            try:
                desc = act.execute(self.dev, real, self.screen, self.game.package, self.relaunch)
            except Exception as e:   # noqa: BLE001
                desc = f"{a['type']} 失敗：{e}"
            done.append(desc)
            self.status.actions += 1
            time.sleep(0.25)
        self.history.append(f"[step {step}] {feat or '?'}: " + "; ".join(done))
        with open(self.dir / "agent_log.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"step": step, "t": round(time.time() - self.t0, 1), "decision": decision,
                                "assignment": self.assignment, "executed": done, "scale": scale},
                               ensure_ascii=False) + "\n")
        time.sleep(0.8)   # 讓畫面反應後再截下一張

    def _finish(self):
        for th in (self.sampler, self.monitor):
            if th:
                th.stop()
        try:
            profiles.clear_runtime(self.dev)
        except Exception:   # noqa: BLE001 — adb 不通就走 MuMuManager 通道
            try:
                profiles.recover_network(self.index)
            except Exception:   # noqa: BLE001
                pass
        if self._csv:
            self._csv[0].close()
        self.dev.close()
        metrics = summarize(self.samples, self.sampler.frame_times if self.sampler else None)
        regression = {}
        try:   # 和上次同遊戲、同規格的測試比較
            if metrics.get("samples"):
                regression = self.knowledge.add_run(self.name_, self.run_id,
                                                    self.profile.id if self.profile else None,
                                                    metrics, len(self.bugs.bugs))
            self.knowledge.leave(self.name_)
        except Exception as e:   # noqa: BLE001
            self.log(f"知識庫更新失敗：{e}")
        if regression.get("regressed"):
            self.log("和上次相比變差：" + "、".join(regression["regressed"]))
        summary = {
            "instance": self.name_, "serial": self.serial, "game": self.game.name, "package": self.game.package,
            "target": self.opts.target, "mode": self.opts.mode, "profile": self.profile.to_dict() if self.profile else None,
            "started": self.t0, "ended": time.time(), "duration_s": round(time.time() - self.t0),
            "steps": self.status.step, "actions": self.status.actions, "restarts": self.status.restarts,
            "metrics": metrics, "regression": regression,
            "bugs": len(self.bugs.bugs), "coverage": self.coverage,
            "claude": dict(self.agent.usage, model=self.agent.model, cost_usd=round(self.agent.cost_usd(), 3))
            if self.agent else None,
            "tokens": usage_mod.summary(self.agent.usage) if self.agent else None,
        }
        if self.agent and self.agent.usage["calls"]:
            try:   # 每局一列，累積在 results/token_usage.csv
                usage_mod.record(self.agent.usage, label=self.run_id, source="api", game=self.game.name,
                                 mode=self.opts.mode, instance=self.name_, duration_s=time.time() - self.t0,
                                 note=self.profile.name if self.profile else "")
                self.log("Token 用量：" + usage_mod.fmt(self.agent.usage))
            except OSError as e:
                self.log(f"寫入 token 總帳失敗：{e}")
        (self.dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        self.status.state = "已完成" if not self.status.state.startswith("錯誤") else self.status.state
        self.log(f"測試結束：Claude {self.status.step} 步、共 {self.status.actions} 個操作、"
                 f"{len(self.bugs.bugs)} 個問題、重開 {self.status.restarts} 次")
