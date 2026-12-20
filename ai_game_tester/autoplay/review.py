"""皇室戰爭賽後錄影檢討：從 match_N.mp4 ＋ summary.json 的出牌紀錄，量出防守和進攻的問題。

量什麼：
- 塔血量：血條長度（我方藍色、對方紅色）→ 每座塔什麼時候掉了多少血
- 敵方進攻波次：敵人（紅色等級標記）過河 → 我方第一張防守牌的反應時間、這一波讓塔掉了多少血
- 我方進攻：巨人推進後 20 秒內對方塔掉了多少血；支援是不是太晚、離巨人太遠
- 法術空招：箭雨／火球落地那一刻，爆炸範圍內有沒有敵人

用法：
    python -m ai_game_tester.autoplay.review results/autoplay/clash_xxx
會在資料夾裡寫 review.json、review.md，並把重點寫進 playbooks/clash_royale.md 的「最近一次錄影檢討」。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

from .clash import ENEMY_BARS, OWN_BARS, PLAY_LAG, RIVER_Y, SPELL_FROM, SPELL_R, SPELL_SPEED, Vision, bar_frac, crop

STEP_S = 0.5            # 取樣間隔
WAVE_GAP_S = 4.0        # 同一路敵人消失超過這麼久＝下一波
DAMAGE_MIN = 0.01       # 血條掉 1% 以上才算受傷（雜訊）


def in_battle(img) -> bool:
    """下方手牌列（藍色）在不在：和 Vision.frame 用同一條規則。"""
    bar = crop(img, 200, 2040, 1060, 2120).astype(int)
    return bool(((bar[..., 2] > 170) & (bar[..., 0] < 80) & (bar[..., 1] > 80)).mean() > 0.35)


def lane_of(x: float) -> str:
    return "left" if x < 540 else "right"


def sample(video: Path, step_s: float = STEP_S) -> list[dict]:
    import cv2
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 20
    every = max(1, int(round(fps * step_s)))
    out, i = [], 0
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        if i % every == 0:
            img = cv2.cvtColor(fr, cv2.COLOR_BGR2RGB)
            if not in_battle(img):            # 結算、大廳、載入畫面的同一位置有別的圖案，會被當成血條
                i += 1
                continue
            out.append(dict(
                t=round(i / fps, 2),
                own={k: bar_frac(img, *v, "blue") for k, v in OWN_BARS.items()},
                enemy={k: bar_frac(img, *v, "red") for k, v in ENEMY_BARS.items()},
                foes=Vision.enemies(img),
            ))
        i += 1
    cap.release()
    return out


def _smooth(vals: list[float | None]) -> list[float]:
    """血條：取 5 點中位數去掉被部隊擋到的雜訊；None 先沿用前一個值（塔倒了後面會一直是 0）。"""
    filled, last, started = [], 1.0, False
    for v in vals:
        if not started:                        # 開場血條有「漲滿」動畫：第一次量到滿格才開始算
            started = v is not None and v >= 0.95
            filled.append(1.0)
            continue
        last = last if v is None else v
        filled.append(last)
    out = []
    for i in range(len(filled)):
        w = filled[max(0, i - 2): i + 3]
        out.append(float(np.median(w)))
    # 血量只會變少：取累積最小值
    return list(np.minimum.accumulate(out)) if out else out


def hp_series(samples: list[dict], side: str) -> dict[str, list[float]]:
    return {k: _smooth([s[side][k] for s in samples]) for k in ("left", "right")}


def damage_events(ts: list[float], hp: list[float]) -> list[dict]:
    """把血量下降切成一段一段（中間停超過 3 秒算新的一段）。"""
    ev, cur = [], None
    for i in range(1, len(hp)):
        d = hp[i - 1] - hp[i]
        if d > 0.002:
            if cur and ts[i] - cur["end"] <= 3.0:
                cur.update(end=ts[i], amount=cur["amount"] + d)
            else:
                cur = dict(start=ts[i - 1], end=ts[i], amount=d)
                ev.append(cur)
    return [dict(start=e["start"], end=e["end"], amount=round(e["amount"], 3))
            for e in ev if e["amount"] >= DAMAGE_MIN]


def waves(samples: list[dict]) -> list[dict]:
    """敵方進攻波次：每一路，敵人第一次出現在我方半場（過河）到離開。"""
    out = []
    for lane in ("left", "right"):
        cur = None
        for s in samples:
            mine = [f for f in s["foes"] if lane_of(f[0]) == lane and f[1] > RIVER_Y + 20]
            if mine:
                deepest = max(f[1] for f in mine)
                if cur and s["t"] - cur["last"] <= WAVE_GAP_S:
                    cur.update(last=s["t"], max_units=max(cur["max_units"], len(mine)),
                               deepest=max(cur["deepest"], deepest))
                else:
                    cur = dict(lane=lane, start=s["t"], last=s["t"], max_units=len(mine), deepest=deepest)
                    out.append(cur)
    return sorted(out, key=lambda w: w["start"])


def analyze(video: Path, plays: list[dict], samples: list[dict] | None = None) -> dict:
    samples = samples if samples is not None else sample(video)
    ts = [s["t"] for s in samples]
    own, enemy = hp_series(samples, "own"), hp_series(samples, "enemy")
    own_dmg = {k: damage_events(ts, v) for k, v in own.items()}
    en_dmg = {k: damage_events(ts, v) for k, v in enemy.items()}

    wv = waves(samples)
    for w in wv:
        defs = [p for p in plays if p.get("ok", True) and p["why"].startswith(("防守", "箭雨"))
                and lane_of(p["x"]) == w["lane"] and w["start"] - 1 <= p["t"] <= w["last"] + 1]
        w["first_defense_s"] = round(defs[0]["t"] - w["start"], 1) if defs else None
        w["defense_cards"] = [p["card"] for p in defs]
        w["tower_damage"] = round(sum(e["amount"] for e in own_dmg[w["lane"]]
                                      if w["start"] - 1 <= e["start"] <= w["last"] + 3), 3)

    pushes = []
    giants = [p for p in plays if p["card"] == "giant" and p.get("ok", True)]
    for g in giants:
        lane = lane_of(g["x"])
        sup = [p for p in plays if p.get("ok", True) and p["card"] != "giant" and p["why"].startswith("支援")
               and lane_of(p["x"]) == lane and 0 < p["t"] - g["t"] <= 8]
        dmg = sum(e["amount"] for e in en_dmg[lane] if g["t"] <= e["start"] <= g["t"] + 20)
        pushes.append(dict(t=g["t"], lane=lane, y=g["y"], why=g["why"], support=[(p["card"], round(p["t"] - g["t"], 1), p["y"]) for p in sup],
                           enemy_tower_damage=round(dmg, 3)))

    spells = spell_hits(samples, plays)

    lat = [w["first_defense_s"] for w in wv if w["first_defense_s"] is not None]
    final_own = {k: round(v[-1], 3) if v else None for k, v in own.items()}
    final_en = {k: round(v[-1], 3) if v else None for k, v in enemy.items()}
    return dict(
        duration_s=ts[-1] if ts else 0,
        own_tower_hp=final_own, enemy_tower_hp=final_en,
        own_damage_total=round(sum(1 - v for v in final_own.values() if v is not None), 3),
        enemy_damage_total=round(sum(1 - v for v in final_en.values() if v is not None), 3),
        own_damage_events=own_dmg, enemy_damage_events=en_dmg,
        waves=wv, undefended_waves=sum(1 for w in wv if w["first_defense_s"] is None and w["tower_damage"] > 0),
        defense_latency_avg=round(float(np.mean(lat)), 1) if lat else None,
        pushes=pushes, pushes_no_damage=sum(1 for p in pushes if p["enemy_tower_damage"] < 0.03),
        spells=spells, spell_misses=sum(1 for x in spells if x["miss"]),
    )


def spell_hits(samples: list[dict], plays: list[dict]) -> list[dict]:
    """每發瞄準部隊的法術：在落地時間附近（±0.5 秒）的畫面裡，範圍內有沒有敵人。純打塔的火球不算。"""
    out = []
    for p in plays:
        if p["card"] not in SPELL_R or not p.get("ok", True):
            continue
        if p["card"] == "fireball" and "連帶 0" in p.get("why", ""):
            continue
        d = float(np.hypot(p["x"] - SPELL_FROM[0], p["y"] - SPELL_FROM[1]))
        t_hit = p["t"] + PLAY_LAG + d / SPELL_SPEED[p["card"]]
        near = [s for s in samples if -0.75 <= s["t"] - t_hit <= 0.25]    # 落地前就被打死的標記會消失：看落地前一小段
        if not near:
            continue
        r = SPELL_R[p["card"]]
        hit = max(sum(1 for e in s["foes"] if np.hypot(e[0] - p["x"], e[1] - p["y"]) <= r) for s in near)
        out.append(dict(t=p["t"], card=p["card"], x=p["x"], y=p["y"], hit=hit, miss=hit == 0))
    return out


def lessons(rv: dict) -> list[str]:
    """把數據轉成可以改策略的具體結論。"""
    out = []
    hurt = [w for w in rv["waves"] if w["tower_damage"] > 0.03]
    late = [w for w in hurt if w["first_defense_s"] is not None and w["first_defense_s"] > 2.5]
    none = [w for w in hurt if w["first_defense_s"] is None]
    if late:
        out.append(f"{len(late)} 波敵人過河後超過 2.5 秒才防守（平均 {np.mean([w['first_defense_s'] for w in late]):.1f} 秒），塔因此掉血。")
    if none:
        out.append(f"{len(none)} 波敵人完全沒派兵防守，只靠塔，共讓塔掉 {sum(w['tower_damage'] for w in none):.0%}。")
    big = [w for w in hurt if w["max_units"] >= 3]
    if big:
        out.append(f"{len(big)} 波是 3 隻以上的成群進攻造成塔傷，需要更早用箭雨或範圍傷害。")
    if rv["pushes"] and rv["pushes_no_damage"] >= max(1, len(rv["pushes"]) // 2):
        out.append(f"{rv['pushes_no_damage']}/{len(rv['pushes'])} 次巨人推進沒有對塔造成傷害（支援不足、太晚或被擋下）。")
    lone = [p for p in rv["pushes"] if not p["support"]]
    if lone:
        out.append(f"{len(lone)} 次巨人推進沒有任何支援跟上。")
    if rv.get("spell_misses"):
        out.append(f"{rv['spell_misses']}/{len(rv['spells'])} 發法術空招（落地時範圍內沒有敵人）：要更早預判敵人走向，或等敵人聚在一起再丟。")
    if rv["own_damage_total"] == 0:
        out.append("我方塔完全沒有受傷。")
    return out


def to_markdown(name: str, rv: dict, ls: list[str]) -> str:
    pct = lambda v: "倒塌" if v == 0 else f"{v:.0%}"
    L = [f"### {name}", "",
         f"- 我方塔剩餘：左 {pct(rv['own_tower_hp']['left'])}、右 {pct(rv['own_tower_hp']['right'])}；"
         f"對方塔剩餘：左 {pct(rv['enemy_tower_hp']['left'])}、右 {pct(rv['enemy_tower_hp']['right'])}",
         f"- 敵方進攻 {len(rv['waves'])} 波，平均防守反應 {rv['defense_latency_avg']} 秒，沒派兵就讓塔受傷的 {rv['undefended_waves']} 波",
         f"- 巨人推進 {len(rv['pushes'])} 次，沒打到塔的 {rv['pushes_no_damage']} 次",
         f"- 法術 {len(rv.get('spells', []))} 發，空招 {rv.get('spell_misses', 0)} 發", ""]
    L += [f"- **{x}**" for x in ls]
    L += ["", "| 波次開始 | 路 | 最多敵人 | 防守反應（秒） | 防守牌 | 塔掉血 |", "|---|---|---|---|---|---|"]
    for w in rv["waves"]:
        L.append(f"| {w['start']:.0f}s | {w['lane']} | {w['max_units']} | {w['first_defense_s'] if w['first_defense_s'] is not None else '沒守'} "
                 f"| {'、'.join(w['defense_cards']) or '-'} | {w['tower_damage']:.0%} |")
    return "\n".join(L) + "\n"


def review_folder(folder: Path, update_playbook: bool = True, log=print) -> list[dict]:
    folder = Path(folder)
    summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    reports, md = [], []
    for m in summary:
        video = folder / f"match_{m['match']}.mp4"
        if not video.exists():
            continue
        rv = analyze(video, m["plays"])
        rv.update(match=m["match"], result=m.get("result"))
        ls = lessons(rv)
        rv["lessons"] = ls
        reports.append(rv)
        md.append(to_markdown(f"第 {m['match']} 場（{m.get('result') or '結果未辨識'}）", rv, ls))
        log(f"第 {m['match']} 場檢討：我方塔損 {rv['own_damage_total']:.0%}，防守反應 {rv['defense_latency_avg']} 秒；" + "；".join(ls))
    (folder / "review.json").write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "review.md").write_text(f"# 錄影檢討：{folder.name}\n\n" + "\n".join(md), encoding="utf-8")
    if update_playbook and reports:
        from .. import playbook
        n = len(reports)
        avg = lambda k: np.mean([r[k] for r in reports if r[k] is not None] or [0])
        zero = sum(1 for r in reports if r["own_damage_total"] == 0)
        head = (f"{folder.name}（{n} 場）：我方塔平均損失 {avg('own_damage_total'):.0%}（滿分 0%），"
                f"塔完全沒受傷 {zero}/{n} 場；平均防守反應 {avg('defense_latency_avg'):.1f} 秒；"
                f"巨人推進沒打到塔 {sum(r['pushes_no_damage'] for r in reports)}/{sum(len(r['pushes']) for r in reports)} 次；"
                f"法術空招 {sum(r.get('spell_misses', 0) for r in reports)}/{sum(len(r.get('spells', [])) for r in reports)} 發。")
        body = [head] + sorted({x for r in reports for x in r["lessons"]})
        playbook.set_block("clash_royale", "REVIEW", "\n".join(f"- {x}" for x in body))
    return reports


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="python -m ai_game_tester.autoplay.review")
    ap.add_argument("folder")
    ap.add_argument("--no-playbook", action="store_true")
    a = ap.parse_args(argv)
    review_folder(Path(a.folder), update_playbook=not a.no_playbook)
    return 0


if __name__ == "__main__":
    sys.exit(main())
