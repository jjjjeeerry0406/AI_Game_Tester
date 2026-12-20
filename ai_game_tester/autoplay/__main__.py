"""命令列：讓自動駕駛操作一台測試台自己的 MuMu 實例（需要 MuMu 內建介面，adb 太慢）。

  python -m ai_game_tester.autoplay --index 2 --game aov --lane bottom --record
  （另一個視窗）寫 ctl.json 下指令、讀 state.json 看狀態；寫 {"mode": "stop"} 結束。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .. import mumu, usage
from ..config import RESULTS_DIR
from ..device import Device
from .layout import LAYOUTS
from .pilot import Pilot


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="python -m ai_game_tester.autoplay")
    ap.add_argument("--index", required=True, help="測試台自己的 MuMu 實例編號")
    ap.add_argument("--game", default="aov", choices=sorted(LAYOUTS))
    ap.add_argument("--lane", default="bottom")
    ap.add_argument("--minutes", type=float, default=30, help="最多執行幾分鐘")
    ap.add_argument("--dir", default=None, help="ctl.json / state.json / log 放的資料夾")
    ap.add_argument("--record", action="store_true", help="同時錄影")
    ap.add_argument("--label", default="", help="這一局的名稱（寫進 token 總帳）")
    ap.add_argument("--no-token-log", action="store_true", help="不加總 Claude Code 指揮層的 token 用量")
    a = ap.parse_args(argv)

    if not mumu.is_own(a.index):      # 隔離：使用者自己的實例絕不操作
        print(f"mumu-{a.index} 不是測試台的實例，不會操作它。")
        return 2
    info = mumu.instances().get(str(a.index), {})
    serial = mumu.serial_of(info)
    if not serial or not info.get("is_android_started"):
        print(f"mumu-{a.index} 沒有開機。")
        return 2

    out = Path(a.dir) if a.dir else RESULTS_DIR / "autoplay" / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "autoplay.log", "a", encoding="utf-8")

    def log(msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        logf.write(line + "\n")
        logf.flush()

    dev = Device(serial, index=a.index, log=log)
    n = dev.fast()
    if n is None:
        log("MuMu 內建介面無法使用；自動駕駛需要它（adb 太慢）。")
        return 1
    ctl = out / "ctl.json"
    if not ctl.exists():
        ctl.write_text(json.dumps({"mode": "auto", "lane": a.lane}), encoding="utf-8")
    rec = None
    if a.record:
        from ..recorder import Recorder
        rec = Recorder(n.capture, out / "match.mp4").start()
        log(f"錄影：{out / 'match.mp4'}")
    t_start = time.time()
    log(f"自動駕駛開始：mumu-{a.index}，{a.game}，路線 {a.lane}；指令檔 {ctl}")
    pilot = Pilot(LAYOUTS[a.game], n.capture, n, lane=a.lane, ctl_path=ctl,
                  state_path=out / "state.json", log=log)
    try:
        stats = pilot.run(max_seconds=a.minutes * 60)
    except KeyboardInterrupt:
        stats = pilot.stats
    finally:
        if rec:
            files = rec.stop()
            log(f"錄影結束：{', '.join(map(str, files))}（{rec.frames} 格）" + (f"；錯誤：{rec.error}" if rec.error else ""))
        dev.close()
    t_end = time.time()
    summary = {"game": a.game, "lane": a.lane, "instance": f"mumu-{a.index}", "started": t_start, "ended": t_end,
               "duration_s": round(t_end - t_start), "match_started": pilot.match_started,
               "match_ended": pilot.match_ended, "stats": stats}
    if not a.no_token_log:
        # 這段時間 Claude（在 Claude Code 裡當指揮層）消耗的 token：從 Claude Code 的對話記錄加總
        acc = usage.claude_code_usage(t_start, t_end)
        summary["tokens"] = usage.summary(acc)
        ledger = usage.record(acc, label=a.label or out.name, source="claude-code", game=a.game, mode="autoplay",
                              instance=f"mumu-{a.index}", duration_s=t_end - t_start,
                              note=f"陣亡 {stats.get('deaths', 0)} 次")
        log("指揮層 token 用量：" + usage.fmt(acc) + f"（總帳：{ledger}）")
    log(f"結束：{stats}")
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
