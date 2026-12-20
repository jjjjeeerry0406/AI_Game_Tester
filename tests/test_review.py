import unittest

from ai_game_tester.autoplay import review as R


def samples():
    out = []
    for i in range(40):                       # 20 秒、每 0.5 秒一筆
        t = i * 0.5
        own_left = 1.0 if t < 8 else max(0.7, 1.0 - (t - 8) * 0.05)   # 8 秒起左塔被打
        foes = [(220, 1100), (240, 1150), (200, 1180)] if 6 <= t <= 12 else []
        out.append(dict(t=t, own={"left": own_left, "right": 1.0}, enemy={"left": 1.0, "right": None}, foes=foes))
    return out


class ReviewTest(unittest.TestCase):
    def test_damage_wave_latency_and_lessons(self):
        plays = [dict(t=9.5, card="knight", x=260, y=1300, why="防守 left（敵 3）", ok=True),
                 dict(t=2.0, card="giant", x=860, y=1380, why="巨人推進 right", ok=True)]
        rv = R.analyze(None, plays, samples=samples())
        self.assertAlmostEqual(rv["own_tower_hp"]["left"], 0.7, places=2)
        self.assertEqual(rv["own_tower_hp"]["right"], 1.0)
        self.assertEqual(len(rv["waves"]), 1)
        w = rv["waves"][0]
        self.assertEqual(w["lane"], "left")
        self.assertEqual(w["first_defense_s"], 3.5)
        self.assertGreater(w["tower_damage"], 0.25)
        self.assertEqual(rv["pushes_no_damage"], 1)
        ls = R.lessons(rv)
        self.assertTrue(any("2.5 秒" in x for x in ls))
        self.assertTrue(any("沒有任何支援" in x for x in ls))

    def test_occlusion_spike_does_not_count_as_damage(self):
        s = samples()
        for x in s:
            x["own"]["left"] = 1.0
        s[10]["own"]["left"] = 0.2            # 單一畫格被部隊擋住
        rv = R.analyze(None, [], samples=s)
        self.assertEqual(rv["own_tower_hp"]["left"], 1.0)

    def test_spell_miss_is_counted(self):
        plays = [dict(t=6.0, card="arrows", x=220, y=1150, why="箭雨清 3 隻", ok=True),    # 敵人在 → 打中
                 dict(t=14.0, card="arrows", x=220, y=1150, why="箭雨清 3 隻", ok=True),   # 敵人已不在 → 空招
                 dict(t=15.0, card="fireball", x=220, y=520, why="火球打塔（連帶 0 隻）", ok=True)]   # 純打塔不算
        rv = R.analyze(None, plays, samples=samples())
        self.assertEqual(len(rv["spells"]), 2)
        self.assertEqual(rv["spell_misses"], 1)
        self.assertTrue(any("空招" in x for x in R.lessons(rv)))


if __name__ == "__main__":
    unittest.main()
