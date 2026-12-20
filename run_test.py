"""命令列執行測試（不開控制台），適合排程或 CI。

    python run_test.py list                                  # 列出測試台的實例
    python run_test.py profiles                              # 列出內建手機規格
    python run_test.py create                                # 新增一台測試用實例
    python run_test.py run 2:low 3:flagship --target 1818 --minutes 20 --mode hybrid
    python run_test.py run 2 --game custom --package com.studio.mygame --mode monkey
    python run_test.py report results/20261213-153000        # 重新產生報告
"""
from __future__ import annotations

import argparse
import sys

from ai_game_tester import games, mumu, profiles, report

# Windows 主控台預設 cp950，輸出導向檔案時印到「［」等字元會出錯：一律用 UTF-8
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
from ai_game_tester.runner import RunOptions
from ai_game_tester.session import Session


def main(argv=None):
    ap = argparse.ArgumentParser(description="AI Game Tester 命令列")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("profiles")
    sub.add_parser("create", help="新增一台測試用實例")
    r = sub.add_parser("run")
    r.add_argument("plan", nargs="+", help="實例編號，可加規格：2:low 3:flagship")
    r.add_argument("--game", default="roblox", help="roblox、aov（傳說對決）或 custom")
    r.add_argument("--package", default="", help="自訂遊戲的套件名稱")
    r.add_argument("--target", default="", help="Roblox place ID 等")
    r.add_argument("--minutes", type=float, default=30)
    r.add_argument("--mode", choices=["ai", "hybrid", "monkey"], default="hybrid")
    r.add_argument("--model", default=None)
    r.add_argument("--effort", default=None)
    r.add_argument("--focus", default="", help="給 Claude 的測試重點")
    r.add_argument("--intensity", choices=["low", "medium", "high"], default="medium")
    r.add_argument("--no-disruptive", action="store_true", help="不切背景／不斷網／不重開遊戲")
    r.add_argument("--no-hardware", action="store_true", help="不套用硬體規格（不重開實例）")
    rp = sub.add_parser("report")
    rp.add_argument("run_dir")
    a = ap.parse_args(argv)

    if a.cmd == "list":
        man = mumu.managed()
        own = mumu.own_instances()
        if not own:
            print("還沒有測試台的實例：python run_test.py create")
        for idx, info in sorted(own.items(), key=lambda kv: int(kv[0])):
            prof = (man.get(idx) or {}).get("profile")
            print(f"mumu-{idx:<3} {info.get('name', ''):<16} {'執行中' if info.get('is_android_started') else '已關閉':<4} "
                  f"規格={prof or '-'}")
    elif a.cmd == "profiles":
        for p in profiles.PROFILES.values():
            print(f"{p.id:<9} {p.name:<8} {p.brand} {p.model:<18} {p.summary()}")
    elif a.cmd == "create":
        print(f"已新增 mumu-{mumu.create()}")
    elif a.cmd == "report":
        print(report.build(a.run_dir))
    elif a.cmd == "run":
        plan = []
        for item in a.plan:
            idx, _, pid = item.partition(":")
            if not mumu.is_own(idx):
                sys.exit(f"mumu-{idx} 不是測試台建立的實例（python run_test.py list 查看）")
            if pid and pid not in profiles.PROFILES:
                sys.exit(f"未知規格 {pid}（python run_test.py profiles 查看）")
            plan.append((idx, pid or (mumu.managed().get(idx) or {}).get("profile")))
        game = games.PRESETS.get(a.game) or games.custom(a.package)
        if not game.package:
            sys.exit("自訂遊戲請用 --package 指定套件名稱")
        opts = RunOptions(mode=a.mode, target=a.target, duration_min=a.minutes, focus=a.focus,
                          intensity=a.intensity, disruptive=not a.no_disruptive)
        if a.model:
            opts.model = a.model
        if a.effort:
            opts.effort = a.effort
        s = Session(plan, game, opts, apply_hardware=not a.no_hardware, log=print)
        s.start()
        try:
            while s.is_alive():
                s.join(1)
        except KeyboardInterrupt:
            print("停止中…（各實例收尾後產生報告）")
            s.stop()
            s.join()
        print(f"結果：{s.dir}")
        if s.report_path:
            print(f"報告：{s.report_path}")


if __name__ == "__main__":
    main()
