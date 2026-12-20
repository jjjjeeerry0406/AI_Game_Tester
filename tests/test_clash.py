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

    def warm(self):
        """跳過開場觀察期（前 15 秒不推）。"""
        self.step(frame(elixir=0, hand=(None,) * 4))
        self.clk.t += 20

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

    def test_no_push_during_opening(self):
        p = self.step(frame(elixir=9.9, hand=("giant", "knight", "arrows", "musketeer")))
        self.assertNotEqual(getattr(p, "card", None), "giant")       # 聖水滿頂多後方循環一張便宜的

    def test_waits_for_full_elixir_then_pushes_from_behind_king_tower(self):
        self.warm()
        self.assertIsNone(self.step(frame(elixir=9.1)))
        g = self.step(frame(elixir=9.9))
        self.assertEqual(g.card, "giant")
        self.assertEqual(g.y, clash.OWN_BACK_Y)               # 國王塔後方，慢慢走
        self.assertNotEqual(g.x, 540)                          # 正後方被塔擋住
        p = self.step(frame(elixir=4.5, hand=("knight", None, "arrows", "musketeer")), dt=3.2)
        self.assertEqual(p.card, "musketeer")                  # 支援跟上
        self.assertIn("支援", p.why)

    def test_support_waits_for_elixir_instead_of_being_dropped(self):
        self.warm()
        self.assertEqual(self.step(frame(elixir=9.9)).card, "giant")
        hand = ("knight", None, "arrows", "musketeer")
        self.assertIsNone(self.step(frame(elixir=2.0, hand=hand), dt=3.2))     # 聖水不夠，先等
        p = self.step(frame(elixir=4.2, hand=hand), dt=3.0)                    # 6 秒後才夠：還是要支援
        self.assertEqual(p.card, "musketeer")
        self.assertIn("支援", p.why)

    def test_lone_enemy_deep_in_our_side_is_not_left_waiting(self):
        f = Frame(in_battle=True, elixir=3.5, hand=[("knight", True), ("mini_pekka", False), ("arrows", True), ("giant", False)],
                  enemies=[(220, 1200)])
        self.assertEqual(self.step(f).card, "knight")          # 已經走深了：先擋，不等迷你皮卡

    def test_keeps_pushing_weakest_lane(self):
        self.warm()
        f = frame(elixir=9.9); f.enemy_hp = {"left": 1.0, "right": 0.6}
        self.assertEqual(self.step(f).x, clash.KING_BACK_X["right"])
        self.s.supports.clear()
        f2 = frame(elixir=9.9); f2.enemy_hp = {"left": 1.0, "right": 0.6}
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
        self.assertIsNone(self.step(frame(elixir=5.5), dt=2.0))     # 放了巨人就沒錢防守：等
        p = self.step(frame(elixir=6.1), dt=1.0)
        self.assertEqual(p.card, "giant")
        self.assertEqual(p.x, clash.LANES["right"])
        self.assertIn("反攻", p.why)

    # --- 聖水規劃
    def test_defence_stops_when_wave_budget_is_spent(self):
        hand = ("musketeer", "archers", "knight", "giant")
        foes = [(120, 1150), (200, 1100), (280, 1150), (330, 1100), (360, 1160)]   # 5 隻 ≈ 5 聖水
        self.assertEqual(self.step(frame(elixir=10, hand=hand, enemies=foes)).card, "musketeer")
        self.assertIsNotNone(self.step(frame(elixir=10, hand=hand, enemies=foes), dt=1.0))          # 第二張補輸出
        self.assertIsNone(self.step(frame(elixir=10, hand=hand, enemies=foes), dt=1.0))   # 已花 8 ≥ 5+1：留錢反攻
        deep = [(x, y + 250) for x, y in foes]                                          # 快打到塔：不管預算
        self.assertIsNotNone(self.step(frame(elixir=10, hand=hand, enemies=deep), dt=1.0))

    def test_fireball_keeps_defence_reserve(self):
        f = frame(elixir=6.5, hand=("fireball", "knight", "arrows", "musketeer"),
                  enemies=[(260, 640), (300, 600)])                                     # 塔邊 2 隻
        self.assertIsNone(self.step(f))                                                 # 丟了只剩 2.5 < 3
        f.elixir = 7.2
        self.assertEqual(self.step(f).card, "fireball")

    def test_push_keeps_elixir_for_support(self):
        self.warm()
        self.assertEqual(self.step(frame(elixir=9.9, hand=("giant", "fireball", "knight", "musketeer"))).card, "giant")
        f = frame(elixir=9.6, hand=("knight", "fireball", "arrows", "musketeer"))
        p = self.step(f, dt=1.0)
        self.assertNotEqual(getattr(p, "card", None), "fireball")                       # 支援的錢不拿去丟火球

    # --- 法術預判與空招
    def test_arrows_lead_moving_swarm(self):
        grp = [(220, 900), (250, 930), (200, 950)]
        self.step(frame(elixir=2, enemies=grp), dt=0.5)
        moved = [(x, y + 50) for x, y in grp]                       # 0.5 秒往下走 50 px ＝ 100 px/s
        p = self.step(frame(elixir=5, enemies=moved), dt=0.5)
        self.assertEqual(p.card, "arrows")
        self.assertGreater(p.y, np.mean([y for _, y in moved]) + 40)   # 落點在敵人前方

    def test_missed_spell_is_detected_and_lead_is_increased(self):
        grp = [(220, 900), (250, 930), (200, 950)]
        self.step(frame(elixir=2, enemies=grp), dt=0.5)
        moved = [(x, y + 50) for x, y in grp]
        p = self.step(frame(elixir=5, enemies=moved), dt=0.5)
        before = self.s.tuning["arrows"]["lead_adj"]
        far = [(x, p.y + 400) for x, _ in grp]                       # 落地時敵人已經跑過落點
        self.step(frame(elixir=2, enemies=far), dt=1.5)
        self.assertTrue(self.s.spell_log and self.s.spell_log[-1]["miss"])
        self.assertGreater(self.s.tuning["arrows"]["lead_adj"], before)
        self.assertTrue(any("空招" in n for n in self.s.notes))

    def test_spell_on_vanished_target_raises_threshold(self):
        p = self.step(frame(elixir=5, enemies=[(220, 900), (250, 930), (200, 950)]))
        self.assertEqual(p.card, "arrows")
        self.step(frame(elixir=2, enemies=[]), dt=1.5)
        self.assertTrue(self.s.spell_log[-1]["miss"])
        self.assertEqual(self.s.tuning["arrows"]["min_group"], 4)
        self.s.reset()
        self.assertEqual(self.s.tuning["arrows"]["min_group"], 4)    # 下一場沿用

    def test_second_support_keeps_defence_reserve(self):
        self.warm()
        self.assertEqual(self.step(frame(elixir=9.9)).card, "giant")
        hand = ("knight", None, "minions", "musketeer")
        self.assertEqual(self.step(frame(elixir=4.5, hand=hand), dt=3.2).card, "musketeer")   # 第一張一定跟
        self.assertIsNone(self.step(frame(elixir=4.0, hand=("knight", None, "minions", None)), dt=5.5))   # 出了只剩 1：不跟

    def test_spell_target_killed_before_impact_is_a_hit(self):
        grp = [(220, 1100), (250, 1130), (200, 1150)]
        p = self.step(frame(elixir=5, enemies=grp))
        self.assertEqual(p.card, "arrows")
        impact = self.s.spell_checks[0]["impact"]
        self.clk.t = impact - 0.3
        self.s.decide(frame(elixir=2, enemies=grp))               # 落地前還看得到
        self.clk.t = impact + 0.2
        self.s.decide(frame(elixir=2, enemies=[]))                # 落地後被打死、標記消失
        self.assertFalse(self.s.spell_log[-1]["miss"])

    def test_finishes_low_tower_with_fireball(self):
        f = frame(elixir=4.2, hand=("fireball", "knight", "arrows", "musketeer"), enemies=[(220, 1150)])
        f.enemy_hp = {"left": 1.0, "right": 0.07}
        p = self.step(f)
        self.assertEqual(p.card, "fireball")                        # 補刀優先，就算有敵人、預算不夠
        self.assertEqual((p.x, p.y), clash.ENEMY_TOWER["right"])
        s2 = Strategy(clock=self.clk)
        f2 = frame(elixir=4.2, hand=("fireball", "knight", "arrows", "musketeer"), enemies=[(220, 1400)])
        f2.enemy_hp = {"left": 1.0, "right": 0.07}
        self.assertEqual(s2.decide(f2).card, "knight")              # 敵人快打到我方塔：先防守

    def test_no_counter_push_when_big_wave_is_about_to_cross(self):
        self.assertEqual(self.step(frame(elixir=9, enemies=[(860, 1150)])).card, "knight")
        wave = [(820, 800), (860, 780), (900, 820)]                 # 對方半場、快過河
        p = self.step(frame(elixir=8, hand=("giant", "knight", "fireball", "musketeer"), enemies=wave), dt=2.0)
        self.assertNotEqual(getattr(p, "card", None), "giant")

    def test_hit_spell_is_not_a_miss(self):
        grp = [(220, 1100), (250, 1130), (200, 1150)]
        self.step(frame(elixir=5, enemies=grp))
        self.step(frame(elixir=2, enemies=grp), dt=1.5)
        self.assertFalse(self.s.spell_log[-1]["miss"])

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
