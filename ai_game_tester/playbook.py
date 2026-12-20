"""遊戲攻略 prompt（playbooks/<遊戲>.md）：給任何 AI 用的系統提示，隨實戰持續更新。

攻略檔裡有兩段由程式維護的區塊：
- <!-- AUTO:FINDINGS:START/END -->：實戰發現，一行一則，重複的不再寫入
- <!-- AUTO:RESULTS:START/END -->：戰績表，一批對戰一列

命令列：
    python -m ai_game_tester.playbook add clash_royale "新發現的內容" [--source 實戰]
    python -m ai_game_tester.playbook result clash_royale --label v3 --results "win 2:1" "draw 1:1"
    python -m ai_game_tester.playbook export clash_royale [--out prompt.md]
export 會把攻略加上知識庫（cache/knowledge）裡學到的筆記，合成一份可以直接貼給其他 AI 的 prompt。
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

from . import config

PLAYBOOK_DIR = config.PROJECT_DIR / "playbooks"
MARK = "<!-- AUTO:{name}:{edge} -->"
# 攻略檔名 → 知識庫用的套件名稱
PACKAGES = {"clash_royale": "com.supercell.clashroyale"}


def path_of(game: str, folder: Path | None = None) -> Path:
    return Path(folder or PLAYBOOK_DIR) / f"{game}.md"


def _block(text: str, name: str) -> tuple[int, int]:
    start, end = MARK.format(name=name, edge="START"), MARK.format(name=name, edge="END")
    i, j = text.find(start), text.find(end)
    if i < 0 or j < i:
        raise ValueError(f"攻略檔缺少 {start} / {end} 標記")
    return i + len(start), j


def _insert(p: Path, name: str, line: str) -> None:
    text = p.read_text(encoding="utf-8")
    _, j = _block(text, name)
    head = text[:j].rstrip("\n")
    p.write_text(head + "\n" + line + "\n" + text[j:], encoding="utf-8")


def set_block(game: str, name: str, body: str, folder: Path | None = None) -> None:
    """整段取代一個 AUTO 區塊（例如「最近一次錄影檢討」，只保留最新的）。"""
    p = path_of(game, folder)
    text = p.read_text(encoding="utf-8")
    i, j = _block(text, name)
    p.write_text(text[:i] + "\n" + body.strip("\n") + "\n" + text[j:], encoding="utf-8")


def _key(s: str) -> str:
    return re.sub(r"[\s，。、,.;；:：（）()「」]+", "", s).lower()


def findings(game: str, folder: Path | None = None) -> list[str]:
    text = path_of(game, folder).read_text(encoding="utf-8")
    i, j = _block(text, "FINDINGS")
    return [ln[2:] for ln in text[i:j].splitlines() if ln.startswith("- ")]


def add_finding(game: str, text: str, source: str = "實戰", folder: Path | None = None,
                date: str | None = None) -> bool:
    """追加一則實戰發現；內容已存在（忽略日期、標點）就不寫，回傳 False。"""
    text = " ".join((text or "").split())
    if not text:
        return False
    k = _key(text)
    for old in findings(game, folder):
        body = old.split("｜", 1)[-1]
        body = re.sub(r"（[^（）]*）$", "", body)
        if _key(body) == k:
            return False
    date = date or time.strftime("%Y-%m-%d")
    tail = f"（{source}）" if source else ""
    _insert(path_of(game, folder), "FINDINGS", f"- {date}｜{text}{tail}")
    return True


def tally(results: list[str]) -> tuple[str, str]:
    """['win 2:1', 'draw 1:1', None] → ('1/1/0', '2:1、1:1、未辨識')"""
    w = d = l = 0
    scores = []
    for r in results:
        r = r or ""
        if r.startswith("win"):
            w += 1
        elif r.startswith("draw"):
            d += 1
        elif r.startswith("lose"):
            l += 1
        m = re.search(r"\d+:\d+", r)
        scores.append(m.group(0) if m else "未辨識")
    return f"{w}/{d}/{l}", "、".join(scores)


def record_results(game: str, label: str, results: list[str], note: str = "",
                   folder: Path | None = None, date: str | None = None) -> str:
    wdl, scores = tally(results)
    cell = lambda s: str(s).replace("|", "／").replace("\n", " ")
    row = f"| {date or time.strftime('%Y-%m-%d')} | {cell(label) or '-'} | {len(results)} | {wdl} | {scores} | {cell(note)} |"
    _insert(path_of(game, folder), "RESULTS", row)
    return row


def export(game: str, folder: Path | None = None, knowledge_dir: Path | None = None) -> str:
    """攻略＋知識庫筆記，合成一份給其他 AI 的 prompt。"""
    text = path_of(game, folder).read_text(encoding="utf-8")
    pkg = PACKAGES.get(game)
    notes = []
    if pkg:
        from .knowledge import NOTE_KIND_ZH, GameKnowledge
        k = GameKnowledge(pkg, folder=knowledge_dir) if knowledge_dir else GameKnowledge(pkg)
        for kind, lst in k.data["notes"].items():
            for n in lst:
                notes.append(f"- [{NOTE_KIND_ZH.get(kind, kind)}] {n['name']}：{n['text']}")
    if notes:
        text += "\n\n## 附錄：知識庫筆記（測試中自動學到）\n\n" + "\n".join(notes) + "\n"
    return text


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="python -m ai_game_tester.playbook")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("add", help="追加一則實戰發現")
    a1.add_argument("game"); a1.add_argument("text"); a1.add_argument("--source", default="實戰")
    a2 = sub.add_parser("result", help="追加一列戰績")
    a2.add_argument("game"); a2.add_argument("--label", default="")
    a2.add_argument("--results", nargs="+", required=True); a2.add_argument("--note", default="")
    a3 = sub.add_parser("export", help="輸出給其他 AI 的完整 prompt")
    a3.add_argument("game"); a3.add_argument("--out")
    a = ap.parse_args(argv)
    if a.cmd == "add":
        print("已追加" if add_finding(a.game, a.text, a.source) else "已有相同內容，未追加")
    elif a.cmd == "result":
        print(record_results(a.game, a.label, a.results, a.note))
    else:
        text = export(a.game)
        if a.out:
            Path(a.out).write_text(text, encoding="utf-8"); print(f"已輸出：{a.out}")
        else:
            print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
