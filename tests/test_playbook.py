import shutil
import tempfile
import unittest
from pathlib import Path

from ai_game_tester import playbook

REAL = playbook.PLAYBOOK_DIR / "clash_royale.md"


class PlaybookTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        shutil.copy(REAL, self.dir / "clash_royale.md")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_real_playbook_has_markers(self):
        text = REAL.read_text(encoding="utf-8")
        for name in ("FINDINGS", "RESULTS"):
            playbook._block(text, name)          # 不丟例外就是標記齊全
        self.assertIn("對戰", text)              # 安全規則：真人天梯不能按
        self.assertTrue(playbook.findings("clash_royale"))

    def test_add_finding_dedupes(self):
        n = len(playbook.findings("clash_royale", self.dir))
        self.assertTrue(playbook.add_finding("clash_royale", "火球打塔可在延長賽收尾", folder=self.dir, date="2026-12-20"))
        self.assertFalse(playbook.add_finding("clash_royale", "火球打塔可在延長賽收尾。", folder=self.dir))
        # 已存在的舊發現（不同日期、不同來源）也算重複
        self.assertFalse(playbook.add_finding("clash_royale", "結算畫面一定要按「確定」回大廳，否則下一場進不去。",
                                              source="別的來源", folder=self.dir))
        f = playbook.findings("clash_royale", self.dir)
        self.assertEqual(len(f), n + 1)
        self.assertEqual(f[-1], "2026-12-20｜火球打塔可在延長賽收尾（實戰）")

    def test_finding_stays_inside_block(self):
        playbook.add_finding("clash_royale", "測試用發現", folder=self.dir)
        text = (self.dir / "clash_royale.md").read_text(encoding="utf-8")
        i, j = playbook._block(text, "FINDINGS")
        self.assertIn("測試用發現", text[i:j])
        self.assertEqual(text.count("測試用發現"), 1)

    def test_record_results(self):
        row = playbook.record_results("clash_royale", "v3", ["win 2:1", "draw 1:1", None, "lose 0:1"],
                                      note="a|b", folder=self.dir, date="2026-12-20")
        self.assertEqual(row, "| 2026-12-20 | v3 | 4 | 1/1/1 | 2:1、1:1、未辨識、0:1 | a／b |")
        text = (self.dir / "clash_royale.md").read_text(encoding="utf-8")
        i, j = playbook._block(text, "RESULTS")
        self.assertTrue(text[i:j].rstrip().endswith(row))

    def test_export_appends_knowledge(self):
        from ai_game_tester.knowledge import GameKnowledge
        kd = self.dir / "k"
        k = GameKnowledge(playbook.PACKAGES["clash_royale"], folder=kd)
        k.learn([dict(kind="tip", name="測試", text="迷你皮卡守巨人")]); k.save()
        out = playbook.export("clash_royale", folder=self.dir, knowledge_dir=kd)
        self.assertIn("迷你皮卡守巨人", out)
        self.assertTrue(out.startswith("# 皇室戰爭"))


if __name__ == "__main__":
    unittest.main()
