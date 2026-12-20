"""自動駕駛（autoplay）與錄影的單元測試：用合成畫面、假觸控、假時鐘，不需要模擬器。"""
from __future__ import annotations

import json
import math
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

from ai_game_tester.autoplay import vision
from ai_game_tester.autoplay.layout import AOV
from ai_game_tester.autoplay.pilot import Pilot

W, H = AOV.base
BG = (120, 120, 120)


class Frame:
    """在基準解析度 2400x1080 上畫測試用的畫面。"""

    def __init__(self):
        self.img = np.full((H, W, 3), BG, np.uint8)

    def bar(self, x, y, w, color, h=8):
        """有黑色外框的血條（左端 x、上緣 y）。"""
        self.img[y - 3:y + h + 3, x - 3:x + w + 3] = (10, 10, 10)
        self.img[y:y + h, x:x + w] = color
        return self

    def own(self, hp=1.0):
        """自己的血條：綠色、每 40 像素有 4 像素的間隔。"""
        x0, w = AOV.own_bar_left, round(AOV.own_bar_full * hp)
        self.img[408:425, x0 - 3:x0 + AOV.own_bar_full + 3] = (10, 10, 10)
        for x in range(x0, x0 + w):
            if (x - x0) % 40 < 36:
                self.img[411:422, x] = (60, 220, 60)
        return self

    def minimap(self, pos=None, towers=True):
        x1, y1, x2, y2 = AOV.minimap
        self.img[y1:y2, x1:x2] = (50, 55, 60)
        if towers:
            self.img[20:40, 400:420] = (230, 40, 40)      # 敵方塔圖示
            self.img[300:320, 150:170] = (40, 160, 230)   # 我方塔圖示
        if pos is not None:
            cx, cy = x1 + pos[0] * (x2 - x1), y1 + pos[1] * (y2 - y1)
            yy, xx = np.ogrid[:H, :W]
            dist = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
            self.img[(dist > 14) & (dist < 19)] = (60, 230, 60)
        return self

    def triangle(self):
        for i in range(45):
            half = i * 25 // 45
            self.img[310 + i, 1200 - half:1200 + half + 1] = (250, 75, 55)
        return self

    def block(self, x, y, size=60):
        self.img[y:y + size, x:x + size] = (230, 30, 30)
        return self

    def dim(self, pt, k=40):
        x, y = pt
        self.img[y - k:y + k, x - k:x + k] //= 3
        return self

    def plus(self, pt):
        x, y = pt
        self.img[y - 12:y + 12, x - 12:x + 12] = (232, 212, 168)
        return self


def in_match(pos=(0.5, 0.93), hp=1.0):
    return Frame().minimap(pos).own(hp)


class TestVision(unittest.TestCase):
    def test_own_hp_with_segment_gaps(self):
        self.assertAlmostEqual(vision.own_hp(Frame().own(1.0).img, AOV), 1.0, delta=0.03)
        self.assertAlmostEqual(vision.own_hp(Frame().own(0.5).img, AOV), 0.5, delta=0.05)
        self.assertIsNone(vision.own_hp(Frame().img, AOV))

    def test_bars_need_thin_shape_and_dark_frame(self):
        f = Frame().bar(600, 500, 180, (230, 30, 30)).bar(900, 700, 60, (230, 30, 30))
        f.block(300, 600)                                         # 厚的紅色方塊：物件，不是血條
        f.img[800:806, 400:500] = (230, 30, 30)                   # 沒有黑框的紅線：場景
        bars = vision.find_bars(f.img, AOV, "red")
        self.assertEqual(sorted((b.x, b.hero) for b in bars), [(689, True), (929, False)])

    def test_bars_in_hud_ignored(self):
        f = Frame().bar(1500, 20, 200, (230, 30, 30))            # 上方的目標資訊列
        self.assertEqual(vision.find_bars(f.img, AOV, "red"), [])

    def test_ally_bars_exclude_own_bar(self):
        f = Frame().own(1.0).bar(700, 500, 70, (60, 220, 60)).bar(800, 300, 180, (40, 130, 235))
        xs = sorted(b.x for b in vision.find_bars(f.img, AOV, "ally"))
        self.assertEqual(xs, [734, 889])

    def test_thick_hero_bar_counted_once(self):
        f = Frame().bar(600, 500, 180, (230, 30, 30), h=14)
        self.assertEqual(len(vision.find_bars(f.img, AOV, "red")), 1)

    def test_tower_warning(self):
        self.assertTrue(vision.tower_warning(Frame().triangle().img, AOV))
        f = Frame()
        f.img[330:338, 1140:1260] = (250, 60, 50)               # 橫的紅條（敵方血條）不是警告
        self.assertFalse(vision.tower_warning(f.img, AOV))

    def test_minimap_pos_and_hud(self):
        for pos in ((0.5, 0.5), (0.93, 0.92), (0.02, 0.98)):
            got = vision.minimap_pos(Frame().minimap(pos).img, AOV)
            self.assertIsNotNone(got)
            self.assertLess(math.dist(got, pos), 0.04, (pos, got))
        self.assertIsNone(vision.minimap_pos(Frame().minimap(None).img, AOV))
        self.assertTrue(vision.hud_present(Frame().minimap(None).img, AOV))     # 陣亡：沒綠圈但有小地圖
        self.assertFalse(vision.hud_present(Frame().img, AOV))

    def test_plus_and_brightness(self):
        pt = AOV.level_up["ult"]
        self.assertTrue(vision.plus_visible(Frame().plus(pt).img, AOV, pt))
        self.assertFalse(vision.plus_visible(Frame().img, AOV, pt))
        s = AOV.skills["s1"]
        self.assertLess(vision.brightness(Frame().dim(s).img, AOV, s), vision.brightness(Frame().img, AOV, s))

    def test_works_at_other_resolution(self):
        from PIL import Image
        f = Frame().minimap((0.7, 0.3)).own(0.6).bar(600, 500, 180, (230, 30, 30))
        small = np.asarray(Image.fromarray(f.img).resize((1280, 576), Image.NEAREST))
        self.assertAlmostEqual(vision.own_hp(small, AOV), 0.6, delta=0.06)
        self.assertLess(math.dist(vision.minimap_pos(small, AOV), (0.7, 0.3)), 0.05)
        self.assertEqual(len(vision.find_bars(small, AOV, "red")), 1)


class FakeTouch:
    def __init__(self):
        self.ops: list[tuple] = []

    def tap(self, x, y, ms=40):
        self.ops.append(("tap", round(x), round(y)))

    def swipe(self, x1, y1, x2, y2, ms=300):
        self.ops.append(("swipe", round(x1), round(y1), round(x2), round(y2)))

    def swipe_async(self, x1, y1, x2, y2, ms=300):
        self.ops.append(("move", round(x2 - x1), round(y2 - y1)))

    def moves(self):
        return [o[1:] for o in self.ops if o[0] == "move"]

    def taps_at(self, pt):
        return sum(1 for o in self.ops if o[0] == "tap" and (o[1], o[2]) == pt)


class PilotHarness:
    def __init__(self, ctl=None, lane="bottom"):
        self.t = 1000.0
        self.frame = Frame().img
        self.touch = FakeTouch()
        self.dir = Path(tempfile.mkdtemp())
        self.ctl = self.dir / "ctl.json"
        if ctl:
            self.ctl.write_text(json.dumps(ctl), encoding="utf-8")
        self.events: list[str] = []
        self.p = Pilot(AOV, lambda: self.frame, self.touch, lane=lane, ctl_path=self.ctl,
                       state_path=self.dir / "state.json", log=self.events.append,
                       clock=lambda: self.t, sleep=lambda s: None)

    def step(self, frame=None, dt=0.5):
        if frame is not None:
            self.frame = frame.img if isinstance(frame, Frame) else frame
        self.t += dt
        return self.p.step()


class TestPilot(unittest.TestCase):
    def test_waits_until_match_then_ends(self):
        h = PilotHarness()
        for _ in range(30):
            self.assertEqual(h.step(Frame())["phase"], "waiting")      # 選英雄／載入：不會判定結束
        self.assertEqual(h.step(in_match())["phase"], "alive")
        self.assertIn("對戰開始", h.events)
        for _ in range(22):
            st = h.step(Frame())
        self.assertEqual(st["phase"], "ended")
        self.assertTrue(h.p.ended)

    def test_death_is_debounced(self):
        h = PilotHarness()
        h.step(in_match())
        no_bar = Frame().minimap(None)
        for _ in range(4):                                              # 2 秒：特效擋住血條
            self.assertEqual(h.step(no_bar)["action"], "hp_hidden")
        self.assertEqual(h.p.stats["deaths"], 0)
        for _ in range(6):
            st = h.step(no_bar)
        self.assertEqual(st["phase"], "dead")
        self.assertEqual(h.p.stats["deaths"], 1)
        h.step(in_match((0.03, 0.97)))
        self.assertIn("復活", h.events)

    def test_advances_along_lane(self):
        h = PilotHarness()
        st = h.step(in_match((0.5, 0.93)))
        self.assertEqual(st["action"], "advance")
        dx, dy = h.touch.moves()[-1]
        self.assertGreater(dx, 0)
        self.assertLess(abs(dy), abs(dx) * 0.3)                         # 下路：往右
        h2 = PilotHarness()
        h2.step(in_match((0.93, 0.6)))
        dx, dy = h2.touch.moves()[-1]
        self.assertLess(dy, 0)                                          # 轉角之後：往上
        self.assertLess(abs(dx), abs(dy) * 0.3)

    def test_tower_warning_retreats_and_waits_for_minions(self):
        h = PilotHarness()
        st = h.step(in_match((0.93, 0.5)).triangle())
        self.assertEqual(st["action"], "tower_retreat")
        dx, dy = h.touch.moves()[-1]
        self.assertGreater(dy, 0)                                       # 往回（下）走
        h.t += 2
        self.assertEqual(h.step(in_match((0.93, 0.52)))["action"], "wait_for_minions")
        with_minions = in_match((0.93, 0.52)).bar(1000, 500, 70, (60, 220, 60)).bar(1300, 520, 70, (60, 220, 60))
        h.t += 2
        self.assertEqual(h.step(with_minions)["action"], "advance")    # 有兵線掩護才前進

    def test_fight_casts_skills_toward_enemy_hero(self):
        h = PilotHarness()
        f = in_match().bar(1500, 450, 180, (230, 30, 30))              # 右上方的敵方英雄
        st = h.step(f)
        self.assertEqual((st["action"], st["target"]), ("fight", "hero"))
        ux, uy = AOV.skills["ult"]
        ult = [o for o in h.touch.ops if o[0] == "swipe" and (o[1], o[2]) == (ux, uy)]
        self.assertEqual(len(ult), 1)
        self.assertGreater(ult[0][3] - ux, 0)                           # 往右瞄準
        self.assertEqual(h.touch.taps_at(AOV.attack), 3)
        self.assertEqual(h.p.stats["ults"], 1)
        n = len(h.touch.ops)
        h.step(in_match().bar(1500, 450, 180, (230, 30, 30)).dim(AOV.skills["ult"]))
        self.assertFalse(any(o[0] == "swipe" and (o[1], o[2]) == (ux, uy) for o in h.touch.ops[n:]))  # 冷卻中不放

    def test_kites_when_enemy_hero_too_close(self):
        h = PilotHarness()
        h.step(in_match().bar(1310, 460, 180, (230, 30, 30)))         # 就在右邊
        dx, dy = h.touch.moves()[-1]
        self.assertLess(dx, 0)                                          # 往左退

    def test_low_hp_retreats_when_enemies_near(self):
        h = PilotHarness()
        for _ in range(3):
            st = h.step(in_match(hp=0.3).bar(1500, 450, 70, (230, 30, 30)))
        self.assertEqual(st["action"], "retreat")
        dx, dy = h.touch.moves()[-1]
        self.assertLess(dx, 0)                                          # 下路往回＝往左

    def test_single_hp_misread_does_not_retreat(self):
        h = PilotHarness()
        enemy = (1500, 450, 70, (230, 30, 30))
        h.step(in_match(hp=0.9).bar(*enemy))
        h.step(in_match(hp=0.9).bar(*enemy))
        st = h.step(in_match(hp=0.05).bar(*enemy))                      # 讀錯一次（被特效擋住）
        self.assertEqual(st["action"], "fight")

    def test_recall_when_low_and_alone_then_interrupted(self):
        h = PilotHarness()
        for _ in range(3):
            st = h.step(in_match(hp=0.3))
        self.assertEqual(h.touch.taps_at(AOV.recall), 1)
        self.assertEqual(h.p.stats["recalls"], 1)
        self.assertEqual(h.step(in_match(hp=0.3))["action"], "recalling")
        h.step(in_match(hp=0.3).bar(1500, 450, 70, (230, 30, 30)))
        self.assertIn("回城被打斷：附近出現敵人", h.events)

    def test_level_up_only_when_plus_visible(self):
        h = PilotHarness()
        h.step(in_match())
        self.assertEqual(h.touch.taps_at(AOV.level_up["ult"]), 0)
        h.t += 1
        h.step(in_match().plus(AOV.level_up["ult"]))
        self.assertEqual(h.touch.taps_at(AOV.level_up["ult"]), 1)

    def test_commands(self):
        h = PilotHarness(ctl={"mode": "push", "dir": [0, -1]})
        self.assertEqual(h.step(in_match())["action"], "push")
        dx, dy = h.touch.moves()[-1]
        self.assertEqual(dx, 0)
        self.assertLess(dy, 0)
        h.ctl.write_text(json.dumps({"mode": "hold"}), encoding="utf-8")
        self.assertEqual(h.step(in_match())["action"], "hold")
        h.ctl.write_text(json.dumps({"mode": "stop"}), encoding="utf-8")
        self.assertEqual(h.step(in_match())["phase"], "stopped")
        self.assertTrue(h.p.ended)

    def test_state_file_for_commander(self):
        h = PilotHarness()
        h.step(in_match(hp=0.8))
        st = json.loads((h.dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(st["phase"], "alive")
        self.assertAlmostEqual(st["hp"], 0.8, delta=0.05)
        self.assertIn("stats", st)

    def test_joystick_not_spammed(self):
        h = PilotHarness()
        h.step(in_match(), dt=0.1)
        h.step(in_match(), dt=0.1)                                       # 上一次移動還沒結束
        self.assertEqual(len(h.touch.moves()), 1)


class TestRecorder(unittest.TestCase):
    def test_records_real_time_length_and_rotation(self):
        import cv2
        from ai_game_tester.recorder import Recorder
        state = {"n": 0}

        def cap():
            state["n"] += 1
            if state["n"] > 8:
                return np.full((400, 200, 3), 200, np.uint8)            # 轉成直向
            return np.full((200, 400, 3), state["n"] * 20, np.uint8)

        out = Path(tempfile.mkdtemp()) / "m.mp4"
        rec = Recorder(cap, out, fps=20, long_side=320).start()
        time.sleep(0.8)
        files = rec.stop()
        self.assertIsNone(rec.error)
        self.assertEqual(len(files), 2)
        total = sum(int(cv2.VideoCapture(str(f)).get(cv2.CAP_PROP_FRAME_COUNT)) for f in files)
        self.assertGreaterEqual(total, 12)                               # 約 0.8 秒 × 20 fps
        self.assertLessEqual(total, 22)


if __name__ == "__main__":
    unittest.main()
