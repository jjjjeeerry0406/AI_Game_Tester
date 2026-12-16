"""AI Game Tester 控制台。

左邊：嵌入的模擬器畫面。
測試台只看得到、只會操作自己建立的 MuMu 實例（名稱 AGT- 開頭），同一套 MuMu 上的其他實例完全不碰。
右邊分頁：模擬器（多開管理、規格）／測試（Claude 操控壓測）／Bug／效能（即時曲線）／日誌。

    python console.py
"""
from __future__ import annotations

import os
import queue
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk

from ai_game_tester import bugs as bugmod
from ai_game_tester import config, embed, games, mumu, profiles, report
from ai_game_tester.knowledge import GameKnowledge
from ai_game_tester.runner import RunOptions
from ai_game_tester.session import Session, install_game, save_apks

FONT = ("Microsoft JhengHei UI", 10)
SERIES = report.SERIES_LIGHT
PROFILE_CHOICES = ["（不變更）"] + [f"{p.id}｜{p.name}" for p in profiles.PROFILES.values()]
CUSTOM_GAME = "自訂 APK"
MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"]
PHONE_RATIO = 9 / 16


def profile_from_choice(s: str) -> str | None:
    return s.split("｜")[0] if "｜" in s else None


class Console(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("AI Game Tester · 遊戲效能與 Bug 測試台")
        self.geometry("1600x920")
        self.option_add("*Font", FONT)
        style = ttk.Style(self)
        style.configure("Treeview", rowheight=24)
        self.logq: queue.Queue[str] = queue.Queue()
        self.instances: dict[str, dict] = {}
        self.session: Session | None = None
        self.test_profiles: dict[str, str | None] = {}     # 測試分頁：實例 → 規格
        self.slots: dict[str, dict] = {}                     # 嵌入的視窗
        self._refreshing = False
        config.ensure_dirs()

        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True)
        self.screens = ttk.LabelFrame(paned, text="模擬器畫面（測試台的實例）", padding=4)
        paned.add(self.screens, weight=3)
        right = ttk.Frame(paned)
        paned.add(right, weight=2)
        bar = ttk.Frame(self.screens)
        bar.pack(fill="x")
        self.embed_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="嵌入畫面", variable=self.embed_var, command=self._toggle_embed).pack(side="left")
        self.screen_hint = tk.StringVar()
        ttk.Label(bar, textvariable=self.screen_hint, foreground="gray").pack(side="left", padx=8)
        self.area = tk.Frame(self.screens, bg="#202020")
        self.area.pack(fill="both", expand=True, pady=(4, 0))
        self.area.bind("<Configure>", lambda e: self._layout())

        self.nb = ttk.Notebook(right)
        self.nb.pack(fill="both", expand=True)
        self._build_instances_tab()
        self._build_test_tab()
        self._build_bug_tab()
        self._build_perf_tab()
        self._build_log_tab()
        self.status = tk.StringVar(value="就緒")
        ttk.Label(self, textvariable=self.status, anchor="w", relief="sunken").pack(fill="x", side="bottom")

        if not mumu.available():
            messagebox.showwarning("找不到 MuMu", "找不到 MuMuManager.exe。請安裝 MuMu Player 12，"
                                   "或設定環境變數 MUMU_MANAGER 指向它。")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(200, self.refresh)
        self.after(200, self._pump_log)
        self.after(1000, self._tick)

    # ================= 共用 =================

    def log(self, msg: str):
        self.logq.put(msg if msg.startswith("[") else f"[{time.strftime('%H:%M:%S')}] {msg}")

    def _pump_log(self):
        while not self.logq.empty():
            line = self.logq.get()
            self.logtext.insert("end", line + "\n")
            self.logtext.see("end")
            self.status.set(line[-150:])
        self.after(300, self._pump_log)

    def bg(self, desc: str, fn, *args, then=None):
        """在背景執行，完成後重新整理。"""
        def work():
            self.log(f"{desc}…")
            try:
                r = fn(*args)
                self.log(f"{desc}：完成" + (f"（{r}）" if isinstance(r, str) else ""))
            except Exception as e:   # noqa: BLE001
                self.log(f"{desc}失敗：{e}")
            self.after(0, self.refresh)
            if then:
                self.after(0, then)
        threading.Thread(target=work, daemon=True).start()

    # ================= 模擬器分頁 =================

    def _build_instances_tab(self):
        f = ttk.Frame(self.nb, padding=8)
        self.nb.add(f, text="模擬器")
        cols = ("name", "state", "profile", "game")
        self.tree = ttk.Treeview(f, columns=cols, height=9, selectmode="extended")
        self.tree.heading("#0", text="實例")
        self.tree.column("#0", width=80)
        for c, t, w in zip(cols, ("名稱", "狀態", "目前規格", "受測遊戲"), (150, 90, 120, 80)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="center")
        self.tree.pack(fill="x")
        ttk.Label(f, foreground="gray", wraplength=560, justify="left",
                  text="這裡只列出測試台自己建立的實例（名稱 AGT- 開頭）。同一套 MuMu 上的其他實例"
                       "（例如你平常玩遊戲用的）不會出現在這裡，測試台也不會連線、改設定或重開它們。").pack(fill="x", pady=4)

        g = ttk.Frame(f)
        g.pack(fill="x", pady=4)
        btns = [("重新整理", self.refresh), ("啟動", self.start_sel), ("關閉", self.stop_sel),
                ("新增實例", self.create_inst), ("複製實例", self.clone_inst), ("刪除", self.delete_sel)]
        for i, (t, cmd) in enumerate(btns):
            ttk.Button(g, text=t, command=cmd, width=11).grid(row=i // 4, column=i % 4, padx=2, pady=2)

        p = ttk.LabelFrame(f, text="手機規格", padding=6)
        p.pack(fill="x", pady=6)
        self.prof_var = tk.StringVar(value=PROFILE_CHOICES[3])
        ttk.Combobox(p, textvariable=self.prof_var, values=PROFILE_CHOICES[1:], state="readonly",
                     width=24).grid(row=0, column=0, padx=2)
        ttk.Button(p, text="套用到選取（會重開）", command=self.apply_profile).grid(row=0, column=1, padx=2)
        self.prof_desc = tk.StringVar()
        ttk.Label(p, textvariable=self.prof_desc, foreground="gray").grid(row=1, column=0, columnspan=3, sticky="w")
        self.prof_var.trace_add("write", lambda *_: self._show_prof())
        self._show_prof()

        a = ttk.LabelFrame(f, text="受測遊戲", padding=6)
        a.pack(fill="x", pady=6)
        ttk.Button(a, text="安裝遊戲", command=self.install_sel).grid(row=0, column=0, padx=2)
        ttk.Button(a, text="儲存 APK（供其他實例安裝）", command=self.save_apk).grid(row=0, column=1, padx=2)
        ttk.Button(a, text="開啟遊戲", command=self.open_game_sel).grid(row=0, column=2, padx=2)
        ttk.Label(a, foreground="gray", wraplength=560, justify="left",
                  text="安裝：優先用 cache/apks/<套件名>/ 的 APK；沒有就開 Play 商店頁面。建議流程：一台裝好並登入"
                       "測試帳號 → 關機 → 「複製實例」產生多台（每台換不同測試帳號以免互踢）。").grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))

    def _show_prof(self):
        pid = profile_from_choice(self.prof_var.get())
        self.prof_desc.set(profiles.PROFILES[pid].summary() if pid else "")

    def selected(self) -> list[str]:
        return list(self.tree.selection())

    def refresh(self):
        if self._refreshing or not mumu.available():
            return
        self._refreshing = True

        def work():
            try:
                insts = mumu.own_instances()
                man = mumu.managed()
                pkg = self.game().package
                rows = {}
                for idx, info in insts.items():
                    serial = mumu.serial_of(info)
                    started = info.get("is_android_started")
                    has_game = ""
                    if started and serial:
                        mumu.connect(serial)
                        from ai_game_tester.device import Device
                        has_game = "已安裝" if Device(serial).is_installed(pkg) else "未安裝"
                    prof = (man.get(idx) or {}).get("profile")
                    rows[idx] = {"info": info, "serial": serial, "name": info.get("name", ""),
                                 "state": "執行中" if started else ("開機中" if info.get("is_process_started") else "已關閉"),
                                 "managed": True, "profile": profiles.PROFILES[prof].name if prof in profiles.PROFILES else "",
                                 "profile_id": prof, "game": has_game,
                                 "hwnd": int(info["main_wnd"], 16) if info.get("main_wnd") and info.get("is_process_started") else 0}
                self.after(0, self._apply_refresh, rows)
            except Exception as e:   # noqa: BLE001
                self.log(f"讀取 MuMu 實例失敗：{e}")
                self._refreshing = False
        threading.Thread(target=work, daemon=True).start()

    def _apply_refresh(self, rows: dict):
        self._refreshing = False
        self.instances = rows
        sel = set(self.tree.selection())
        self.tree.delete(*self.tree.get_children())
        for idx in sorted(rows, key=int):
            r = rows[idx]
            self.tree.insert("", "end", iid=idx, text=f"mumu-{idx}",
                             values=(r["name"], r["state"], r["profile"], r["game"]))
        self.tree.selection_set([i for i in sel if i in rows])
        self._refresh_test_targets()
        self._sync_embed()

    def _need_sel(self) -> list[str]:
        sel = [i for i in self.selected() if i in self.instances]
        if not sel:
            messagebox.showinfo("請選擇", "請先在清單中選擇實例")
        return sel

    def start_sel(self):
        for i in self._need_sel():
            self.bg(f"啟動 mumu-{i}", mumu.launch, i)

    def stop_sel(self):
        for i in self._need_sel():
            self.bg(f"關閉 mumu-{i}", mumu.shutdown, i)

    def create_inst(self):
        self.bg("新增 MuMu 實例", lambda: f"mumu-{mumu.create()}")

    def clone_inst(self):
        sel = self._need_sel()
        if len(sel) != 1:
            if sel:
                messagebox.showinfo("複製", "請只選一台來源實例（需先關機）")
            return
        self.bg(f"複製 mumu-{sel[0]}", lambda: f"mumu-{mumu.clone(sel[0])}")

    def delete_sel(self):
        sel = self._need_sel()
        names = "、".join(f"mumu-{i}（{self.instances[i]['name']}）" for i in sel)
        if sel and messagebox.askyesno("刪除測試模擬器", f"確定刪除 {names}？\n模擬器與裡面的資料（含登入的測試帳號）都無法復原。",
                                       icon="warning", default="no"):
            for i in sel:
                self.bg(f"刪除 mumu-{i}", mumu.delete, i)

    def apply_profile(self):
        pid = profile_from_choice(self.prof_var.get())
        for i in self._need_sel():
            self.bg(f"mumu-{i} 套用規格 {pid}", lambda i=i: profiles.apply_hardware(i, profiles.PROFILES[pid], log=self.log) and "已重開")

    def install_sel(self):
        pkg = self.game().package
        for i in self._need_sel():
            s = self.instances[i]["serial"]
            if self.instances[i]["state"] != "執行中":
                self.log(f"mumu-{i} 尚未開機")
                continue
            self.bg(f"mumu-{i} 安裝 {pkg}", install_game, s, pkg, self.log)

    def save_apk(self):
        sel = self._need_sel()
        if len(sel) == 1:
            pkg = self.game().package
            self.bg(f"從 mumu-{sel[0]} 儲存 APK", lambda: f"{len(save_apks(self.instances[sel[0]]['serial'], pkg))} 個檔案")

    def open_game_sel(self):
        g, target = self.game(), self.target_var.get()
        from ai_game_tester.device import Device
        for i in self._need_sel():
            d = Device(self.instances[i]["serial"])
            uri = g.uri_for(target)
            self.bg(f"mumu-{i} 開啟 {g.name}", (lambda d=d, uri=uri: d.open_uri(uri)) if uri else
                    (lambda d=d: d.launch_app(g.package)))

    # ================= 測試分頁 =================

    def _build_test_tab(self):
        f = ttk.Frame(self.nb, padding=8)
        self.nb.add(f, text="測試")
        g = ttk.LabelFrame(f, text="受測遊戲", padding=6)
        g.pack(fill="x")
        self.game_var = tk.StringVar(value="Roblox")
        self.pkg_var = tk.StringVar(value=games.ROBLOX.package)
        self.target_var = tk.StringVar()
        ttk.Label(g, text="遊戲").grid(row=0, column=0, sticky="w")
        cb = ttk.Combobox(g, textvariable=self.game_var, values=[p.name for p in games.PRESETS.values()] + [CUSTOM_GAME],
                          state="readonly", width=22)
        cb.grid(row=0, column=1, sticky="w")
        cb.bind("<<ComboboxSelected>>", lambda e: self._game_changed())
        ttk.Label(g, text="套件名稱").grid(row=0, column=2, padx=(10, 2))
        self.pkg_entry = ttk.Entry(g, textvariable=self.pkg_var, width=26, state="disabled")
        self.pkg_entry.grid(row=0, column=3, sticky="w")
        self.target_lbl = ttk.Label(g, text="Place ID")
        self.target_lbl.grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Entry(g, textvariable=self.target_var, width=20).grid(row=1, column=1, sticky="w", pady=(4, 0))
        self.target_help = ttk.Label(g, text=games.ROBLOX.target_label, foreground="gray")
        self.target_help.grid(row=1, column=2, columnspan=2, sticky="w", padx=(10, 0))

        m = ttk.LabelFrame(f, text="測試方式", padding=6)
        m.pack(fill="x", pady=6)
        self.mode_var = tk.StringVar(value="hybrid")
        for i, (v, t) in enumerate([("ai", "Claude 操控"), ("hybrid", "Claude＋隨機壓測"), ("monkey", "純隨機壓測")]):
            ttk.Radiobutton(m, text=t, value=v, variable=self.mode_var).grid(row=0, column=i, sticky="w", padx=4)
        self.model_var = tk.StringVar(value=config.DEFAULT_MODEL)
        self.effort_var = tk.StringVar(value=config.DEFAULT_EFFORT)
        self.dur_var = tk.StringVar(value="30")
        self.int_var = tk.StringVar(value="medium")
        self.disrupt_var = tk.BooleanVar(value=True)
        self.hw_var = tk.BooleanVar(value=True)
        ttk.Label(m, text="模型").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Combobox(m, textvariable=self.model_var, values=MODELS, width=18).grid(row=1, column=1, sticky="w", pady=(6, 0))
        ttk.Label(m, text="思考深度").grid(row=1, column=2, sticky="e", pady=(6, 0))
        ttk.Combobox(m, textvariable=self.effort_var, values=["low", "medium", "high", "xhigh"], state="readonly",
                     width=8).grid(row=1, column=3, sticky="w", pady=(6, 0))
        ttk.Label(m, text="時間（分鐘）").grid(row=2, column=0, sticky="w")
        ttk.Spinbox(m, textvariable=self.dur_var, from_=1, to=1440, width=8).grid(row=2, column=1, sticky="w")
        ttk.Label(m, text="隨機強度").grid(row=2, column=2, sticky="e")
        ttk.Combobox(m, textvariable=self.int_var, values=["low", "medium", "high"], state="readonly",
                     width=8).grid(row=2, column=3, sticky="w")
        ttk.Checkbutton(m, text="允許切背景／斷網／重開遊戲", variable=self.disrupt_var).grid(row=3, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(m, text="測試前套用各實例規格（需要時重開）", variable=self.hw_var).grid(row=3, column=2, columnspan=2, sticky="w")
        ttk.Label(m, text="測試重點（給 Claude，可留空）").grid(row=4, column=0, columnspan=4, sticky="w", pady=(6, 0))
        self.focus = tk.Text(m, height=3, width=60, wrap="word")
        self.focus.grid(row=5, column=0, columnspan=4, sticky="we")

        t = ttk.LabelFrame(f, text="參與測試的實例（多選）與規格", padding=6)
        t.pack(fill="x")
        self.ttree = ttk.Treeview(t, columns=("profile",), height=4, selectmode="extended")
        self.ttree.heading("#0", text="實例")
        self.ttree.heading("profile", text="測試規格")
        self.ttree.column("#0", width=90)
        self.ttree.column("profile", width=220)
        self.ttree.grid(row=0, column=0, rowspan=3, sticky="we")
        self.tprof_var = tk.StringVar(value=PROFILE_CHOICES[0])
        ttk.Combobox(t, textvariable=self.tprof_var, values=PROFILE_CHOICES, state="readonly", width=20).grid(row=0, column=1, padx=4)
        ttk.Button(t, text="設定給選取", command=self._set_test_profile).grid(row=1, column=1, padx=4)
        ttk.Button(t, text="自動分配（低→高）", command=self._auto_profiles).grid(row=2, column=1, padx=4)

        b = ttk.Frame(f)
        b.pack(fill="x", pady=6)
        self.start_btn = ttk.Button(b, text="▶ 開始測試", command=self.start_test)
        self.start_btn.pack(side="left")
        ttk.Button(b, text="■ 停止", command=self.stop_test).pack(side="left", padx=4)
        ttk.Button(b, text="開啟最新報告", command=self.open_latest_report).pack(side="left")
        ttk.Button(b, text="遊戲知識庫", command=self.open_knowledge).pack(side="left", padx=4)

        cols = ("state", "step", "fps", "cpu", "mem", "bugs", "restarts", "cost")
        self.stree = ttk.Treeview(f, columns=cols, height=4)
        self.stree.heading("#0", text="實例")
        self.stree.column("#0", width=150)
        for c, h, w in zip(cols, ("狀態", "步/操作", "FPS", "CPU%", "記憶體MB", "問題", "重開", "花費$"),
                           (110, 70, 55, 55, 75, 50, 50, 60)):
            self.stree.heading(c, text=h)
            self.stree.column(c, width=w, anchor="center")
        self.stree.pack(fill="x")
        self.plan_var = tk.StringVar()
        ttk.Label(f, textvariable=self.plan_var, foreground="#1757ac", wraplength=600, justify="left").pack(fill="x", pady=4)

    def _preset(self) -> games.Game | None:
        return next((p for p in games.PRESETS.values() if p.name == self.game_var.get()), None)

    def _game_changed(self):
        preset = self._preset()
        self.pkg_entry.configure(state="disabled" if preset else "normal")
        if preset:
            self.pkg_var.set(preset.package)
        self.target_lbl.configure(text="Place ID" if preset is games.ROBLOX else "目標")
        self.target_help.configure(text=(preset or games.custom("x")).target_label)
        if preset and not preset.allow_disruptive:
            self.disrupt_var.set(False)
        if preset and preset.default_focus:
            self.log(f"{preset.name}：測試重點留空時，Claude 會照這款遊戲的預設任務進行")

    def game(self) -> games.Game:
        return self._preset() or games.custom(self.pkg_var.get().strip())

    def _refresh_test_targets(self):
        sel = set(self.ttree.selection())
        self.ttree.delete(*self.ttree.get_children())
        for idx in sorted(self.instances, key=int):
            r = self.instances[idx]
            if not r["managed"]:
                continue
            pid = self.test_profiles.get(idx, r["profile_id"])
            name = profiles.PROFILES[pid].name if pid in profiles.PROFILES else "（不變更）"
            self.ttree.insert("", "end", iid=idx, text=f"mumu-{idx}", values=(name,))
        self.ttree.selection_set([i for i in sel if self.ttree.exists(i)])

    def _set_test_profile(self):
        pid = profile_from_choice(self.tprof_var.get())
        for i in self.ttree.selection():
            self.test_profiles[i] = pid
        self._refresh_test_targets()

    def _auto_profiles(self):
        order = ["low", "mid", "flagship", "entry", "high", "tablet", "weaknet"]
        items = list(self.ttree.selection()) or list(self.ttree.get_children())
        for n, i in enumerate(items):
            self.test_profiles[i] = order[n % len(order)]
        self._refresh_test_targets()

    def start_test(self):
        if self.session and self.session.is_alive():
            messagebox.showinfo("測試中", "已有測試在執行")
            return
        targets = list(self.ttree.selection())
        if not targets:
            messagebox.showinfo("選擇實例", "請在「參與測試的實例」中選擇至少一台")
            return
        g = self.game()
        if not g.package:
            messagebox.showwarning("套件名稱", "請輸入受測遊戲的套件名稱")
            return
        try:
            dur = float(self.dur_var.get())
        except ValueError:
            dur = 30
        opts = RunOptions(mode=self.mode_var.get(), target=self.target_var.get().strip(), duration_min=dur,
                          model=self.model_var.get().strip(), effort=self.effort_var.get(),
                          focus=self.focus.get("1.0", "end").strip(), intensity=self.int_var.get(),
                          disruptive=self.disrupt_var.get())
        plan = [(i, self.test_profiles.get(i, self.instances[i]["profile_id"])) for i in targets]
        self.session = Session(plan, g, opts, apply_hardware=self.hw_var.get(), log=self.log,
                               on_done=lambda s: self.after(0, self._session_done, s))
        self.session.start()
        self.log(f"開始測試：{', '.join(f'mumu-{i}' for i, _ in plan)}，結果存到 {self.session.dir}")
        self.nb.select(1)

    def stop_test(self):
        if self.session:
            self.session.stop()
            self.log("已要求停止測試（各實例收尾後產生報告）")

    def _session_done(self, s: Session):
        self.refresh_bugs()
        if s.report_path and messagebox.askyesno("測試完成", f"測試完成，要開啟報告嗎？\n{s.report_path}"):
            webbrowser.open(s.report_path.as_uri())

    def open_latest_report(self):
        reps = sorted(config.RESULTS_DIR.glob("*/report.html"))
        if not reps:
            dirs = sorted(d for d in config.RESULTS_DIR.iterdir() if d.is_dir()) if config.RESULTS_DIR.exists() else []
            if not dirs:
                messagebox.showinfo("報告", "還沒有測試結果")
                return
            reps = [report.build(dirs[-1])]
        webbrowser.open(reps[-1].as_uri())

    def open_knowledge(self):
        """打開目前遊戲（＋目標）的知識庫：AI 學到的操作、功能覆蓋率、跨規格問題判斷。"""
        g = self.game()
        kn = GameKnowledge(g.package, self.target_var.get().strip(), g.name)
        md = kn.folder / "knowledge.md"
        if not md.exists():
            messagebox.showinfo("遊戲知識庫", f"{g.name} 還沒有知識庫。\n用 ai 或 hybrid 模式測試後，AI 會自動建立。")
            return
        os.startfile(md)

    # ================= Bug 分頁 =================

    def _build_bug_tab(self):
        f = ttk.Frame(self.nb, padding=8)
        self.nb.add(f, text="Bug")
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Button(top, text="重新整理", command=self.refresh_bugs).pack(side="left")
        ttk.Button(top, text="開啟資料夾", command=self._open_bug_dir).pack(side="left", padx=4)
        self.sev_filter = tk.StringVar(value="全部")
        ttk.Combobox(top, textvariable=self.sev_filter, values=["全部", "嚴重", "重大", "輕微", "資訊"],
                     state="readonly", width=8).pack(side="left", padx=8)
        self.sev_filter.trace_add("write", lambda *_: self.refresh_bugs())
        cols = ("sev", "cat", "title", "inst", "n", "run")
        self.btree = ttk.Treeview(f, columns=cols, height=10, show="headings")
        for c, h, w in zip(cols, ("嚴重度", "類別", "標題", "實例・規格", "次數", "測試"), (60, 80, 300, 150, 45, 120)):
            self.btree.heading(c, text=h)
            self.btree.column(c, width=w, anchor="w" if c == "title" else "center")
        self.btree.pack(fill="both", expand=True, pady=4)
        self.btree.bind("<<TreeviewSelect>>", lambda e: self._show_bug())
        bottom = ttk.Frame(f)
        bottom.pack(fill="both", expand=True)
        self.bug_img = ttk.Label(bottom)
        self.bug_img.pack(side="left", padx=(0, 6))
        self.bug_text = scrolledtext.ScrolledText(bottom, height=12, wrap="word")
        self.bug_text.pack(side="left", fill="both", expand=True)
        self.bug_rows: dict[str, dict] = {}
        self.after(500, self.refresh_bugs)

    def refresh_bugs(self):
        rows = bugmod.load_all(config.RESULTS_DIR)
        flt = self.sev_filter.get()
        self.btree.delete(*self.btree.get_children())
        self.bug_rows = {}
        rows.sort(key=lambda b: (b["_run"], bugmod.SEVERITIES.index(b["severity"])), reverse=False)
        for n, b in enumerate(reversed(rows)):
            sev = bugmod.SEVERITY_ZH.get(b["severity"], b["severity"])
            if flt != "全部" and sev != flt:
                continue
            iid = f"b{n}"
            self.bug_rows[iid] = b
            self.btree.insert("", "end", iid=iid, values=(sev, bugmod.CATEGORY_ZH.get(b["category"], b["category"]),
                                                          b["title"], f"{b['instance']}・{b['profile']}",
                                                          b.get("occurrences", 1), b["_run"]))

    def _show_bug(self):
        sel = self.btree.selection()
        if not sel:
            return
        b = self.bug_rows[sel[0]]
        self.bug_text.delete("1.0", "end")
        steps = "\n".join(f"  {i + 1}. {s}" for i, s in enumerate(b.get("repro_steps", [])))
        m = b.get("metrics") or {}
        self.bug_text.insert("end", f"{b['id']}  {b['title']}\n\n{b['description']}\n\n重現步驟：\n{steps or '  （無）'}\n\n"
                             f"當下效能：FPS {m.get('fps', '?')}、CPU {m.get('cpu_app', '?')}%、記憶體 {m.get('mem_mb', '?')} MB\n"
                             f"來源：{'Claude 判斷' if b.get('source') == 'ai' else '自動偵測'}\n"
                             f"資料夾：{b['_dir']}\n" + (f"log：{b['log_file']}\n" if b.get("log_file") else ""))
        self.bug_img.configure(image="")
        if b.get("screenshot"):
            try:
                from PIL import Image, ImageTk
                im = Image.open(Path(b["_dir"]) / b["screenshot"])
                im.thumbnail((260, 260))
                self._bug_photo = ImageTk.PhotoImage(im)
                self.bug_img.configure(image=self._bug_photo)
            except OSError:
                pass

    def _open_bug_dir(self):
        sel = self.btree.selection()
        path = self.bug_rows[sel[0]]["_dir"] if sel else str(config.RESULTS_DIR)
        os.startfile(path)   # noqa: S606 — Windows 檔案總管

    # ================= 效能分頁 =================

    def _build_perf_tab(self):
        f = ttk.Frame(self.nb, padding=8)
        self.nb.add(f, text="效能")
        ttk.Label(f, text="即時效能（最近 5 分鐘）。每台模擬器一條線；FPS、CPU、記憶體分開三張圖。",
                  foreground="gray").pack(anchor="w")
        self.legend = ttk.Frame(f)
        self.legend.pack(fill="x", pady=4)
        self.perf = tk.Canvas(f, bg="white", highlightthickness=0)
        self.perf.pack(fill="both", expand=True)

    def _draw_perf(self):
        c = self.perf
        c.delete("all")
        runs = self.session.runs if self.session else []
        W, H = max(c.winfo_width(), 300), max(c.winfo_height(), 300)
        charts = [("fps", "FPS", ""), ("cpu_app", "遊戲 CPU %", "%"), ("mem_mb", "記憶體 MB", "")]
        ch = H / 3
        for k, (key, title, _) in enumerate(charts):
            y0, L, R, T, B = k * ch, 50, 12, 22, 18
            c.create_text(L, y0 + 10, text=title, anchor="w", fill="#666", font=("Microsoft JhengHei UI", 9))
            data = []
            for i, r in enumerate(runs):
                pts = [s for s in r.samples[-300:] if s.get("running")]
                if pts:
                    data.append((i, pts))
            vmax = max((max(p[key] for p in pts) for _, pts in data), default=0) * 1.1 or 1
            tmin = min((pts[0]["t"] for _, pts in data), default=0)
            tmax = max((pts[-1]["t"] for _, pts in data), default=1)
            span = max(1, tmax - tmin)
            for g in range(5):
                yy = y0 + T + (ch - T - B) * g / 4
                c.create_line(L, yy, W - R, yy, fill="#e4e4e4")
                c.create_text(L - 6, yy, text=f"{vmax * (1 - g / 4):.0f}", anchor="e", fill="#666", font=("Segoe UI", 8))
            for i, pts in data:
                xy = []
                for p in pts:
                    xy += [L + (W - L - R) * (p["t"] - tmin) / span, y0 + T + (ch - T - B) * (1 - p[key] / vmax)]
                if len(xy) >= 4:
                    c.create_line(*xy, fill=SERIES[i % 8], width=2)
        for w in self.legend.winfo_children():
            w.destroy()
        if len(runs) >= 2:
            for i, r in enumerate(runs):
                tk.Label(self.legend, text="■", fg=SERIES[i % 8]).pack(side="left")
                ttk.Label(self.legend, text=f"{r.name_}・{r.profile.name if r.profile else '預設'}").pack(side="left", padx=(0, 12))

    # ================= 日誌 =================

    def _build_log_tab(self):
        f = ttk.Frame(self.nb, padding=8)
        self.nb.add(f, text="日誌")
        self.logtext = scrolledtext.ScrolledText(f, wrap="word", font=("Consolas", 9))
        self.logtext.pack(fill="both", expand=True)

    # ================= 定時更新 =================

    def _tick(self):
        s = self.session
        if s:
            self.stree.delete(*self.stree.get_children())
            plans = []
            for r in s.runs:
                st = r.status
                self.stree.insert("", "end", text=f"{r.name_}・{r.profile.name if r.profile else '預設'}",
                                  values=(st.state, f"{st.step}/{st.actions}", st.fps, st.cpu, f"{st.mem:.0f}", st.bugs, st.restarts,
                                          f"{st.cost:.2f}"))
                if st.plan:
                    plans.append(f"{r.name_}［{st.feature}］{st.plan}")
            self.plan_var.set(f"工作階段：{s.state}\n" + "\n".join(plans))
            if self.nb.index("current") == 3:
                self._draw_perf()
        if int(time.time()) % 5 == 0:
            self.refresh()
            if s and s.is_alive() and int(time.time()) % 15 == 0:
                self.refresh_bugs()
        self.after(1000, self._tick)

    # ================= 嵌入畫面 =================

    def _sync_embed(self):
        if not self.embed_var.get():
            return
        want = {i: r["hwnd"] for i, r in self.instances.items() if r["managed"] and r["hwnd"]}
        changed = False
        for idx in list(self.slots):
            slot = self.slots[idx]
            if want.get(idx) != slot["hwnd"] or not embed.is_window(slot["hwnd"]):
                self._drop(idx, release=embed.is_window(slot["hwnd"]))
                changed = True
        taken = []
        for idx, hwnd in sorted(want.items(), key=lambda kv: int(kv[0])):
            if idx not in self.slots and embed.has_foreign_parent(hwnd):
                taken.append(f"mumu-{idx}")   # 已被別的程式（例如另一個控制器）嵌入：不搶，避免兩邊互搶閃爍
                continue
            if idx not in self.slots:
                frame = tk.Frame(self.area, bg="#202020")
                tk.Label(frame, text=f"mumu-{idx}", fg="white", bg="#3a3a3a").pack(fill="x")
                holder = tk.Frame(frame, bg="black")
                holder.pack(fill="both", expand=True)
                frame.update_idletasks()
                try:
                    info = embed.embed(hwnd, holder.winfo_id())
                except OSError as e:
                    frame.destroy()
                    self.screen_hint.set(f"mumu-{idx} 嵌入失敗：{e}")
                    continue
                self.slots[idx] = {"frame": frame, "holder": holder, "info": info, "hwnd": hwnd}
                changed = True
        if changed:
            self._layout()
        if taken:
            self.screen_hint.set(f"{'、'.join(taken)} 的畫面已被其他程式嵌入（例如皮克敏控制器），請在那邊取消嵌入")
        else:
            self.screen_hint.set("" if self.slots else "沒有執行中的測試台實例（在「模擬器」分頁按「新增實例」或「啟動」）")

    def _drop(self, idx, release):
        slot = self.slots.pop(idx)
        if release:
            embed.release(slot["info"])
        slot["frame"].destroy()

    def _layout(self):
        if not self.slots:
            return
        self.area.update_idletasks()
        W, H = self.area.winfo_width(), self.area.winfo_height()
        n = len(self.slots)
        cols = n if n <= 3 else (n + 1) // 2
        rows = (n + cols - 1) // cols
        cw, rh = (W - 6) // cols, (H - 6) // rows
        for k, idx in enumerate(sorted(self.slots, key=int)):
            r, col = divmod(k, cols)
            slot = self.slots[idx]
            slot["frame"].place(x=3 + col * cw, y=3 + r * rh, width=cw - 6, height=rh - 6)
            slot["frame"].update_idletasks()
            embed.fit(slot["hwnd"], slot["holder"].winfo_width(), slot["holder"].winfo_height())

    def _toggle_embed(self):
        if self.embed_var.get():
            self._sync_embed()
        else:
            for idx in list(self.slots):
                self._drop(idx, release=True)

    def _on_close(self):
        if self.session and self.session.is_alive():
            if not messagebox.askyesno("離開", "測試還在執行，確定要停止並離開？"):
                return
            self.session.stop()
        for idx in list(self.slots):
            self._drop(idx, release=True)
        self.destroy()


if __name__ == "__main__":
    Console().mainloop()
