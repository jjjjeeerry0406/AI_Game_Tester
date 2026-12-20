"""皇室戰爭自動駕駛：策略、結算辨識、UI 防呆。全部用合成畫面，不含遊戲美術。"""
import unittest

import numpy as np

from ai_game_tester.autoplay import clash
from ai_game_tester.autoplay.clash import Frame, Strategy, Vision, ClashRunner


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def frame(elixir=10.0, hand=("knight", "giant", "arrows", "musketeer"), enemies=()):
    return Frame(in_battle=True, elixir=elixir, hand=[(h, True) for h in hand], enemies=list(enemies))


class TestStrategy(unittest.TestCase):
    def setUp(self):
        self.clk = Clock()
        self.s = Strategy(clock=self.clk)

    def step(self, f, dt=1.0):
        self.clk.t += dt
        return self.s.decide(f)

    def test_lone_enemy_far_from_tower_is_left_to_tower(self):
        self.assertIsNone(self.step(frame(elixir=5, enemies=[(220, 1150)])))

    def test_enemy_near_tower_gets_cheapest_defender(self):
        p = self.step(frame(elixir=5, enemies=[(220, 1400)]))
        self.assertEqual(p.card, "knight")
        self.assertGreater(p.y, 1400)          # 放在敵人和塔之間
        self.assertLess(abs(p.x - 220), 5)

    def test_swarm_gets_arrows(self):
        p = self.step(frame(elixir=5, enemies=[(220, 1200), (260, 1230), (200, 1260)]))
        self.assertEqual(p.card, "arrows")

    def test_defence_cooldown_per_lane(self):
        self.assertEqual(self.step(frame(elixir=10, enemies=[(220, 1400)])).card, "knight")
        p = self.step(frame(elixir=10, hand=("mini_pekka", "giant", "arrows", "musketeer"), enemies=[(220, 1420)]), dt=1.0)
        self.assertIsNone(p)                   # 同一路 2 秒內不再派
        p = self.step(frame(elixir=10, hand=("mini_pekka", "giant", "arrows", "musketeer"), enemies=[(220, 1420)]), dt=1.5)
        self.assertEqual(p.card, "mini_pekka")

    def test_waits_for_elixir_before_pushing(self):
        self.assertIsNone(self.step(frame(elixir=7)))
        p = self.step(frame(elixir=8.2))
        self.assertEqual(p.card, "giant")
        self.assertEqual(p.y, clash.BRIDGE_Y)

    def test_support_follows_giant_in_same_lane(self):
        g = self.step(frame(elixir=9))
        p = self.step(frame(elixir=5, hand=("knight", None, "arrows", "musketeer")), dt=3.0)
        self.assertEqual(p.card, "musketeer")
        self.assertEqual(p.x, g.x)

    def test_counter_push_after_defence(self):
        d = self.step(frame(elixir=9, enemies=[(860, 1400)]))
        self.assertEqual(d.card, "knight")
        p = self.step(frame(elixir=6.5), dt=3.0)          # 威脅解除、聖水 6.5（平常要 8 才推）
        self.assertEqual(p.card, "giant")
        self.assertEqual(p.x, clash.LANES["right"])
        self.assertIn("反攻", p.why)

    def test_double_elixir_pushes_earlier(self):
        self.step(frame(elixir=0, hand=(None,) * 4))     # 開局
        self.clk.t += 125
        self.assertEqual(self.step(frame(elixir=6.1)).card, "giant")

    def test_drop_points_stay_inside_arena(self):
        p = self.step(frame(elixir=9, enemies=[(220, 1640)]))          # 敵人已貼到塔下
        self.assertLessEqual(p.y, clash.FIELD_BOTTOM_Y)
        s2 = Strategy(clock=self.clk)
        p = s2.decide(frame(elixir=10, hand=("knight", "archers", "minions", "mini_pekka")))
        self.assertIn("循環", p.why)
        self.assertLessEqual(p.y, clash.FIELD_BOTTOM_Y)

    def test_never_plays_unaffordable(self):
        self.assertIsNone(self.step(frame(elixir=2.5, enemies=[(220, 1500)])))


def result_screen(ours: int, theirs: int, h=2400, w=1080):
    img = np.full((h, w, 3), 60, np.uint8)
    img[720:860, 160:920] = (200, 40, 50)       # 對方紅橫幅
    img[1280:1420, 100:980] = (40, 90, 220)     # 我方藍橫幅
    gold = (240, 190, 40)
    for i, x0 in enumerate((170, 400, 670)):
        if i < theirs:
            img[580:680, x0 + 40:x0 + 200] = gold
        if i < ours:
            img[1110:1250, x0 + 40:x0 + 200] = gold
    return img


class TestResult(unittest.TestCase):
    def test_scores(self):
        self.assertEqual(Vision.result(result_screen(3, 0)), "win 3:0")
        self.assertEqual(Vision.result(result_screen(0, 1)), "lose 0:1")
        self.assertEqual(Vision.result(result_screen(2, 1)), "win 2:1")
        self.assertEqual(Vision.result(result_screen(1, 1)), "draw 1:1")

    def test_scaled_screen(self):
        import cv2
        img = cv2.resize(result_screen(1, 0), (540, 1200))
        self.assertEqual(Vision.result(img), "win 1:0")

    def test_not_a_result_screen(self):
        self.assertIsNone(Vision.result(np.full((2400, 1080, 3), 60, np.uint8)))


class FakeTouch:
    def __init__(self):
        self.taps = []

    def tap(self, x, y):
        self.taps.append((x, y))


class TestUiGuard(unittest.TestCase):
    def test_refuses_to_tap_when_screen_does_not_match(self):
        lobby = np.full((2400, 1080, 3), 30, np.uint8)
        t = FakeTouch()
        r = ClashRunner(lambda: lobby, t, log=lambda m: None, templates_dir="does-not-exist", sleep=lambda s: None)
        r.ui = {k: np.full((32, 32, 3), 250, np.float32) for k in ("menu_button", "training_camp", "confirm_training")}
        self.assertFalse(r.start_training())
        self.assertEqual(t.taps, [])           # 畫面不對：一下都不點

    def test_taps_only_known_steps(self):
        img = np.full((2400, 1080, 3), 120, np.uint8)
        t = FakeTouch()
        r = ClashRunner(lambda: img, t, log=lambda m: None, templates_dir="does-not-exist", sleep=lambda s: None)
        r.ui = {k: np.full((32, 32, 3), 120, np.float32) for k in ("menu_button", "training_camp", "confirm_training")}
        self.assertTrue(r.start_training())
        self.assertEqual(t.taps, [clash.UI_STEPS[k][0] for k in ("menu_button", "training_camp", "confirm_training")])


if __name__ == "__main__":
    unittest.main()
