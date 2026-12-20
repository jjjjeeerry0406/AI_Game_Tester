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
    """策略 v3：敵人過河就守、集中一路整團推進、塔倒後打國王塔。"""

    def setUp(self):
        self.clk = Clock()
        self.s = Strategy(clock=self.clk)

    def step(self, f, dt=1.0):
        self.clk.t += dt
        return self.s.decide(f)

    def test_enemy_crossing_river_is_met_immediately(self):
        p = self.step(frame(elixir=5, hand=("mini_pekka", "giant", "arrows", "musketeer"), enemies=[(220, 1100)]))
        self.assertEqual(p.card, "mini_pekka")              # 1 隻：高傷近戰擋路
        self.assertGreater(p.y, 1100)                       # 放在敵人前方（往我方塔那一側）
        self.assertGreater(p.x, 220)                        # 往場中間拉

    def test_ranged_defender_stays_near_tower_not_bridge(self):
        p = self.step(frame(elixir=5, hand=("musketeer", "giant", "fireball", "archers"), enemies=[(860, 1050)]))
        self.assertIn(p.card, ("musketeer", "archers"))
        self.assertGreaterEqual(p.y, 1300)

    def test_swarm_gets_arrows(self):
        p = self.step(frame(elixir=5, enemies=[(220, 1200), (260, 1230), (200, 1260)]))
        self.assertEqual(p.card, "arrows")

    def test_reinforces_when_enemy_reaches_tower(self):
        self.assertEqual(self.step(frame(elixir=10, enemies=[(220, 1150)])).card, "knight")
        hand = ("mini_pekka", "giant", "arrows", "musketeer")
        self.assertIsNone(self.step(frame(elixir=10, hand=hand, enemies=[(220, 1200)]), dt=0.6))   # 冷卻中
        p = self.step(frame(elixir=10, hand=hand, enemies=[(220, 1350)]), dt=1.0)                    # 快到塔了：補輸出
        self.assertEqual(p.card, "musketeer")

    def test_spent_elixir_is_reserved_while_bar_lags(self):
        self.assertEqual(self.step(frame(elixir=7, enemies=[(220, 1150)])).card, "knight")
        # 聖水條還沒扣（仍顯示 7），但實際只剩 4：火槍手（4）可以，巨人（5）不行
        p = self.step(frame(elixir=7, hand=("archers", "giant", "arrows", "musketeer"), enemies=[(860, 1150)]), dt=0.6)
        self.assertIn(p.card, ("archers", "musketeer"))

    def test_waits_for_full_elixir_then_pushes_from_behind_king_tower(self):
        self.assertIsNone(self.step(frame(elixir=8)))
        g = self.step(frame(elixir=9.1))
        self.assertEqual(g.card, "giant")
        self.assertEqual(g.y, clash.OWN_BACK_Y)               # 國王塔後方，慢慢走
        self.assertNotEqual(g.x, 540)                          # 正後方被塔擋住
        p = self.step(frame(elixir=4.5, hand=("knight", None, "arrows", "musketeer")), dt=3.2)
        self.assertEqual(p.card, "musketeer")                  # 支援跟上
        self.assertIn("支援", p.why)

    def test_keeps_pushing_weakest_lane(self):
        f = frame(elixir=9.5); f.enemy_hp = {"left": 1.0, "right": 0.6}
        self.assertEqual(self.step(f).x, clash.KING_BACK_X["right"])
        self.s.supports.clear()
        f2 = frame(elixir=9.5); f2.enemy_hp = {"left": 1.0, "right": 0.6}
        self.assertEqual(self.step(f2, dt=10).x, clash.KING_BACK_X["right"])   # 不換路

    def test_arrows_hit_swarm_before_it_crosses(self):
        p = self.step(frame(elixir=5, enemies=[(220, 900), (250, 930), (200, 950)]))   # 還在河對岸
        self.assertEqual(p.card, "arrows")

    def test_lone_big_enemy_waits_for_mini_pekka(self):
        f = Frame(in_battle=True, elixir=3.5, hand=[("knight", True), ("mini_pekka", False), ("arrows", True), ("giant", False)],
                  enemies=[(220, 1100)])
        self.assertIsNone(self.step(f))                        # 不先丟騎士，等迷你皮卡
        f.elixir = 4.2
        self.assertEqual(self.step(f).card, "mini_pekka")

    def test_units_are_spread_out(self):
        self.s.placed.append((self.clk.t, 280, 1300))
        x, y = self.s._spread(280, 1300, self.clk.t + 1)
        self.assertGreaterEqual(abs(x - 280), clash.SPREAD_MIN)

    def test_fireball_hits_tower_and_nearby_units(self):
        tx, ty = clash.ENEMY_TOWER["left"]
        x, y, hit = self.s.fireball_target("left", [(tx + 120, ty + 140), (tx + 150, ty + 110), (900, 1500)])
        self.assertEqual(hit, 2)
        self.assertLessEqual(np.hypot(x - tx, y - ty), clash.FIREBALL_R)   # 塔仍在範圍內
        self.assertGreater(x, tx)                                          # 往敵人那邊偏

    def test_pocket_play_after_tower_falls(self):
        hand = ("knight", "mini_pekka", "arrows", "fireball")
        f = frame(elixir=3, hand=hand); f.enemy_hp = {"left": 0.2, "right": 1.0}
        self.step(f)
        for _ in range(4):                                   # 血條消失 2.5 秒以上＝塔倒了
            f = frame(elixir=3, hand=hand); f.enemy_hp = {"left": None, "right": 1.0}
            self.step(f)
        self.assertIn("left", self.s.enemy_down)
        f = frame(elixir=7, hand=hand); f.enemy_hp = {"left": None, "right": 1.0}
        p = self.step(f)
        self.assertIn("國王塔", p.why)
        self.assertLess(p.y, clash.RIVER_Y)                  # 放進對方半場

    def test_counter_push_after_defence(self):
        d = self.step(frame(elixir=9, enemies=[(860, 1150)]))
        self.assertEqual(d.card, "knight")
        p = self.step(frame(elixir=5.5), dt=3.0)
        self.assertEqual(p.card, "giant")
        self.assertEqual(p.x, clash.LANES["right"])
        self.assertIn("反攻", p.why)

    def test_double_elixir_pushes_earlier(self):
        self.step(frame(elixir=0, hand=(None,) * 4))
        self.clk.t += 125
        self.assertEqual(self.step(frame(elixir=7.1)).card, "giant")

    def test_drop_points_stay_inside_arena(self):
        p = self.step(frame(elixir=9, enemies=[(220, 1640)]))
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


class TestCardTemplates(unittest.TestCase):
    """範本一律 RGB：舊的 BGR 檔（沒有 _rgb 標記）要自動反轉，否則紅橘色牌和藍色牌會互認。"""

    def test_legacy_bgr_file_is_flipped_and_new_file_kept(self):
        import tempfile
        from pathlib import Path
        d = Path(tempfile.mkdtemp())
        rgb = np.zeros((48, 48, 3), np.float32); rgb[..., 0] = 220; rgb[..., 1] = 120   # 橘色（火球）
        np.savez(d / "old.npz", fireball=rgb[..., ::-1])                                # 舊檔：BGR、沒標記
        self.assertTrue((clash.load_card_templates(d / "old.npz")["fireball"] == rgb).all())
        clash.save_card_templates(d / "new.npz", {"fireball": rgb})
        t = clash.load_card_templates(d / "new.npz")
        self.assertEqual(list(t), ["fireball"])
        self.assertTrue((t["fireball"] == rgb).all())
        self.assertEqual(clash.load_card_templates(d / "missing.npz"), {})

    def test_orange_card_not_matched_to_blue_template(self):
        orange = np.zeros((48, 48, 3), np.float32); orange[..., 0] = 230; orange[..., 1] = 120; orange[..., 2] = 30
        blue = orange[..., ::-1].copy()
        orange += np.random.default_rng(0).normal(0, 20, orange.shape)                 # 讓 std 夠大（不是空格）
        v = Vision({"fireball": orange.clip(0, 255), "minions": blue})
        img = np.zeros((2400, 1080, 3), np.uint8)
        y0, y1, hw = clash.CARD_BOX
        import cv2
        x = clash.SLOTS[0]
        img[y0:y1, x - hw:x + hw] = cv2.resize(orange.clip(0, 255).astype(np.uint8), (2 * hw, y1 - y0))
        self.assertEqual(v.card(img, x)[0], "fireball")


if __name__ == "__main__":
    unittest.main()
