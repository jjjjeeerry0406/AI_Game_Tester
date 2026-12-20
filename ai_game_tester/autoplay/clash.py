"""皇室戰爭（Clash Royale）自動駕駛：只打「訓練營」1 對 1 人機。

  python -m ai_game_tester.autoplay.clash --index 2 --matches 3      （每場自動錄影）

安全規則（寫死在程式裡）：
- 教學結束後，大廳的「對戰」是真人天梯 —— 程式永遠不點它；只走 ☰ → 訓練營 → 確定。
- 每一步先比對畫面（UI 範本），對不上就停下來，不亂點。
- 不碰商店、部落、聊天、購買。

卡牌圖、UI 範本是遊戲的美術（版權屬 Supercell），只存在本機 cache/autoplay/（不進 git），
第一次用 --calibrate 從自己的畫面截取。

畫面座標以 1080x2400 直式為準，執行時依實際解析度縮放。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .. import config

PACKAGE = "com.supercell.clashroyale"
BASE_W, BASE_H = 1080, 2400
SLOTS = [336, 540, 742, 946]          # 手牌 4 格中心 x
CARD_Y = 2180
CARD_BOX = (2090, 2250, 80)           # 截卡牌：y0, y1, 半寬
LANES = {"left": 220, "right": 860}
BRIDGE_Y = 1130                       # 我方橋頭（剛過河往下一點）
RIVER_Y = 1010
OWN_BACK_Y = 1640                     # 國王塔兩側後方（場地下緣圍欄約 y=1700，再下去放不了）
FIELD_BOTTOM_Y = 1660
ENEMY_TOWER = {"left": (220, 520), "right": (860, 520)}
TEMPLATE_DIR = config.CACHE_DIR / "autoplay" if hasattr(config, "CACHE_DIR") else Path("cache/autoplay")
CARD_TEMPLATES = "clash_card_templates.npz"
UI_TEMPLATES = "clash_ui_templates.npz"

# 卡牌資料：聖水、角色。角色決定什麼時候出、放哪裡。
CARDS = {
    "knight":     dict(cost=3, role="melee"),
    "mini_pekka": dict(cost=4, role="melee"),
    "giant":      dict(cost=5, role="tank"),
    "archers":    dict(cost=3, role="ranged"),
    "musketeer":  dict(cost=4, role="ranged"),
    "minions":    dict(cost=3, role="air"),
    "arrows":     dict(cost=3, role="swarm_spell"),
    "fireball":   dict(cost=4, role="spell"),
}
DEFENSE_ORDER = ["knight", "mini_pekka", "musketeer", "archers", "minions"]   # 便宜／耐打的先
SUPPORT_ORDER = ["musketeer", "mini_pekka", "archers", "minions", "knight"]   # 跟在巨人後面

# 遊戲規則（學到的，寫進知識庫）
RULES = [
    ("tip", "聖水", "聖水約每 2.8 秒回 1 點，上限 10；最後 60 秒雙倍聖水。滿 10 還不出牌＝浪費。"),
    ("tip", "對戰時間", "一局 3 分鐘，比皇冠數；平手進延長賽，先拆塔者勝。拆國王塔直接 3 冠獲勝。"),
    ("tip", "放置規則", "部隊只能放在我方半場；拆掉對方公主塔後，該路對方半場前段也能放。法術哪裡都能放。"),
    ("tip", "聖水交換", "用比對方便宜的卡解掉對方的卡＝賺聖水；聖水見底時對方進攻會守不住。"),
    ("tip", "巨人推進", "巨人（5）當肉盾只打建築，後面跟火槍手／迷你皮卡輸出；守住對方反擊後再推。"),
    ("tip", "法術用法", "箭雨（3）清成群小兵；火球（4）打單體／多目標，也能補塔。"),
    ("control", "出牌", "從手牌拖到場上，手指在落點停約 0.2 秒再放開才會出牌（太快放開會被取消）。"),
    ("feature_path", "訓練營（1 對 1 人機）", "大廳右上 ☰ → 訓練營 → 確定。沒有獎勵、不影響獎盃。大廳的「對戰」是真人天梯。"),
    ("screen", "教學", "新手教學 3 場訓練對戰（打 AI 教練）＋取名；教學期間某些按鈕會被鎖住且沒有提示。"),
]


def sc(img_shape) -> tuple[float, float]:
    h, w = img_shape[:2]
    return w / BASE_W, h / BASE_H


def crop(img, x0, y0, x1, y1):
    sx, sy = sc(img.shape)
    return img[int(y0 * sy):int(y1 * sy), int(x0 * sx):int(x1 * sx)]


def _small(a: np.ndarray, size=48) -> np.ndarray:
    import cv2
    return cv2.resize(a, (size, size), interpolation=cv2.INTER_AREA).astype(np.float32)


# ---------------------------------------------------------------- 視覺

@dataclass
class Frame:
    in_battle: bool = False
    elixir: float = 0.0
    bubble: bool = False                       # 教學對話框
    hand: list = field(default_factory=list)   # [(名稱 or None, 可負擔)]
    enemies: list = field(default_factory=list)  # [(x, y)] 敵方單位（紅色等級標記）
    result: str | None = None                  # "win" / "lose" / None


class Vision:
    def __init__(self, card_templates: dict[str, np.ndarray] | None = None):
        self.T = card_templates or {}
        self._gray = {n: t.mean(axis=-1) for n, t in self.T.items()}

    def frame(self, img: np.ndarray) -> Frame:
        f = Frame()
        bar = crop(img, 200, 2040, 1060, 2120).astype(int)
        f.in_battle = bool(((bar[..., 2] > 170) & (bar[..., 0] < 80) & (bar[..., 1] > 80)).mean() > 0.35)
        bub = crop(img, 500, 1480, 920, 1760)
        f.bubble = bool((bub > 240).all(axis=-1).mean() > 0.55)
        if not f.in_battle:
            f.result = self.result(img)
            return f
        el = crop(img, 225, 2335, 1045, 2360).astype(int)
        pink = (el[..., 0] > 170) & (el[..., 2] > 170) & (el[..., 1] < 130)
        f.elixir = round(float(pink.any(axis=0).mean()) * 10, 1)
        f.hand = [self.card(img, x) for x in SLOTS]
        f.enemies = self.enemies(img)
        return f

    def card(self, img, cx) -> tuple[str | None, bool]:
        y0, y1, hw = CARD_BOX
        c = crop(img, cx - hw, y0, cx + hw, y1)
        if c.size == 0 or not self.T:
            return None, False
        s = _small(c)
        if s.std() < 25:                       # 空格（剛出完牌）
            return None, False
        sat = (s.max(axis=-1) - s.min(axis=-1)).mean()
        if sat > 30:                           # 彩色＝聖水夠
            name = min(self.T, key=lambda n: float(((self.T[n] - s) ** 2).mean()))
            return name, True
        g = s.mean(axis=-1)                    # 灰色＝聖水不夠，比灰階
        name = min(self._gray, key=lambda n: float(((self._gray[n] - g) ** 2).mean()))
        return name, False

    @staticmethod
    def enemies(img) -> list[tuple[int, int]]:
        """敵方單位頭上的紅色等級標記 → 連通區塊中心（只看雙方場地，不含上方塔血條）。"""
        import cv2
        sx, sy = sc(img.shape)
        y0 = 330
        fld = crop(img, 0, y0, 1080, 1960).astype(int)
        red = ((fld[..., 0] > 200) & (fld[..., 1] < 70) & (fld[..., 2] < 110)).astype(np.uint8)
        n, _, stats, cent = cv2.connectedComponentsWithStats(red, 8)
        out = []
        for i in range(1, n):
            area = stats[i, cv2.CC_STAT_AREA]
            w, h = stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]
            if area < 12 * sx * sy * 4 or w > 60 * sx * 2 or h > 40 * sy * 2:   # 太小是雜點，太寬是塔血條
                continue
            out.append((int(cent[i][0] / sx), int(cent[i][1] / sy) + y0))
        return out

    @staticmethod
    def crowns(img, y0, y1) -> int:
        """數一排三個皇冠座裡有幾個金色皇冠（拿到的冠）。"""
        n = 0
        for x0 in (170, 400, 670):
            r = crop(img, x0, y0, x0 + 240, y1).astype(int)
            gold = (r[..., 0] > 200) & (r[..., 1] > 140) & (r[..., 2] < 90)
            n += gold.mean() > 0.12
        return n

    @staticmethod
    def result(img) -> str | None:
        """結算畫面（上紅下藍兩條橫幅）：比雙方金色皇冠數 → "win 1:0" / "lose 0:1" / "draw 0:0"。"""
        blue = crop(img, 100, 1280, 980, 1420).astype(int)
        red = crop(img, 160, 720, 920, 860).astype(int)
        is_blue = ((blue[..., 2] > 150) & (blue[..., 0] < 90)).mean() > 0.4
        is_red = ((red[..., 0] > 150) & (red[..., 2] < 110) & (red[..., 1] < 90)).mean() > 0.3
        if not (is_blue and is_red):
            return None
        ours, theirs = Vision.crowns(img, 1090, 1270), Vision.crowns(img, 560, 700)
        word = "win" if ours > theirs else "lose" if theirs > ours else "draw"
        return f"{word} {ours}:{theirs}"


# ---------------------------------------------------------------- 策略

@dataclass
class Play:
    slot: int
    card: str
    x: int
    y: int
    why: str


class Strategy:
    """規則式策略（參考網路上 1 階競技場常見的「巨人＋迷你皮卡」牌組打法）。

    v2（第一輪 3 場：守太多、巨人只推 1 次的那場輸了）：
    1. 讓塔先打：單一敵人在塔的射程外（y < TOWER_ZONE_Y）不出牌；成群或靠近塔才守。
    2. 每路防守冷卻 3.5 秒（敵人已到塔前 2 秒），一次只派一張最便宜合適的卡。
    3. 成群（3 個以上）→ 箭雨。
    4. 守住後 8 秒內聖水 ≥ 6 → 同一路放巨人反攻（防守部隊剛好跟在後面）。
    5. 平常聖水 ≥ 8、雙倍聖水 ≥ 6 就推進；巨人 2.5 秒後補遠程／迷你皮卡。
    6. 聖水滿又沒巨人 → 火球補塔，或便宜部隊從國王塔後方循環。
    """
    TOWER_ZONE_Y = 1280        # 比這更靠近我方塔＝在塔射程裡，要處理
    DEFEND_CD, DEFEND_CD_CLOSE = 3.5, 2.0
    COUNTER_WINDOW = 8.0

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.battle_start: float | None = None
        self.last_play = 0.0
        self.pending_support: tuple[float, str] | None = None   # (時間, 路線)
        self.lane = "right"
        self.last_defend: dict[str, float] = {}
        self.counter: tuple[float, str] | None = None            # (守住的時間, 路線)

    def reset(self):
        self.__init__(self.clock)

    def double_elixir(self) -> bool:
        return self.battle_start is not None and self.clock() - self.battle_start > 120

    def decide(self, f: Frame) -> Play | None:
        now = self.clock()
        if self.battle_start is None:
            self.battle_start = now
        if now - self.last_play < 0.9:
            return None
        hand = {name: i for i, (name, ok) in enumerate(f.hand) if name}
        cost = lambda n: CARDS.get(n, {}).get("cost", 10)
        can = lambda n: n in hand and cost(n) <= f.elixir + 0.05
        double = self.double_elixir()

        threats = sorted([e for e in f.enemies if e[1] > RIVER_Y - 60], key=lambda e: -e[1])
        if threats:
            tx, ty = threats[0]
            lane = "left" if tx < 540 else "right"
            near = [e for e in threats if abs(e[0] - tx) < 220 and abs(e[1] - ty) < 260]
            if len(near) >= 3 and can("arrows"):
                cx = int(np.mean([e[0] for e in near])); cy = int(np.mean([e[1] for e in near]))
                return self._go(hand["arrows"], "arrows", cx, cy, f"箭雨清 {len(near)} 隻", now)
            close = ty > self.TOWER_ZONE_Y
            if not close and len(near) < 2:
                return None                                   # 單一敵人還沒到塔前：讓塔先打、存聖水
            cd = self.DEFEND_CD_CLOSE if close else self.DEFEND_CD
            if now - self.last_defend.get(lane, 0) > cd:
                for n in DEFENSE_ORDER:
                    if can(n):
                        role = CARDS[n]["role"]
                        dy = 380 if role in ("ranged", "air") else 180
                        x = int(np.clip(tx, 120, 960))
                        y = int(np.clip(ty + dy, BRIDGE_Y, FIELD_BOTTOM_Y))
                        self.last_defend[lane] = now
                        self.counter = (now, lane)
                        return self._go(hand[n], n, x, y, f"防守 {lane}（敵 {len(threats)}）", now)
            return None

        # 巨人後面補輸出
        if self.pending_support and now >= self.pending_support[0]:
            lane = self.pending_support[1]
            for n in SUPPORT_ORDER:
                if can(n):
                    self.pending_support = None
                    return self._go(hand[n], n, LANES[lane], BRIDGE_Y + 220, f"支援巨人 {lane}", now)
            if now - self.pending_support[0] > 4:
                self.pending_support = None

        # 守住後反攻：防守部隊還在場上，巨人跟上去
        if self.counter and now - self.counter[0] < self.COUNTER_WINDOW and f.elixir >= 6 and can("giant"):
            lane = self.counter[1]
            self.counter = None
            return self._giant(hand, lane, now, "守住後反攻")

        need = 6 if double else 8
        if f.elixir < need:
            return None
        if can("giant"):
            self.lane = "left" if self.lane == "right" else "right"
            return self._giant(hand, self.lane, now, "巨人推進")
        if f.elixir >= 9.5:
            if can("fireball"):
                x, y = ENEMY_TOWER[self.lane]
                return self._go(hand["fireball"], "fireball", x, y, "聖水滿：火球補塔", now)
            cheap = sorted((n for n in hand if CARDS.get(n, {}).get("role") in ("melee", "ranged", "air") and can(n)), key=cost)
            if cheap:
                n = cheap[0]
                return self._go(hand[n], n, LANES[self.lane], OWN_BACK_Y, "聖水滿：後方循環", now)
        return None

    def _giant(self, hand, lane, now, why) -> Play:
        self.lane = lane
        self.pending_support = (now + 2.5, lane)
        return self._go(hand["giant"], "giant", LANES[lane], BRIDGE_Y, f"{why} {lane}", now)

    def _go(self, slot, card, x, y, why, now) -> Play:
        self.last_play = now
        return Play(slot, card, int(x), int(y), why)


# ---------------------------------------------------------------- 流程（開訓練營、打、結算）

UI_STEPS = {
    # 名稱: (要點的座標, 比對用的範圍)  範圍用來確認畫面對了才點
    "menu_button": ((982, 200), (930, 150, 1040, 250)),
    "training_camp": ((646, 626), (430, 570, 870, 690)),
    "confirm_training": ((736, 1352), (220, 1290, 870, 1410)),
    "result_ok": ((540, 1976), (400, 1925, 680, 2030)),
}


def ui_match(img, tpl: np.ndarray, box) -> float:
    c = _small(crop(img, *box), 32)
    return float(np.abs(c - tpl).mean())


class ClashRunner:
    UI_TOL = 28.0

    def __init__(self, capture, touch, log=print, templates_dir: Path = TEMPLATE_DIR, sleep=time.sleep):
        self.capture, self.touch, self.log, self.sleep = capture, touch, log, sleep
        d = Path(templates_dir)
        cards = np.load(d / CARD_TEMPLATES) if (d / CARD_TEMPLATES).exists() else {}
        self.vision = Vision({k: cards[k] for k in cards})
        ui = np.load(d / UI_TEMPLATES) if (d / UI_TEMPLATES).exists() else {}
        self.ui = {k: ui[k] for k in ui}
        self.strategy = Strategy()

    # --- UI
    def on_screen(self, step: str, img=None) -> bool:
        if step not in self.ui:
            return False
        img = self.capture() if img is None else img
        return ui_match(img, self.ui[step], UI_STEPS[step][1]) < self.UI_TOL

    def press(self, step: str, wait=1.5, tries=6) -> bool:
        """畫面確認無誤才點；等不到就回報失敗（不亂點）。"""
        for _ in range(tries):
            if self.on_screen(step):
                self.touch.tap(*UI_STEPS[step][0])
                self.sleep(wait)
                return True
            self.sleep(0.7)
        self.log(f"找不到「{step}」畫面，停止（不亂點）")
        return False

    def start_training(self) -> bool:
        return self.press("menu_button") and self.press("training_camp") and self.press("confirm_training", wait=6)

    # --- 一局
    def play_match(self, max_s=330) -> dict:
        st = self.strategy
        st.reset()
        t0 = time.monotonic()
        seen_battle = False
        plays: list[dict] = []
        result = None
        out_since = None
        while time.monotonic() - t0 < max_s:
            img = self.capture()
            f = self.vision.frame(img)
            if f.bubble:
                self.touch.tap(540, 1500); self.sleep(0.6); continue
            if f.in_battle:
                seen_battle, out_since = True, None
                p = st.decide(f)
                if p:
                    self.touch.swipe(SLOTS[p.slot], CARD_Y, p.x, p.y, 280, hold_ms=150)
                    # 聖水條約半秒後才更新：看兩次，扣了至少半張卡的費用就算出成
                    cost = CARDS.get(p.card, {}).get("cost", 0)
                    ok = False
                    for wait in (0.35, 0.55):
                        self.sleep(wait)
                        after = self.vision.frame(self.capture())
                        if (not after.in_battle) or after.elixir <= f.elixir - cost * 0.5:
                            ok = True
                            break
                    plays.append(dict(t=round(time.monotonic() - t0, 1), card=p.card, x=p.x, y=p.y, why=p.why,
                                      elixir=f.elixir, ok=ok))
                    self.log(f"{p.why}：{p.card} → ({p.x},{p.y})  聖水 {f.elixir}" + ("" if ok else "  ⚠ 沒出成（聖水沒扣）"))
                self.sleep(0.12)
                continue
            if seen_battle:
                out_since = out_since or time.monotonic()
                if f.result:                     # 皇冠有進場動畫：等一下再讀一次
                    self.sleep(2.0)
                    result = self.vision.result(self.capture()) or f.result
                    break
                if time.monotonic() - out_since > 25:
                    break
            self.sleep(0.4)
        failed = sum(1 for p in plays if not p["ok"])
        return dict(result=result, seconds=round(time.monotonic() - t0), plays=plays, failed_plays=failed,
                    battle_seen=seen_battle)


def calibrate(capture, touch, d: Path, log=print, sleep=time.sleep) -> bool:
    """在大廳執行：截取 UI 範本（☰、訓練營、確認對話框），最後按「否」取消，不會開打。"""
    d.mkdir(parents=True, exist_ok=True)
    ui = {}
    img = capture()
    ui["menu_button"] = _small(crop(img, *UI_STEPS["menu_button"][1]), 32)
    touch.tap(*UI_STEPS["menu_button"][0]); sleep(1.5)
    img = capture()
    ui["training_camp"] = _small(crop(img, *UI_STEPS["training_camp"][1]), 32)
    touch.tap(*UI_STEPS["training_camp"][0]); sleep(1.5)
    img = capture()
    ui["confirm_training"] = _small(crop(img, *UI_STEPS["confirm_training"][1]), 32)
    touch.tap(338, 1352); sleep(1.0)                 # 「否」
    np.savez(d / UI_TEMPLATES, **ui)
    log(f"UI 範本已存：{d / UI_TEMPLATES}")
    return True


def learn_rules(log=print) -> None:
    from ..knowledge import GameKnowledge
    k = GameKnowledge(PACKAGE, game_name="皇室戰爭")
    k.learn([dict(kind=a, name=b, text=c) for a, b, c in RULES], instance="autoplay")
    k.save()
    log(f"規則已寫進知識庫（{len(RULES)} 則）")


# ---------------------------------------------------------------- 命令列

def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    from .. import mumu, usage
    from ..device import Device
    ap = argparse.ArgumentParser(prog="python -m ai_game_tester.autoplay.clash")
    ap.add_argument("--index", required=True)
    ap.add_argument("--matches", type=int, default=1, help="連打幾場訓練營")
    ap.add_argument("--no-record", dest="record", action="store_false", help="不錄影（預設每場都錄）")
    ap.add_argument("--calibrate", action="store_true", help="在大廳截取 UI 範本後結束")
    ap.add_argument("--label", default="")
    ap.add_argument("--no-token-log", action="store_true")
    ap.add_argument("--no-playbook", dest="update_playbook", action="store_false",
                    help="不把戰績寫進 playbooks/clash_royale.md")
    a = ap.parse_args(argv)
    if not mumu.is_own(a.index):
        print(f"mumu-{a.index} 不是測試台的實例，不會操作它。")
        return 2
    info = mumu.instances().get(str(a.index), {})
    serial = mumu.serial_of(info)
    if not serial or not info.get("is_android_started"):
        print(f"mumu-{a.index} 沒有開機。")
        return 2
    out = config.RESULTS_DIR / "autoplay" / ("clash_" + time.strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "autoplay.log", "a", encoding="utf-8")

    def log(msg):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True); logf.write(line + "\n"); logf.flush()

    dev = Device(serial, index=a.index, log=log)
    n = dev.fast()
    if n is None:
        log("MuMu 內建介面無法使用。"); return 1
    if a.calibrate:
        calibrate(n.capture, n, TEMPLATE_DIR, log); dev.close(); return 0
    learn_rules(log)
    runner = ClashRunner(n.capture, n, log)
    if not runner.vision.T:
        log(f"缺少卡牌範本 {TEMPLATE_DIR / CARD_TEMPLATES}"); return 1
    results = []
    for i in range(1, a.matches + 1):
        t_start = time.time()
        if not runner.start_training():
            break
        rec = None
        if a.record:
            from ..recorder import Recorder
            rec = Recorder(n.capture, out / f"match_{i}.mp4").start()
        log(f"第 {i} 場訓練營開始")
        r = runner.play_match()
        if rec:
            rec.stop()
        if r["result"]:                       # 結算畫面已由 Vision.result 確認
            n.tap(*UI_STEPS["result_ok"][0]); time.sleep(5)
        t_end = time.time()
        r.update(match=i, started=t_start, ended=t_end)
        if not a.no_token_log:
            acc = usage.claude_code_usage(t_start, t_end)
            r["tokens"] = usage.summary(acc)
            usage.record(acc, label=a.label or f"{out.name}#{i}", source="claude-code", game="clash_royale",
                         mode="training_camp", instance=f"mumu-{a.index}", duration_s=t_end - t_start,
                         note=f"{r['result'] or '結果未辨識'}，出牌 {len(r['plays'])} 張")
            log("這場指揮層 token：" + usage.fmt(acc))
        log(f"第 {i} 場結束：{r['result'] or '結果未辨識'}，{r['seconds']} 秒，出牌 {len(r['plays'])} 張（沒出成 {r['failed_plays']}）")
        results.append(r)
        if not r["battle_seen"]:
            break
    (out / "summary.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    if results and a.update_playbook:              # 戰績寫回給 AI 的攻略 prompt
        from .. import playbook
        try:
            failed = sum(r.get("failed_plays", 0) for r in results)
            plays = sum(len(r["plays"]) for r in results)
            row = playbook.record_results("clash_royale", a.label or "autoplay", [r["result"] for r in results],
                                          note=f"出牌 {plays} 張，判定沒出成 {failed}")
            log("攻略戰績已更新：" + row)
        except (OSError, ValueError) as e:
            log(f"攻略更新失敗：{e}")
    dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
