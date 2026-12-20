"""Token 用量（usage.py）的單元測試。"""
from __future__ import annotations

import csv
import datetime as dt
import json
import tempfile
import time
import types
import unittest
import unittest.mock
from pathlib import Path

from ai_game_tester import usage


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat().replace("+00:00", "Z")


class TestUsage(unittest.TestCase):
    def test_add_sdk_object_and_dict(self):
        acc = usage.empty()
        sdk = types.SimpleNamespace(input_tokens=100, output_tokens=50, cache_read_input_tokens=1000,
                                    cache_creation_input_tokens=200, cache_creation=None)
        usage.add(acc, sdk, "claude-opus-5-5")
        usage.add(acc, {"input_tokens": 10, "output_tokens": 5,
                        "cache_creation_input_tokens": 300,
                        "cache_creation": {"ephemeral_1h_input_tokens": 300}}, "claude-opus-5-5")
        self.assertEqual((acc["calls"], acc["input"], acc["output"], acc["cache_read"], acc["cache_write"]),
                         (2, 110, 55, 1000, 500))
        self.assertEqual(acc["cache_write_1h"], 300)
        self.assertEqual(usage.total(acc), 110 + 55 + 1000 + 500)
        self.assertEqual(acc["models"], {"claude-opus-5-5": 2})

    def test_cost_uses_model_prices(self):
        acc = usage.empty()
        usage.add(acc, {"input_tokens": 1_000_000, "output_tokens": 1_000_000,
                        "cache_read_input_tokens": 1_000_000, "cache_creation_input_tokens": 2_000_000,
                        "cache_creation": {"ephemeral_1h_input_tokens": 1_000_000}}, "claude-opus-5-5")
        # 4 + 20 + 0.20 + 1M×4×1.25 + 1M×4×2
        self.assertAlmostEqual(usage.cost_usd(acc), 4 + 20 + 0.2 + 5 + 8, places=6)
        self.assertAlmostEqual(usage.cost_usd(acc, "claude-sonnet-5-5"), 2 + 10 + 0.1 + 2.5 + 4, places=6)

    def _transcript(self, folder: Path, t0: float):
        def line(**kw):
            return json.dumps(kw, ensure_ascii=False) + "\n"
        u = {"input_tokens": 3, "output_tokens": 10, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 50}
        u_final = dict(u, output_tokens=40)
        rows = [
            # 同一則回覆分成兩筆（串流中、完成）：只算一次，用 output 較大的
            line(type="assistant", timestamp=_iso(t0 + 10), message={"id": "m1", "model": "claude-opus-5-5", "usage": u}),
            line(type="assistant", timestamp=_iso(t0 + 11), message={"id": "m1", "model": "claude-opus-5-5", "usage": u_final}),
            line(type="assistant", timestamp=_iso(t0 + 20), message={"id": "m2", "model": "claude-opus-5-5", "usage": u}),
            line(type="assistant", timestamp=_iso(t0 + 500), message={"id": "m3", "model": "claude-opus-5-5", "usage": u}),  # 範圍外
            line(type="assistant", timestamp=_iso(t0 + 30), message={"id": "m4", "model": "<synthetic>", "usage": u}),      # 不是 API 呼叫
            line(type="user", timestamp=_iso(t0 + 15), message={"role": "user", "content": "hi"}),
            "not json\n",
        ]
        (folder / "s1.jsonl").write_text("".join(rows), encoding="utf-8")

    def test_claude_code_usage_window_and_dedupe(self):
        folder = Path(tempfile.mkdtemp())
        t0 = time.time() - 1000
        self._transcript(folder, t0)
        acc = usage.claude_code_usage(t0, t0 + 100, folder)
        self.assertEqual(acc["calls"], 2)
        self.assertEqual(acc["output"], 40 + 10)
        self.assertEqual(acc["cache_read"], 2000)
        self.assertEqual(usage.claude_code_usage(t0 + 600, t0 + 700, folder)["calls"], 0)

    def test_claude_code_dir_slug(self):
        p = usage.claude_code_dir(r"d:\AI Game Tester")
        self.assertEqual(p.name.lower(), "d--ai-game-tester")

    def test_record_ledger(self):
        folder = Path(tempfile.mkdtemp())
        acc = usage.add(usage.empty(), {"input_tokens": 5, "output_tokens": 7}, "claude-opus-5-5")
        usage.record(acc, label="第一局", source="api", game="傳說對決", folder=folder)
        usage.record(acc, label="第二局", source="claude-code", folder=folder)
        with (folder / usage.LEDGER).open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["label"] for r in rows], ["第一局", "第二局"])
        self.assertEqual(rows[0]["total"], "12")
        self.assertEqual(rows[0]["models"], "claude-opus-5-5×1")

    def test_summary_fields(self):
        acc = usage.add(usage.empty(), {"input_tokens": 5, "output_tokens": 7}, "claude-opus-5-5")
        s = usage.summary(acc)
        self.assertEqual((s["calls"], s["total"]), (1, 12))
        self.assertIn("cost_usd_est", s)


class TestRunnerTokenSummary(unittest.TestCase):
    def test_agent_usage_goes_to_summary_and_ledger(self):
        from ai_game_tester import games
        from ai_game_tester.runner import RunOptions, TestRun
        from tests.test_core import FakeDev
        run_dir = Path(tempfile.mkdtemp())
        r = TestRun("9", "x", games.ROBLOX, None, RunOptions(mode="monkey"), run_dir, log=lambda m: None)
        r.dev = FakeDev()
        r.dev.close = lambda: None
        r.agent = types.SimpleNamespace(usage=usage.empty(), model="claude-opus-5-5")
        usage.add(r.agent.usage, {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 900},
                  "claude-opus-5-5")
        r.agent.cost_usd = lambda: usage.cost_usd(r.agent.usage)
        with unittest.mock.patch.object(usage, "RESULTS_DIR", run_dir):
            r._finish()
        summary = json.loads((r.dir / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["tokens"]["total"], 1020)
        self.assertTrue((run_dir / usage.LEDGER).exists())


if __name__ == "__main__":
    unittest.main()
