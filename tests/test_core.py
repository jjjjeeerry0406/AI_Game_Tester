"""單元測試（不需要模擬器）：python -m unittest discover -s tests"""
from __future__ import annotations

import csv
import io
import json
import random
import tempfile
import time
import unittest
from pathlib import Path

from PIL import Image

from ai_game_tester import actions, agent, bugs, config, metrics, monkey, profiles, report


class FakeDev:
    def __init__(self, outputs=None):
        self.outputs = outputs or {}
        self.cmds = []
        self.fg = ""

    def foreground_package(self):
        return self.fg

    def shell(self, cmd, timeout=60, check=False):
        self.cmds.append(cmd)
        for k, v in self.outputs.items():
            if k in cmd:
                return v
        return ""

    def tap(self, x, y):
        self.cmds.append(f"tap {x} {y}")

    def swipe(self, *a, **k):
        self.cmds.append(f"swipe {a}")

    def long_press(self, x, y, ms):
        self.cmds.append(f"long {x} {y} {ms}")

    def rapid_tap(self, x, y, n):
        self.cmds.append(f"rapid {x} {y} {n}")

    def key(self, c):
        self.cmds.append(f"key {c}")

    def text(self, s):
        self.cmds.append(f"text {s}")

    def launch_app(self, pkg):
        self.cmds.append(f"launch {pkg}")

    def ensure_root(self):
        return True


class TestProfiles(unittest.TestCase):
    def test_hardware_settings(self):
        p = profiles.PROFILES["low"]
        s = profiles.hardware_settings(p)
        self.assertEqual(s["performance_mode"], "custom")
        self.assertEqual(s["performance_cpu.custom"], 2)
        self.assertEqual(s["resolution_width.custom"], "720.000000")
        self.assertEqual(s["gpu_mode"], "low")

    def test_mem_snaps_to_allowed_step(self):
        p = profiles.Profile("x", "x", 2, 2.4, 720, 1280, 320, "low", 30, "b", "m")
        self.assertEqual(profiles.hardware_settings(p)["performance_mem.custom"], "2.000000")

    def test_all_profiles_valid(self):
        for p in profiles.PROFILES.values():
            self.assertIn(p.gpu, ("low", "middle", "high"))
            self.assertIn(p.network, profiles.NETWORKS)
            self.assertTrue(380 <= p.width <= 4096 and 380 <= p.height <= 4096)


class TestMonkey(unittest.TestCase):
    def test_actions_in_bounds(self):
        rnd = random.Random(1)
        for _ in range(200):
            for a in monkey.actions(1600, 900, "high", rnd):
                self.assertIn(a["type"], agent.ACTION_TYPES)
                self.assertTrue(0 <= a["x"] < 1600 and 0 <= a["y"] < 900, a)

    def test_no_disruptive(self):
        rnd = random.Random(2)
        for _ in range(300):
            for a in monkey.actions(1000, 1000, "high", rnd, allow_disruptive=False):
                self.assertNotIn(a["type"], ("background_resume", "network_drop"))


class TestActions(unittest.TestCase):
    def test_clamp_and_execute(self):
        d = FakeDev()
        desc = actions.execute(d, {"type": "tap", "x": 5000, "y": -3}, (1600, 900), "pkg", lambda: None)
        self.assertEqual(desc, "tap(1599,0)")
        actions.execute(d, {"type": "rapid_tap", "x": 10, "y": 10, "count": 999}, (100, 100), "pkg", lambda: None)
        self.assertIn("rapid 10 10 100", d.cmds)

    def test_network_drop_keeps_adb_and_self_restores(self):
        d = FakeDev({"ip route": "8.8.8.8 via 10.0.2.2 dev wlan0 src 10.0.2.15"})
        actions.execute(d, {"type": "network_drop", "ms": 1000}, (100, 100), "pkg", lambda: None)
        cmd = d.cmds[-1]
        self.assertIn("--dport 5555 -j RETURN", cmd)                     # adb 放行
        self.assertLess(cmd.index("5555"), cmd.index("-A AGT_DROP -j DROP"))
        self.assertIn("nohup sh -c 'sleep 1;", cmd)                       # 模擬器內自動恢復


class TestBugs(unittest.TestCase):
    def test_dedupe(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = bugs.BugStore(Path(tmp), "mumu-2", "低階")
            b1, new1 = st.add(category="performance", title="FPS 持續低於 20（平均 12）", description="a")
            b2, new2 = st.add(category="performance", title="FPS 持續低於 20（平均 15）", description="b",
                              severity="critical")
            self.assertTrue(new1)
            self.assertFalse(new2)
            self.assertEqual(b1.occurrences, 2)
            self.assertEqual(b1.severity, "critical")
            data = json.loads((Path(tmp) / "bugs.json").read_text(encoding="utf-8"))
            self.assertEqual(len(data), 1)

    def test_load_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "run1" / "mumu-2_low"
            st = bugs.BugStore(d, "mumu-2", "低階")
            st.add(category="crash", title="閃退", description="x", screenshot_png=b"\x89PNG fake")
            rows = bugs.load_all(Path(tmp))
            self.assertEqual(rows[0]["_run"], "run1")
            self.assertTrue((d / rows[0]["screenshot"]).exists())


class TestMetrics(unittest.TestCase):
    def test_find_layer_android15(self):
        out = ("RequestedLayerState{a71811a SurfaceView[com.x.game/com.x.Main]#165 parentId=164 z=-2}\n"
               "RequestedLayerState{Background for a71811a SurfaceView[com.x.game/com.x.Main]#167 parentId=165}\n"
               "RequestedLayerState{a71811a SurfaceView[com.x.game/com.x.Main](BLAST)#166 parentId=165}\n")
        self.assertEqual(metrics.find_layer(FakeDev({"--list": out}), "com.x.game"),
                         "a71811a SurfaceView[com.x.game/com.x.Main](BLAST)#166")

    def test_find_layer_legacy(self):
        out = "SurfaceView - com.x.game/com.x.Main#0\ncom.x.game/com.x.Main#1\n"
        self.assertEqual(metrics.find_layer(FakeDev({"--list": out}), "com.x.game"), "SurfaceView - com.x.game/com.x.Main#0")

    def test_frames_fps(self):
        ts = [1_000_000_000 + i * 16_666_667 for i in range(61)]
        out = "16666666\n" + "".join(f"{t} {t} {t}\n" for t in ts) + f"0 {metrics.PENDING} 0\n"
        s = metrics.Sampler(FakeDev({"--latency": out}), "com.x.game", lambda x: None)
        s.layer = "L"
        fps, p50, fmax, jank = s._frames()
        self.assertAlmostEqual(fps, 60, delta=0.5)
        self.assertAlmostEqual(p50, 16.7, delta=0.1)
        self.assertEqual(jank, 0)
        self.assertEqual(s._frames(), (0.0, 0.0, 0.0, 0))   # 沒有新畫格
        self.assertEqual(s.layer, "L")
        s._frames()                                          # 連續第 2 次沒畫格 → 重新找圖層
        self.assertIsNone(s.layer)

    def test_summarize(self):
        rows = [{"t": i, "fps": 60 if i % 10 else 30, "jank": 1, "cpu_app": 20, "mem_mb": 500 + i,
                 "net_rx_kbs": 1, "running": True} for i in range(100)]
        s = metrics.summarize(rows, [16.7] * 990 + [100] * 10)
        self.assertEqual(s["mem_peak_mb"], 599)
        self.assertEqual(s["fps_1pct_low"], 10.0)
        self.assertLess(s["fps_avg"], 60)


class TestLogMonitor(unittest.TestCase):
    def _events(self, lines):
        from ai_game_tester.monitor import LogMonitor
        got = []
        m = LogMonitor(FakeDev(), "com.roblox.client", got.append, ["disconnected", "error code:"],
                       get_pid=lambda: 1954)
        for line in lines:
            m._line(line)
        return [e["kind"] for e in got]

    def test_warning_ignored(self):
        self.assertEqual(self._events([
            "12-13 20:39:34.103  1954  2301 I Roblox  : 12:39:34Z,5.8,a2,6,Warning [FLog::CreatorWarning] "
            "Warning: Disconnected handler discarded",
            "12-13 20:39:35.103  1954  2301 W Roblox  : Error Code: 277 (logged at warning level)",
        ]), [])

    def test_real_error_reported(self):
        self.assertEqual(self._events([
            "12-13 20:39:43.321  1954  2301 I Roblox  : 12:39:43Z,14.3,80,6 [DFLog::SignalRCoreError] "
            "ID: 1 Disconnected - stop()",
        ]), ["game_error"])

    def test_native_crash_with_truncated_process_name(self):
        from ai_game_tester.monitor import LogMonitor
        got = []
        m = LogMonitor(FakeDev(), "com.shatteredpixel.shatteredpixeldungeon", got.append, get_pid=lambda: None)
        m._line("12-13 22:40:56.912 20601 20640 F libc    : Fatal signal 11 (SIGSEGV), code 2 (SEGV_ACCERR), "
                "fault addr 0x7a1c in tid 20640 (GLThread 12), pid 20601 (redpixeldungeon)")
        self.assertEqual([e["kind"] for e in got], ["native_crash"])

    def test_native_crash_of_other_app_ignored(self):
        from ai_game_tester.monitor import LogMonitor
        got = []
        m = LogMonitor(FakeDev(), "com.shatteredpixel.shatteredpixeldungeon", got.append, get_pid=lambda: 20601)
        m._line("12-13 22:40:56.912  3333  3340 F libc    : Fatal signal 6 (SIGABRT), pid 3333 (com.other.app)")
        self.assertEqual(got, [])


class TestDisruptionGrace(unittest.TestCase):
    def _run(self):
        from ai_game_tester import games
        from ai_game_tester.runner import RunOptions, TestRun
        r = TestRun("9", "x", games.ROBLOX, None, RunOptions(), Path(tempfile.mkdtemp()), log=lambda m: None)
        r.dev = FakeDev()
        return r

    def test_disconnect_after_network_drop_ignored(self):
        r = self._run()
        ev = {"kind": "game_error", "line": "I Roblox : [DFLog::SignalRCoreError] Disconnected - stop()",
              "context": []}
        r._note_disruptive({"type": "network_drop", "ms": 3000})
        r.on_log_event(ev)
        self.assertEqual(len(r.bugs.bugs), 0)
        r._net_grace_until = 0                     # 寬限期過後 → 照常回報
        r.on_log_event(ev)
        self.assertEqual(len(r.bugs.bugs), 1)

    def test_no_freeze_right_after_resume(self):
        from ai_game_tester.metrics import Sample
        r = self._run()
        r._rule_state["continuous"] = True
        r._note_disruptive({"type": "background_resume", "ms": 3000})
        for t in range(30, 45):
            s = Sample(float(t), 0.0, 0, 0, 0, 10, 50, 500, 900, 0, 0, True, True)
            r.samples.append(s.__dict__.copy())
            r._check_rules(s)
        self.assertEqual(len(r.bugs.bugs), 0)
        r._resume_grace_until = 0                  # 寬限期過後真的凍結 → 照常回報
        r._check_rules(s)
        self.assertEqual([b.category for b in r.bugs.bugs.values()], ["freeze"])


class TestScreenAndNativeCrash(unittest.TestCase):
    def _run(self):
        from ai_game_tester import games
        from ai_game_tester.runner import RunOptions, TestRun
        g = games.Game(id="spd", name="SPD", package="com.shatteredpixel.shatteredpixeldungeon")
        r = TestRun("9", "x", g, None, RunOptions(), Path(tempfile.mkdtemp()), log=lambda m: None)
        r.dev = FakeDev()
        r._screenshot = lambda: None
        return r

    @staticmethod
    def _png(draw_text: bool):
        from PIL import Image, ImageDraw
        im = Image.new("RGB", (640, 360), (0, 0, 0))
        if draw_text:   # 黑底選單：中間有亮色文字和圖示
            d = ImageDraw.Draw(im)
            d.rectangle((250, 60, 390, 90), fill=(255, 220, 0))
            for x in range(120, 520, 80):
                d.rectangle((x, 200, x + 40, 260), fill=(180, 180, 180))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue()

    def test_dark_menu_is_not_black_screen(self):
        r = self._run()
        r._black_since = time.time() - 999
        r._check_screen(self._png(True))
        self.assertEqual(len(r.bugs.bugs), 0)
        r._black_since = time.time() - 999         # 真的全黑 → 回報
        r._check_screen(self._png(False))
        self.assertEqual([b.title for b in r.bugs.bugs.values()], ["畫面全黑"])

    def test_no_screen_checks_outside_game(self):
        r = self._run()
        r.dev.fg = "com.android.vending"
        r._black_since = time.time() - 999
        for _ in range(8):
            self.assertFalse(r._check_screen(self._png(False)))
        self.assertEqual(len(r.bugs.bugs), 0)
        self.assertTrue(any("com.android.vending" in h for h in r.history))
        r.dev.fg = r.game.package
        self.assertTrue(r._check_screen(self._png(True)))

    def test_freeze_needs_time_not_just_fast_actions(self):
        r = self._run()
        png = self._png(True)
        for _ in range(10):                        # 操作很快：10 次都沒變化，但只過了一瞬間
            r._check_screen(png)
        self.assertEqual(len(r.bugs.bugs), 0)
        r._same_since -= config.FREEZE_SECONDS     # 同一個畫面持續夠久 → 回報
        r._check_screen(png)
        self.assertEqual([b.category for b in r.bugs.bugs.values()], ["freeze"])

    def test_log_display_error_does_not_abort(self):
        r = self._run()

        def bad(msg):
            raise UnicodeEncodeError("cp950", msg, 0, 1, "illegal multibyte sequence")
        r._log = bad
        r.log("發現 BUG-001［major/freeze］")      # 不應該拋出
        self.assertIn("BUG-001", (r.dir / "run.log").read_text(encoding="utf-8"))

    def test_native_crash_uses_tombstone(self):
        r = self._run()
        r.dev.outputs = {"/data/tombstones": (
            "signal 11 (SIGSEGV), code 2 (SEGV_ACCERR), fault addr 0x7a1c\n"
            "      #00 pc 000000000001a2b9  /vendor/lib64/egl/libEGL_kona.so (glUtilsPackPointerData+633)\n"
            "      #01 pc 0000000000043c10  /vendor/lib64/libGLESv2_enc_ext.so (glVertexAttribPointerData_enc_x64+96)\n")}
        r.on_log_event({"kind": "native_crash", "context": ["ctx"],
                        "line": "F libc : Fatal signal 11 (SIGSEGV), code 2, pid 20601 (redpixeldungeon)"})
        (b,) = r.bugs.bugs.values()
        self.assertEqual(b.title, "原生程式閃退：SIGSEGV 於 libEGL_kona.so（glUtilsPackPointerData）")
        self.assertIn("模擬器的繪圖轉譯層", b.description)


class TestKnowledge(unittest.TestCase):
    def _kn(self, folder=None):
        from ai_game_tester.knowledge import GameKnowledge
        kn = GameKnowledge("com.x.game", "123", "X", folder=folder or Path(tempfile.mkdtemp()))
        kn.join("mumu-2", "low")
        kn.join("mumu-3", "flagship")
        return kn

    def _bug(self, title, steps=("[step 3] shop: tap(1,2)",), cat="ui"):
        return bugs.Bug("BUG-001", 0, 0, "mumu-2", "低階", "major", cat, title, "d", list(steps))

    def test_learn_and_persist(self):
        folder = Path(tempfile.mkdtemp())
        kn = self._kn(folder)
        kn.learn([{"kind": "control", "name": "Joystick", "text": "drag bottom-left"},
                  {"kind": "feature_path", "name": "Shop", "text": "cart icon top-right"},
                  {"kind": "bogus", "name": "x", "text": "y"}])
        kn.learn([{"kind": "control", "name": "joystick", "text": "drag from (90,620)"}])   # 同名取代
        kn.save()
        kn2 = self._kn(folder)
        self.assertEqual([n["text"] for n in kn2.data["notes"]["control"]], ["drag from (90,620)"])
        self.assertEqual(kn2.data["features"]["Shop"]["how_to_reach"], "cart icon top-right")
        self.assertIn("drag from (90,620)", kn2.prompt_context("mumu-2"))
        self.assertIn("操作方式", (folder / "knowledge.md").read_text(encoding="utf-8"))

    def test_instances_split_features(self):
        kn = self._kn()
        kn.record_step("mumu-2", "", ["Shop", "Inventory"])
        a2, a3 = kn.assignment("mumu-2"), kn.assignment("mumu-3")
        self.assertEqual({a2["name"], a3["name"]}, {"Shop", "Inventory"})   # 不重複
        self.assertIn("mumu-3", kn.prompt_context("mumu-2"))                  # 知道別台在做什麼
        kn.finish_assignment("mumu-2", "done")
        kn.record_step("mumu-2", a2["name"], [])
        self.assertEqual(kn.assignment("mumu-2")["kind"], "feature")

    def test_assignment_expires_after_steps(self):
        from ai_game_tester.knowledge import FEATURE_STEPS
        kn = self._kn()
        kn.record_step("mumu-2", "", ["A", "B"])
        first = kn.assignment("mumu-2")["name"]
        for _ in range(FEATURE_STEPS):
            kn.record_step("mumu-2", first, [])
        self.assertNotEqual(kn.assignment("mumu-2")["name"], first)

    def test_cross_profile_verification(self):
        from ai_game_tester.bugs import signature
        kn = self._kn()
        b = self._bug("商店關閉按鈕沒反應")
        self.assertTrue(kn.record_bug("mumu-2", b, can_verify=True))
        self.assertEqual(kn.scope(signature("ui", b.title)), "single")
        a = kn.assignment("mumu-3")                    # 另一個規格優先接重現任務
        self.assertEqual(a["kind"], "verify")
        self.assertEqual(a["repro_steps"], b.repro_steps)
        self.assertIsNone(next((x for x in [kn.assignment("mumu-2")] if x and x["kind"] == "verify"), None))
        kn.finish_assignment("mumu-3", "not_reproduced")
        self.assertEqual(kn.scope(signature("ui", b.title)), "unreproduced")

    def test_scope_all_when_reproduced(self):
        from ai_game_tester.bugs import signature
        kn = self._kn()
        b = self._bug("背包數量不更新")
        kn.record_bug("mumu-2", b, can_verify=True)
        kn.assignment("mumu-3")
        kn.record_bug("mumu-3", b, can_verify=True)    # 重現中的那台自己也偵測到 → 算重現
        self.assertEqual(kn.scope(signature("ui", b.title)), "all")
        self.assertIsNone(kn.claims.get("mumu-3"))

    def test_scope_spec(self):
        from ai_game_tester.bugs import signature
        kn = self._kn()
        kn.join("mumu-4", "mid")
        b = self._bug("FPS 持續低於 20", steps=(), cat="performance")
        kn.record_bug("mumu-2", b, can_verify=False)
        kn.record_bug("mumu-4", b, can_verify=False)
        self.assertEqual(kn.verify_queue, [])          # 隨機操作的問題不排重現
        self.assertEqual(kn.scope(signature("performance", b.title)), "spec")   # flagship 沒有

    def test_regression(self):
        kn = self._kn()
        self.assertEqual(kn.add_run("mumu-2", "r1", "low", {"fps_avg": 30, "mem_peak_mb": 1000}, 1), {})
        reg = kn.add_run("mumu-2", "r2", "low", {"fps_avg": 24, "mem_peak_mb": 1050}, 1)
        self.assertEqual(reg["previous"], "r1")
        self.assertEqual(reg["regressed"], ["平均 FPS"])      # FPS -20% 退步；記憶體 +5% 不算
        self.assertEqual(kn.add_run("mumu-3", "r2", "flagship", {"fps_avg": 60}, 0), {})   # 不同規格不比


class TestAgent(unittest.TestCase):
    def test_prepare_image_scale(self):
        im = Image.new("RGB", (900, 1600), "white")
        buf = io.BytesIO()
        im.save(buf, "PNG")
        b64, scale, size = agent.prepare_image(buf.getvalue(), 1024)
        self.assertEqual(size, (576, 1024))
        self.assertAlmostEqual(scale, 1600 / 1024)

    def test_schema_strict(self):
        def check(node):
            if node.get("type") == "object":
                self.assertFalse(node.get("additionalProperties", True))
                self.assertEqual(set(node["required"]), set(node["properties"]))
                for v in node["properties"].values():
                    check(v)
            if node.get("type") == "array":
                check(node["items"])
        check(agent.SCHEMA)


class TestReport(unittest.TestCase):
    def test_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            for name, pid, fps in (("mumu-2_low", "low", 24), ("mumu-3_flagship", "flagship", 60)):
                d = run / name
                st = bugs.BugStore(d, name.split("_")[0], pid)
                st.add(category="ui", title="按鈕文字被截斷", description="<script>x</script>", source="ai")
                with open(d / "metrics.csv", "w", newline="", encoding="utf-8") as f:
                    w = csv.DictWriter(f, fieldnames=["t", "fps", "cpu_app", "mem_mb", "running"])
                    w.writeheader()
                    for t in range(0, 120, 1):
                        w.writerow({"t": t, "fps": fps, "cpu_app": 30, "mem_mb": 800, "running": True})
                (d / "summary.json").write_text(json.dumps({
                    "instance": name.split("_")[0], "game": "Roblox", "mode": "hybrid", "started": 0,
                    "profile": profiles.PROFILES[pid].to_dict(), "metrics": {"fps_avg": fps}, "restarts": 0}),
                    encoding="utf-8")
            html = report.build(run).read_text(encoding="utf-8")
            self.assertIn("規格比較", html)
            self.assertIn("&lt;script&gt;", html)      # 內容有跳脫
            self.assertIn("旗艦手機", html)

    def test_verdict(self):
        self.assertEqual(report.verdict({"fps_avg": 58, "fps_1pct_low": 40}, [])[0], "good")
        self.assertEqual(report.verdict({"fps_avg": 58}, [{"severity": "critical"}])[0], "critical")
        self.assertEqual(report.verdict({"fps_avg": 25}, [])[0], "warning")


if __name__ == "__main__":
    unittest.main()


class TestAgentDecide(unittest.TestCase):
    def _tester(self, response):
        from types import SimpleNamespace as NS
        t = agent.ClaudeTester.__new__(agent.ClaudeTester)
        import anthropic
        t.anthropic, t.model, t.effort, t.system, t.log = anthropic, "claude-opus-5-5", "medium", "s", lambda m: None
        t.usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "calls": 0}
        t.disabled_reason, t.use_fallbacks = "", True
        calls = []

        def create(**kw):
            calls.append(kw)
            return response
        t.client = NS(beta=NS(messages=NS(create=create)), messages=NS(create=create))
        return t, calls

    def _png(self):
        buf = io.BytesIO()
        Image.new("RGB", (1600, 900)).save(buf, "PNG")
        return buf.getvalue()

    def test_parse_and_filter(self):
        from types import SimpleNamespace as NS
        body = {"screen": "s", "state": "in_game", "feature": "jump", "plan": "p", "bugs": [], "features_seen": [],
                "actions": [{"type": "tap", "x": 10, "y": 20, "x2": 0, "y2": 0, "ms": 0, "count": 0, "text": ""},
                            {"type": "evil", "x": 0, "y": 0, "x2": 0, "y2": 0, "ms": 0, "count": 0, "text": ""}]}
        resp = NS(stop_reason="end_turn", content=[NS(type="text", text=json.dumps(body))],
                  usage=NS(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0,
                           cache_creation_input_tokens=0))
        t, calls = self._tester(resp)
        d, scale = t.decide(self._png(), "ctx")
        self.assertEqual([a["type"] for a in d["actions"]], ["tap"])
        self.assertAlmostEqual(scale, 1600 / 1024)
        self.assertEqual(calls[0]["fallbacks"], "default")
        self.assertEqual(calls[0]["output_config"]["format"]["type"], "json_schema")
        self.assertGreater(t.cost_usd(), 0)

    def test_refusal_returns_none(self):
        from types import SimpleNamespace as NS
        resp = NS(stop_reason="refusal", content=[], usage=NS(input_tokens=1, output_tokens=1,
                                                              cache_read_input_tokens=0, cache_creation_input_tokens=0))
        t, _ = self._tester(resp)
        self.assertIsNone(t.decide(self._png(), "ctx")[0])


class TestIsolation(unittest.TestCase):
    """測試台只能操作自己建立的實例（名單＋AGT- 名稱都要符合）。全部用假資料，不會碰到真的模擬器。"""

    def setUp(self):
        from unittest import mock
        from ai_game_tester import mumu
        self.mumu = mumu
        insts = {"0": {"name": "Android Device", "adb_port": 16384, "is_android_started": True},
                 "1": {"name": "AGT-Fake", "adb_port": 16416, "is_android_started": True},   # 名稱像但不在名單
                 "2": {"name": "AGT-Test-1", "adb_port": 16448, "is_android_started": True},
                 "3": {"name": "Renamed", "adb_port": 16480, "is_android_started": True}}  # 在名單但被改名
        self.connected = []
        self.patches = [mock.patch.object(mumu, "instances", return_value=insts),
                        mock.patch.object(mumu, "_registered", return_value={"2": {"profile": "low"}, "3": {}}),
                        mock.patch.object(mumu, "available", return_value=True),
                        mock.patch.object(mumu, "connect", side_effect=lambda s: self.connected.append(s)),
                        mock.patch.object(mumu, "_run", side_effect=AssertionError("不該呼叫 MuMuManager"))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_only_own_listed(self):
        self.assertEqual(list(self.mumu.own_instances()), ["2"])
        self.assertEqual(self.mumu.running(), {"2": "127.0.0.1:16448"})
        self.assertEqual(self.connected, ["127.0.0.1:16448"])     # 不會 adb 連到別的實例

    def test_cannot_touch_others(self):
        for idx in ("0", "1", "3"):
            for fn, args in ((self.mumu.launch, ()), (self.mumu.shutdown, ()), (self.mumu.delete, ()),
                             (self.mumu.set_settings, ({"x": 1},)), (self.mumu.get_settings, ()),
                             (self.mumu.clone, ()), (self.mumu.app_launch, ("pkg",))):
                with self.assertRaises(PermissionError, msg=f"{fn.__name__}({idx})"):
                    fn(idx, *args)

    def test_profile_apply_refuses_others(self):
        with self.assertRaises(PermissionError):
            profiles.apply_hardware("0", profiles.PROFILES["low"], restart=False, log=lambda m: None)


class TestGamePresets(unittest.TestCase):
    def test_aov_defaults_applied(self):
        from ai_game_tester import games
        from ai_game_tester.runner import RunOptions, TestRun
        opts = RunOptions(disruptive=True)
        r = TestRun("9", "x", games.AOV, None, opts, Path(tempfile.mkdtemp()), log=lambda m: None)
        self.assertFalse(r.opts.disruptive)
        self.assertIn("訓練營", r.opts.focus)
        self.assertTrue(opts.disruptive)          # 共用的選項不被改動
        r2 = TestRun("9", "x", games.AOV, None, RunOptions(focus="只測商城"), Path(tempfile.mkdtemp()),
                     log=lambda m: None)
        self.assertEqual(r2.opts.focus, "只測商城")
        self.assertIn("aov", games.PRESETS)
