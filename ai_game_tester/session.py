"""多台同時測試：每台套用自己的規格 → 平行執行 TestRun → 全部結束後產生報告。"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from . import config, mumu, profiles, report
from .device import Device
from .games import Game
from .knowledge import GameKnowledge
from .runner import RunOptions, TestRun


def install_game(serial: str, pkg: str, log=print) -> str:
    """安裝受測遊戲：優先用 cache/apks/<pkg>/ 裡的 APK（可含分割 APK），
    沒有的話打開 Play 商店頁面（需在模擬器內登入 Google 後按安裝）。"""
    dev = Device(serial)
    if dev.is_installed(pkg):
        return "已安裝"
    apks = sorted((config.APK_DIR / pkg).glob("*.apk"))
    if apks:
        log(f"{serial}：從 {apks[0].parent} 安裝 {len(apks)} 個 APK…")
        args = ["install-multiple", "-r", "-g", *map(str, apks)] if len(apks) > 1 else ["install", "-r", "-g", str(apks[0])]
        out = dev.adb(*args, timeout=900, check=False)
        return "安裝完成" if dev.is_installed(pkg) else f"安裝失敗：{out.strip()[-200:]}"
    dev.open_uri(f"market://details?id={pkg}")
    return "已開啟 Play 商店頁面，請在模擬器內按「安裝」（第一次需登入 Google）"


def save_apks(serial: str, pkg: str) -> list[Path]:
    """把已安裝的遊戲 APK 拉回 cache/apks/，之後新開的實例可直接安裝。"""
    dev = Device(serial)
    paths = [l.split(":", 1)[1].strip() for l in dev.shell(f"pm path {pkg}").splitlines() if l.startswith("package:")]
    dest = config.APK_DIR / pkg
    dest.mkdir(parents=True, exist_ok=True)
    for old in dest.glob("*.apk"):
        old.unlink()
    for p in paths:
        dev.adb("pull", p, str(dest / Path(p).name), timeout=600)
    return sorted(dest.glob("*.apk"))


class Session(threading.Thread):
    """plan：[(實例編號, 規格 id 或 None)]"""

    def __init__(self, plan: list[tuple[str, str | None]], game: Game, opts: RunOptions,
                 apply_hardware: bool = True, log=print, on_done=None):
        super().__init__(daemon=True)
        self.plan, self.game, self.opts = plan, game, opts
        self.apply_hardware, self._log, self.on_done = apply_hardware, log, on_done
        config.ensure_dirs()
        self.dir = config.RESULTS_DIR / time.strftime("%Y%m%d-%H%M%S")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.runs: list[TestRun] = []
        self.report_path: Path | None = None
        self.knowledge: GameKnowledge | None = None
        self.stop_event = threading.Event()
        self.state = "準備中"

    def log(self, msg: str):
        self._log(msg)

    def stop(self):
        self.stop_event.set()
        for r in self.runs:
            r.stop()

    def run(self):
        try:
            # 1) 套用規格（需要重開的實例平行處理）
            self.state = "套用規格"
            prep: list[tuple[str, str | None]] = []
            lock = threading.Lock()

            def prepare(idx, pid):
                try:
                    mumu.require_own(idx)
                    cur = mumu.managed().get(str(idx), {}).get("profile")
                    serial = None
                    if pid and self.apply_hardware and cur != pid:
                        serial = profiles.apply_hardware(idx, profiles.PROFILES[pid], log=self.log)
                    if not serial:
                        serial = mumu.running().get(str(idx)) or mumu.launch(idx)
                    with lock:
                        prep.append((idx, pid, serial))
                except Exception as e:   # noqa: BLE001
                    self.log(f"{mumu.PREFIX}{idx} 準備失敗：{e}")

            ths = [threading.Thread(target=prepare, args=p, daemon=True) for p in self.plan]
            for t in ths:
                t.start()
            for t in ths:
                t.join()
            if self.stop_event.is_set() or not prep:
                self.state = "已取消" if self.stop_event.is_set() else "沒有可測試的實例"
                return
            # 2) 平行測試：所有實例共用同一份遊戲知識庫（學習、分工、跨規格重現）
            self.state = "測試中"
            self.knowledge = GameKnowledge(self.game.package, self.opts.target, self.game.name)
            for idx, pid, _ in prep:   # 先全部加入，第一台發現的問題才知道有別的規格可以驗證
                self.knowledge.join(f"mumu-{idx}", pid)
            for idx, pid, serial in sorted(prep):
                r = TestRun(idx, serial, self.game, pid, self.opts, self.dir, log=self.log,
                            knowledge=self.knowledge)
                self.runs.append(r)
                r.start()
                time.sleep(1)
            for r in self.runs:
                r.join()
            # 3) 報告（附上知識庫裡的問題影響範圍判斷）
            self.state = "產生報告"
            self.knowledge.save()
            self.report_path = report.build(self.dir, self.knowledge)
            self.log(f"報告：{self.report_path}")
            self.state = "已完成"
        except Exception as e:   # noqa: BLE001
            self.state = f"錯誤：{e}"
            self.log(f"測試工作階段錯誤：{e}")
        finally:
            if self.on_done:
                self.on_done(self)
