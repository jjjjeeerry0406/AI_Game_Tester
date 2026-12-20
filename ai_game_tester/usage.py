"""Token 用量：累加、估算費用、每局寫進總帳（results/token_usage.csv）。

兩種來源：
  - api          測試台自己呼叫 Claude API（ai／hybrid 測試模式的代理）：每次回應的 usage 直接累加。
  - claude-code  在 Claude Code 裡由 Claude 擔任指揮層（例如即時遊戲自動駕駛）：
                 從 Claude Code 的對話記錄檔（~/.claude/projects/<專案>/*.jsonl）加總某段時間內的 usage。

費用是「依 API 定價估算」：用 Claude 訂閱方案時不會真的照這個金額收費。

命令列（回頭計算某段時間 Claude Code 的用量，時間用本地時間）：
  python -m ai_game_tester.usage --since "2026-12-17 15:09" --until "2026-12-17 15:21" [--label 傳說對決5v5] [--save]
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
from pathlib import Path

from .config import RESULTS_DIR

# 每百萬 token 的美元價格：(輸入, 輸出, 快取讀取)。快取寫入：5 分鐘 1.25 倍輸入價、1 小時 2 倍。
PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-fable-5-2": (8.0, 40.0, 0.20),
}
DEFAULT_PRICE = PRICES["claude-opus-5-5"]
LEDGER = "token_usage.csv"
FIELDS = ["time", "label", "source", "game", "mode", "instance", "duration_s", "calls",
          "input", "output", "cache_read", "cache_write", "total", "cost_usd_est", "models", "note"]


def empty() -> dict:
    return {"calls": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0,
            "cache_write_1h": 0, "models": {}}


def _get(u, key: str) -> int:
    v = u.get(key) if isinstance(u, dict) else getattr(u, key, None)
    return int(v or 0)


def add(acc: dict, usage, model: str = "") -> dict:
    """把一次 API 回應的 usage（SDK 物件或 dict）加進累計。acc 缺欄位（舊格式）會自動補上。"""
    for k, v in empty().items():
        acc.setdefault(k, v)
    acc["calls"] += 1
    acc["input"] += _get(usage, "input_tokens")
    acc["output"] += _get(usage, "output_tokens")
    acc["cache_read"] += _get(usage, "cache_read_input_tokens")
    cw = _get(usage, "cache_creation_input_tokens")
    acc["cache_write"] += cw
    cc = usage.get("cache_creation") if isinstance(usage, dict) else getattr(usage, "cache_creation", None)
    if cc:
        acc["cache_write_1h"] += _get(cc, "ephemeral_1h_input_tokens")
    if model:
        acc["models"][model] = acc["models"].get(model, 0) + 1
    return acc


def total(acc: dict) -> int:
    return acc["input"] + acc["output"] + acc["cache_read"] + acc["cache_write"]


def cost_usd(acc: dict, model: str | None = None) -> float:
    """依 API 定價估算。沒指定模型時用累計裡用得最多的那個。"""
    if model is None and acc.get("models"):
        model = max(acc["models"], key=acc["models"].get)
    pin, pout, pread = PRICES.get(model or "", DEFAULT_PRICE)
    w1h = min(acc.get("cache_write_1h", 0), acc.get("cache_write", 0))
    w5m = acc["cache_write"] - w1h
    return (acc["input"] * pin + acc["output"] * pout + acc["cache_read"] * pread
            + w5m * pin * 1.25 + w1h * pin * 2.0) / 1e6


# ---------- Claude Code 對話記錄 ----------

def claude_code_dir(project: str | Path | None = None) -> Path:
    """Claude Code 存這個專案對話記錄的資料夾（路徑中非英數字元都換成 -）。"""
    project = str(project or Path(__file__).resolve().parent.parent)
    slug = re.sub(r"[^A-Za-z0-9]", "-", project)
    base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    for cand in (slug, slug[0].lower() + slug[1:], slug[0].upper() + slug[1:]):
        if (base / cand).is_dir():
            return base / cand
    return base / slug


def _parse_ts(s: str) -> float | None:
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def claude_code_usage(since: float, until: float, folder: str | Path | None = None) -> dict:
    """加總 [since, until]（Unix 秒）之間 Claude Code 的 token 用量。
    同一則回覆在記錄檔裡會分成好幾筆、帶相同的 usage：依 message id 去重。"""
    folder = Path(folder) if folder else claude_code_dir()
    acc = empty()
    seen: dict[str, tuple[dict, str]] = {}
    if not folder.is_dir():
        return acc
    for f in folder.glob("*.jsonl"):
        try:
            if f.stat().st_mtime < since:
                continue
            lines = f.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with lines:
            for line in lines:
                if '"usage"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                m = o.get("message")
                if o.get("type") != "assistant" or not isinstance(m, dict) or not m.get("usage"):
                    continue
                ts = _parse_ts(o.get("timestamp", ""))
                if ts is None or not since <= ts <= until:
                    continue
                model = m.get("model", "")
                if model.startswith("<"):           # <synthetic> 等不是真的 API 呼叫
                    continue
                key = m.get("id") or o.get("requestId") or o.get("uuid")
                prev = seen.get(key)
                # 同一則回覆串流時 output_tokens 會越來越大：留最大的那筆
                if prev is None or _get(m["usage"], "output_tokens") >= _get(prev[0], "output_tokens"):
                    seen[key] = (m["usage"], model)
    for u, model in seen.values():
        add(acc, u, model)
    return acc


# ---------- 總帳 ----------

def summary(acc: dict) -> dict:
    """寫進 summary.json 的精簡版。"""
    return {"calls": acc["calls"], "input": acc["input"], "output": acc["output"],
            "cache_read": acc["cache_read"], "cache_write": acc["cache_write"], "total": total(acc),
            "cost_usd_est": round(cost_usd(acc), 4), "models": acc.get("models", {})}


def record(acc: dict, *, label: str, source: str, game: str = "", mode: str = "", instance: str = "",
           duration_s: float = 0, note: str = "", folder: str | Path | None = None) -> Path:
    """在 results/token_usage.csv 加一列（每局一列）。"""
    path = Path(folder or RESULTS_DIR) / LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    row = {"time": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "label": label, "source": source,
           "game": game, "mode": mode, "instance": instance, "duration_s": round(duration_s),
           "calls": acc["calls"], "input": acc["input"], "output": acc["output"],
           "cache_read": acc["cache_read"], "cache_write": acc["cache_write"], "total": total(acc),
           "cost_usd_est": f"{cost_usd(acc):.4f}",
           "models": " ".join(f"{k}×{v}" for k, v in acc.get("models", {}).items()), "note": note}
    with path.open("a", newline="", encoding="utf-8-sig") as f:      # utf-8-sig：Excel 開中文不亂碼
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)
    return path


def fmt(acc: dict) -> str:
    return (f"{acc['calls']} 次呼叫，共 {total(acc):,} tokens（輸入 {acc['input']:,}、輸出 {acc['output']:,}、"
            f"快取讀取 {acc['cache_read']:,}、快取寫入 {acc['cache_write']:,}），"
            f"依 API 定價估算 US${cost_usd(acc):.2f}")


def main(argv=None) -> int:
    import argparse
    import sys
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="python -m ai_game_tester.usage",
                                 description="計算一段時間內 Claude Code 的 token 用量")
    ap.add_argument("--since", required=True, help="開始時間（本地時間），例如 \"2026-12-17 15:09\"")
    ap.add_argument("--until", default=None, help="結束時間（預設現在）")
    ap.add_argument("--label", default="", help="這一局的名稱")
    ap.add_argument("--game", default="")
    ap.add_argument("--save", action="store_true", help=f"寫進 results/{LEDGER}")
    a = ap.parse_args(argv)
    t0 = dt.datetime.fromisoformat(a.since).timestamp()
    t1 = dt.datetime.fromisoformat(a.until).timestamp() if a.until else dt.datetime.now().timestamp()
    acc = claude_code_usage(t0, t1)
    print(fmt(acc))
    if a.save:
        p = record(acc, label=a.label or a.since, source="claude-code", game=a.game, duration_s=t1 - t0,
                   note=f"{a.since} ~ {a.until or '現在'}")
        print(f"已寫入 {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
