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
ENEMY_KING = (540, 330)
KING_BACK_X = {"left": 400, "right": 680}   # 國王塔後方偏左／偏右（正後方被塔擋住不能放）
FIREBALL_R = 150           # 火球爆炸半徑約 2.5 格
SPREAD_MIN = 130           # 我方部隊彼此至少隔這麼遠
ENEMY_TOWER = {"left": (220, 520), "right": (860, 520)}
TEMPLATE_DIR = config.CACHE_DIR / "autoplay" if hasattr(config, "CACHE_DIR") else Path("cache/autoplay")
CARD_TEMPLATES = "clash_card_templates.npz"
UI_TEMPLATES = "clash_ui_templates.npz"
TUNING_FILE = "clash_tuning.json"     # 法術空招後自動調整的參數，下一場沿用

# 法術：爆炸半徑、飛行速度（從國王塔飛出去，px/秒）；出牌到法術生效還有拖曳延遲
SPELL_R = {"arrows": 240, "fireball": FIREBALL_R}
SPELL_SPEED = {"arrows": 1500.0, "fireball": 1000.0}
SPELL_FROM = (540, 1560)
PLAY_LAG = 0.35
MAX_SPEED = 150.0           # 敵人移動速度上限（px/秒），超過視為追蹤配錯
DEFAULT_TUNING = {"arrows": {"lead_adj": 0.0, "min_group": 3},
                  "fireball": {"lead_adj": 0.0, "min_group": 4}}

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
    enemy_hp: dict = field(default_factory=dict)  # {"left"/"right": 0～1 或 None（看不到／塔倒）}


# 塔血條（1080x2400 基準）：x 起點、x 終點、y 範圍。已用畫面上的血量數字校正（誤差 < 3%）。
OWN_BARS = {"left": (176, 308, 1418, 1450), "right": (814, 944, 1418, 1450)}
ENEMY_BARS = {"left": (177, 308, 392, 422), "right": (815, 944, 392, 422)}


def bar_frac(img, x0, x1, y0, y1, color: str) -> float | None:
    """血條剩餘比例 0～1；整條找不到回傳 None（被擋住、塔倒了、或還沒受傷的國王塔）。"""
    sx, _ = sc(img.shape)
    r = crop(img, x0 - 10, y0, x1 + 10, y1).astype(int)
    if color == "blue":
        m = (r[..., 2] > 170) & (r[..., 2] - r[..., 0] > 60) & (r[..., 1] > 110)
    else:
        m = (r[..., 0] > 180) & (r[..., 1] < 90) & (r[..., 2] < 120)
    white = (r > 200).all(axis=-1)              # 血條上的血量數字（白字）也算血條的一部分
    col = (m.sum(axis=0) >= 2) | (white.sum(axis=0) >= 3)
    idx = np.where(col)[0]
    if len(idx) == 0 or idx[0] > 35 * sx:       # 左端附近沒有藍／紅色：不是血條
        return None
    # 從左端往右走，只接受連續的血條（容許數字造成的小缺口）；旁邊部隊的血條、等級標記不算
    gap, end = int(8 * sx) + 1, idx[0]
    for c in idx[1:]:
        if c - end > gap:
            break
        end = c
    right = x0 - 10 + end / sx
    return float(np.clip((right - x0) / (x1 - x0), 0, 1))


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
        f.enemy_hp = {k: bar_frac(img, *v, "red") for k, v in ENEMY_BARS.items()}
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
    """規則式策略 v3：參考真人示範（3:0、約 1 分鐘拆完）與錄影檢討（v2.2 三場勝但塔損 107～184%）。

    防守（目標：塔不受傷）
    1. 敵人一過河就處理，不再「讓塔先打」；同一路 1.2 秒後可以再補一張（敵人越多、越靠近塔越要補）。
    2. 1～2 隻：迷你皮卡／騎士放在敵人前方擋路（稍微往場中間拉，讓兩座塔都打得到）；
       3 隻以上：先箭雨，再放火槍手／弓箭手在塔前輸出。遠程、空中部隊一律放在塔前，不放在橋頭。
    3. 出牌後 0.9 秒內，把剛花掉的聖水先扣掉（聖水條慢半拍），避免連出兩張其實買不起的牌。
    進攻（集中一路、整團推進）
    4. 只推「對方血最少的那一路」，不再每次換路；拆掉一座塔後持續同一路打國王塔。
    5. 聖水 ≥ 9（雙倍聖水 ≥ 7）才開推：巨人放在自己公主塔前，支援 0.8 秒內放在巨人正後方，一起走過去；
       巨人過河時再補第二張支援。守住後 6 秒內聖水 ≥ 5 → 在防守部隊前方放巨人反攻。
    6. 對方某路塔倒了：那一路的對方半場也能放，近戰／弓箭手直接放到國王塔前。
    7. 聖水快滿又沒有巨人：最便宜的部隊放在推進那一路的後場；最後 60 秒火球直接打塔。
    """
    DEFEND_CD = 0.9
    SUPPORT_TTL = 8.0           # 支援排程等聖水最多等多久（巨人走到橋約 8 秒）
    MP_WAIT_Y = 1150            # 單一大隻還沒走到這裡才等迷你皮卡，再深就先放別的擋
    # 聖水規劃：進攻要留防守的錢，防守不要把反攻的錢花光
    DEF_RESERVE = 3.0           # 進攻／循環出牌後至少還剩這麼多（夠放一張騎士／弓箭手擋下一波）
    DEF_RESERVE_DOUBLE = 2.0    # 雙倍聖水回得快，留少一點
    COUNTER_RESERVE = 1.0       # 反攻巨人放下去後至少還剩這麼多（防守部隊還活著，可以少留）
    OPENING_S = 15.0            # 開場先看對方出什麼，不先推（v3.3 錄影：開場推進後沒錢防守）
    PUSH_FULL = 9.8             # 單倍聖水時，滿了才從後方推（巨人 5＋支援 4，還留得出防守）
    DANGER_Y = 1300             # 敵人走到這裡（快打到塔）就不管預算，全力防守
    INCOMING_Y = RIVER_Y - 300  # 對方半場這條線以下有 3 隻以上＝大波快過河：先存聖水，不推
    FINISH_HP = 0.12            # 對方塔血低於這個比例：火球直接補刀（不管預算）
    PLAY_GAP = 0.5
    COUNTER_WINDOW = 8.0
    WAVE_RESET = 3.0
    POCKET_Y = 760              # 對方塔倒後，該路對方半場可放的位置（國王塔前）

    def __init__(self, clock=time.monotonic, tuning: dict | None = None):
        self.clock = clock
        self.tuning = json.loads(json.dumps(tuning or DEFAULT_TUNING))
        for k, v in DEFAULT_TUNING.items():
            self.tuning.setdefault(k, dict(v))
        self.history: list[tuple[float, list]] = []                  # 最近 1.5 秒的敵人位置（算移動速度）
        self.spell_checks: list[dict] = []                           # 等著驗證有沒有打到的法術
        self.spell_log: list[dict] = []                              # 每發法術的結果
        self.notes: list[str] = []                                   # 給執行層寫進 log 的訊息
        self.hit_streak = {"arrows": 0, "fireball": 0}
        self.battle_start: float | None = None
        self.last_play = 0.0
        self.recent: list[tuple[float, int]] = []                   # (時間, 花掉的聖水)
        self.supports: list[tuple[float, str, int, tuple]] = []     # (時間, 路線, y, 卡牌順序)
        self.last_defend: dict[str, float] = {}
        self.wave_defenders: dict[str, int] = {"left": 0, "right": 0}
        self.wave_spent: dict[str, float] = {"left": 0.0, "right": 0.0}   # 這一波已經花在防守的聖水
        self.last_threat: dict[str, float] = {}
        self.counter: tuple[float, str] | None = None
        self.enemy_hp = {"left": 1.0, "right": 1.0}
        self.enemy_down: set[str] = set()
        self._missing: dict[str, float] = {}
        self.placed: list[tuple[float, int, int]] = []              # (時間, x, y) 我方放過的部隊

    def reset(self):
        self.__init__(self.clock, self.tuning)

    def elapsed(self) -> float:
        return 0.0 if self.battle_start is None else self.clock() - self.battle_start

    def double_elixir(self) -> bool:
        return self.elapsed() > 120

    # --- 狀態追蹤
    def _track_towers(self, f: Frame, now: float):
        for lane in ("left", "right"):
            v = (f.enemy_hp or {}).get(lane)
            if v is None:
                if self.enemy_hp[lane] < 0.35 and lane not in self.enemy_down:
                    since = self._missing.setdefault(lane, now)
                    if now - since > 2.5:
                        self.enemy_down.add(lane)
            else:
                self._missing.pop(lane, None)
                self.enemy_hp[lane] = min(self.enemy_hp[lane], v)

    def push_lane(self) -> str:
        if self.enemy_down:
            return sorted(self.enemy_down)[0]
        return min(("left", "right"), key=lambda k: (self.enemy_hp[k], k != "left"))

    # --- 決策
    def decide(self, f: Frame) -> Play | None:
        now = self.clock()
        if self.battle_start is None:
            self.battle_start = now
        self._track_towers(f, now)
        self.history = [(t, e) for t, e in self.history if now - t < 1.5] + [(now, list(f.enemies))]
        self._check_spells(f, now)
        if now - self.last_play < self.PLAY_GAP:
            return None
        self.recent = [(t, c) for t, c in self.recent if now - t < 0.9]
        elixir = f.elixir - sum(c for _, c in self.recent)
        hand = {name: i for i, (name, ok) in enumerate(f.hand) if name}
        cost = lambda n: CARDS.get(n, {}).get("cost", 10)
        can = lambda n: n in hand and cost(n) <= elixir + 0.05

        if not any(e[1] > self.DANGER_Y for e in f.enemies):   # 對方塔快倒了：補刀優先（我方塔沒危險時）
            fin = self._finish(f, now, hand, can)
            if fin:
                return fin
        p = self._defend(f, now, hand, can)
        if p:
            return p
        if any(e[1] > RIVER_Y - 20 for e in f.enemies):   # 敵人還在我方半場：聖水留著防守
            return None
        if sum(1 for e in f.enemies if e[1] > self.INCOMING_Y) >= 3:   # 大波快過河：先存聖水
            return None
        return self._attack(f, now, hand, can, elixir, cost)

    def _finish(self, f, now, hand, can) -> Play | None:
        """對方公主塔只剩一點血（v3.4 錄影：塔剩 6.8% 沒收掉，0:1 輸）：火球直接打塔。"""
        if not can("fireball"):
            return None
        low = [k for k in ("left", "right") if k not in self.enemy_down and self.enemy_hp[k] <= self.FINISH_HP]
        if not low:
            return None
        lane = min(low, key=lambda k: self.enemy_hp[k])
        tx, ty = ENEMY_TOWER[lane]
        return self._go(hand["fireball"], "fireball", tx, ty, f"火球補刀 {lane}（塔剩 {self.enemy_hp[lane]:.0%}）", now)

    def _defend(self, f, now, hand, can) -> Play | None:
        # 成群小兵：快過河就用箭雨（法術哪裡都能放），沒有箭雨、4 隻以上用火球
        coming = [e for e in f.enemies if e[1] > RIVER_Y - 160]
        for cx0, cy0 in sorted(coming, key=lambda e: -e[1]):
            grp = [e for e in coming if abs(e[0] - cx0) < 200 and abs(e[1] - cy0) < 220]
            mg = lambda n: self.tuning[n]["min_group"]
            spell = ("arrows" if len(grp) >= mg("arrows") and can("arrows")
                     else "fireball" if len(grp) >= mg("fireball") and can("fireball") else None)
            if spell:
                (cx, cy), n_in = self.aim(spell, grp)
                if n_in < min(mg(spell), len(grp)) - 1:      # 預判後大部分會跑出範圍：先不丟
                    break
                ln = "left" if cx < 540 else "right"
                self.wave_defenders[ln] = self.wave_defenders.get(ln, 0) + 1
                self.wave_spent[ln] += CARDS[spell]["cost"]
                return self._go(hand[spell], spell, cx, cy, f"{'箭雨' if spell == 'arrows' else '火球'}清 {len(grp)} 隻", now,
                                expect=n_in)
            break
        threats = [e for e in f.enemies if e[1] > RIVER_Y - 20]
        for lane in ("left", "right"):
            mine = [e for e in threats if (e[0] < 540) == (lane == "left")]
            if mine:
                self.last_threat[lane] = now
            elif now - self.last_threat.get(lane, -99) > self.WAVE_RESET:
                self.wave_defenders[lane] = 0
                self.wave_spent[lane] = 0.0
        if not threats:
            return None
        tx, ty = max(threats, key=lambda e: e[1])
        lane = "left" if tx < 540 else "right"
        near = [e for e in threats if abs(e[0] - tx) < 240 and abs(e[1] - ty) < 280]
        n_def = self.wave_defenders[lane]
        need_more = n_def == 0 or len(near) > 2 * n_def or (ty > 1300 and n_def < 3)
        if not need_more or now - self.last_defend.get(lane, -99) < self.DEFEND_CD:
            return None
        # 防守預算：這一波花的聖水不超過敵人估計值＋1（留錢反攻）；敵人快打到塔就不管預算
        if ty < self.DANGER_Y and self.wave_spent[lane] >= self.threat_elixir(near) + 1:
            return None
        order = (["mini_pekka", "knight", "minions", "musketeer", "archers"] if len(near) <= 2
                 else ["musketeer", "archers", "knight", "minions", "mini_pekka"])
        if n_def >= 1:                                  # 已經有人擋：補輸出
            order = ["musketeer", "archers", "minions", "mini_pekka", "knight"]
        elif len(near) == 1 and "mini_pekka" in hand and not can("mini_pekka") and ty < self.MP_WAIT_Y:
            return None                                 # 單一大隻（例如巨人）：等迷你皮卡，比騎士有效
        to_mid = 60 if lane == "left" else -60          # 往場中間拉
        for n in order:
            if not can(n):
                continue
            if CARDS[n]["role"] in ("ranged", "air"):
                x = LANES[lane] + to_mid
                y = int(np.clip(ty + 380, 1300, 1560))
            else:
                x = int(np.clip(tx + to_mid, 120, 960))
                y = int(np.clip(ty + 200, RIVER_Y + 140, 1420))
            x, y = self._spread(x, y, now)
            self.last_defend[lane] = now
            self.wave_defenders[lane] = n_def + 1
            self.wave_spent[lane] += CARDS[n]["cost"]
            self.counter = (now, lane)
            return self._go(hand[n], n, x, y, f"防守 {lane}（敵 {len(near)}）", now)
        return None

    def _attack(self, f, now, hand, can, elixir, cost) -> Play | None:
        double = self.double_elixir()
        reserve = self.DEF_RESERVE_DOUBLE if double else self.DEF_RESERVE
        # 排好的支援（跟在巨人後面）：第一張一定跟，後面的要留得住防守預算
        for i, (t, lane, y, order) in enumerate(self.supports):
            if now >= t:
                first = i == 0 and len(self.supports) == 2
                for n in order:
                    if can(n) and (first or elixir - cost(n) >= reserve - 0.05):
                        del self.supports[i]
                        x, y2 = self._spread(LANES[lane], y, now)
                        return self._go(hand[n], n, x, y2, f"支援巨人 {lane}", now)
                if now - t > self.SUPPORT_TTL:
                    del self.supports[i]
                break
        # 巨人推進中：先把支援的錢留著（最便宜的支援 3），其他出牌要在支援之外還留得出防守預算
        if self.supports:
            reserve += 3.0
        spare = lambda n: elixir - cost(n) >= reserve - 0.05          # 出了這張還留得住預算
        # 守住後反攻：巨人放在防守部隊前面（巨人 5 ＋ 至少留 2）
        counter_need = cost("giant") + (self.COUNTER_RESERVE - 1 if double else self.COUNTER_RESERVE)
        if self.counter and now - self.counter[0] < self.COUNTER_WINDOW and elixir >= counter_need and can("giant"):
            lane = self.counter[1]
            self.counter = None
            return self._giant(hand, lane, now, "守住後反攻", x=LANES[lane], y=BRIDGE_Y + 120, support_y=1400, support_dt=0.8)
        lane = self.push_lane()
        # 對方塔倒了：直接打國王塔
        if lane in self.enemy_down:
            px = 420 if lane == "left" else 660
            for n in ("mini_pekka", "knight", "archers", "musketeer", "minions"):
                if can(n) and spare(n):
                    return self._go(hand[n], n, px, self.POCKET_Y, f"打國王塔 {lane}", now)
        need = 7 if double else self.PUSH_FULL
        if elixir >= need and can("giant") and self.elapsed() >= self.OPENING_S:            # 巨人放在國王塔後方（偏推進那一路），慢慢走、讓支援跟上
            return self._giant(hand, lane, now, "巨人推進", x=KING_BACK_X[lane], y=OWN_BACK_Y,
                               support_y=OWN_BACK_Y, support_dt=3.0)
        if can("fireball"):
            tx, ty = ENEMY_TOWER[lane] if lane not in self.enemy_down else ENEMY_KING
            delay = self.spell_delay("fireball", tx, ty)
            x, y, hit = self.fireball_target(lane, self.predict(f.enemies, delay))
            if spare("fireball") and ((self.elapsed() > 120) or elixir >= 9.5 or hit >= 2):
                return self._go(hand["fireball"], "fireball", x, y, f"火球打塔（連帶 {hit} 隻）", now, expect=hit)
        if elixir >= 9.5:
            cheap = sorted((n for n in hand if CARDS.get(n, {}).get("role") in ("melee", "ranged", "air") and can(n)), key=cost)
            if cheap:
                return self._go(hand[cheap[0]], cheap[0], LANES[lane], OWN_BACK_Y, "聖水滿：後方循環", now)
        return None

    @staticmethod
    def threat_elixir(near) -> float:
        """估計這一波敵人值多少聖水：看到的單位數（紅色等級標記，大約一隻 1 聖水），至少 3、最多 9。"""
        return float(np.clip(len(near), 3, 9))

    def fireball_target(self, lane, enemies) -> tuple[int, int, int]:
        """火球落點：塔＋塔旁的敵人一起砸（塔一定要在爆炸範圍內）。回傳 (x, y, 連帶打到幾隻)。"""
        tx, ty = ENEMY_TOWER[lane] if lane not in self.enemy_down else ENEMY_KING
        near = [e for e in enemies if np.hypot(e[0] - tx, e[1] - ty) < FIREBALL_R * 2]
        if not near:
            return tx, ty, 0
        cx = (tx + sum(e[0] for e in near)) / (len(near) + 1)
        cy = (ty + sum(e[1] for e in near)) / (len(near) + 1)
        d = np.hypot(cx - tx, cy - ty)
        if d > FIREBALL_R * 0.7:                        # 往塔拉回來，塔留在範圍內
            k = FIREBALL_R * 0.7 / d
            cx, cy = tx + (cx - tx) * k, ty + (cy - ty) * k
        hit = sum(1 for e in near if np.hypot(e[0] - cx, e[1] - cy) <= FIREBALL_R)
        return int(cx), int(cy), hit

    def _spread(self, x, y, now) -> tuple[int, int]:
        """小單位不要擠在一起（容易被一顆法術清掉）：避開最近 5 秒放過的位置。"""
        recent = [(px, py) for t, px, py in self.placed if now - t < 5]
        for dx in (0, 130, -130, 220, -220):
            nx = int(np.clip(x + dx, 120, 960))
            if all(np.hypot(nx - px, y - py) >= SPREAD_MIN for px, py in recent):
                return nx, y
        return int(x), int(y)

    def _giant(self, hand, lane, now, why, x, y, support_y, support_dt) -> Play:
        self.supports = [(now + support_dt, lane, support_y, ("musketeer", "archers", "mini_pekka", "minions", "knight")),
                         (now + support_dt + 5.0, lane, BRIDGE_Y + 160, ("mini_pekka", "minions", "archers", "musketeer"))]
        return self._go(hand["giant"], "giant", x, y, f"{why} {lane}", now)

    # --- 法術預判與空招檢查
    def velocity(self, x, y) -> tuple[float, float]:
        """這個敵人的移動速度：跟約 0.5 秒前最近的點比。找不到就當靜止。"""
        now = self.history[-1][0] if self.history else 0.0
        old = [(t, e) for t, e in self.history if 0.3 <= now - t <= 0.9]
        if not old:
            return 0.0, 0.0
        t0, pts = min(old, key=lambda h: abs(now - h[0] - 0.5))
        if not pts:
            return 0.0, 0.0
        q = min(pts, key=lambda e: np.hypot(e[0] - x, e[1] - y))
        if np.hypot(q[0] - x, q[1] - y) > 120:
            return 0.0, 0.0
        dt = now - t0
        vx, vy = (x - q[0]) / dt, (y - q[1]) / dt
        sp = np.hypot(vx, vy)
        if sp > MAX_SPEED:
            vx, vy = vx * MAX_SPEED / sp, vy * MAX_SPEED / sp
        return float(vx), float(vy)

    def spell_delay(self, spell, x, y) -> float:
        """出牌到法術落地要幾秒（拖曳延遲＋從國王塔飛過去）＋空招後學到的修正。"""
        d = np.hypot(x - SPELL_FROM[0], y - SPELL_FROM[1])
        return max(0.1, PLAY_LAG + d / SPELL_SPEED[spell] + self.tuning[spell]["lead_adj"])

    def predict(self, pts, delay) -> list[tuple[int, int]]:
        out = []
        for x, y in pts:
            vx, vy = self.velocity(x, y)
            out.append((int(x + vx * delay), int(y + vy * delay)))
        return out

    def aim(self, spell, grp) -> tuple[tuple[int, int], int]:
        """往敵人前進的方向預判：落地時群體中心在哪。回傳 (落點, 預估打到幾隻)。"""
        cx, cy = np.mean([e[0] for e in grp]), np.mean([e[1] for e in grp])
        fut = self.predict(grp, self.spell_delay(spell, cx, cy))
        fut = self.predict(grp, self.spell_delay(spell, *np.mean(fut, axis=0)))   # 用預判位置再算一次飛行時間
        tx, ty = (int(v) for v in np.mean(fut, axis=0))
        n_in = sum(1 for e in fut if np.hypot(e[0] - tx, e[1] - ty) <= SPELL_R[spell])
        return (tx, ty), n_in

    def _check_spells(self, f, now):
        """法術落地那一刻看範圍內有沒有敵人；沒有＝空招 → 調整預判提前量或出手門檻。"""
        keep = []
        for c in self.spell_checks:
            r = SPELL_R[c["card"]]
            if now < c["impact"] - 0.5:
                keep.append(c)
                continue
            # 落地前 0.5 秒到落地後 0.1 秒內，只要範圍內出現過敵人就算打中（被打死的標記會消失，晚看會誤判空招）
            inside = [e for e in f.enemies if np.hypot(e[0] - c["x"], e[1] - c["y"]) <= r]
            c["best"] = max(c.get("best", 0), len(inside))
            if now < c["impact"] + 0.1:
                keep.append(c)
                continue
            rec = dict(t=round(self.elapsed(), 1), card=c["card"], x=c["x"], y=c["y"], expect=c["expect"],
                       hit=c["best"], miss=c["best"] == 0)
            tun = self.tuning[c["card"]]
            if inside:
                self.hit_streak[c["card"]] += 1
                if self.hit_streak[c["card"]] >= 3 and tun["min_group"] > DEFAULT_TUNING[c["card"]]["min_group"]:
                    tun["min_group"] -= 1                          # 連續打中：門檻放回來
                    self.hit_streak[c["card"]] = 0
            else:
                self.hit_streak[c["card"]] = 0
                near = [e for e in f.enemies if np.hypot(e[0] - c["x"], e[1] - c["y"]) <= r * 3]
                vx, vy = c["v"]
                sp = np.hypot(vx, vy)
                if near and sp > 10:
                    gx, gy = np.mean(near, axis=0)
                    along = ((gx - c["x"]) * vx + (gy - c["y"]) * vy) / sp      # 敵人跑到落點前面（正）或還沒到（負）
                    step = float(np.clip(along / sp, -0.4, 0.4)) * 0.5
                    tun["lead_adj"] = round(float(np.clip(tun["lead_adj"] + step, -0.8, 1.5)), 2)
                    rec["fix"] = f"提前量 {step:+.2f}s → {tun['lead_adj']:+.2f}s"
                elif near:
                    rec["fix"] = "敵人在旁邊但落點偏了（敵人沒在移動）"
                else:
                    tun["min_group"] = min(tun["min_group"] + 1, 5)
                    rec["fix"] = f"目標已被清掉或離開 → 出手門檻 {tun['min_group']} 隻"
                self.notes.append(f"⚠ 空招：{c['card']} @ ({c['x']},{c['y']})，{rec['fix']}")
            self.spell_log.append(rec)
        self.spell_checks = keep

    def _go(self, slot, card, x, y, why, now, expect: int = 0) -> Play:
        if card in SPELL_R and expect > 0:            # 只檢查瞄準部隊的法術（純打塔不算）
            grp = [e for e in (self.history[-1][1] if self.history else [])
                   if np.hypot(e[0] - x, e[1] - y) <= SPELL_R[card] * 2]
            v = np.mean([self.velocity(*e) for e in grp], axis=0) if grp else (0.0, 0.0)
            self.spell_checks.append(dict(card=card, x=int(x), y=int(y), expect=expect,
                                          impact=now + self.spell_delay(card, x, y), v=(float(v[0]), float(v[1]))))
        self.last_play = now
        self.recent.append((now, CARDS.get(card, {}).get("cost", 0)))
        if CARDS.get(card, {}).get("role") not in ("spell", "swarm_spell"):
            self.placed.append((now, int(x), int(y)))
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


def load_card_templates(path: Path) -> dict[str, np.ndarray]:
    """讀卡牌範本，一律回傳 RGB（和 Nemu.capture 一樣）。

    範本檔裡有 "_rgb" 標記才是 RGB；舊檔是從錄影（OpenCV 讀出來是 BGR）做的，沒有標記，要反轉通道。
    曾經因為混用 BGR 範本，把迷你皮卡認成巨人、火球認成迷你皮卡。
    """
    path = Path(path)
    if not path.exists():
        return {}
    z = np.load(path)
    rgb = "_rgb" in z.files
    return {k: (z[k] if rgb else z[k][..., ::-1]).copy() for k in z.files if not k.startswith("_")}


def save_card_templates(path: Path, templates: dict[str, np.ndarray]) -> None:
    """存 RGB 卡牌範本（加上 "_rgb" 標記）。"""
    np.savez(path, _rgb=np.array(1), **templates)


class ClashRunner:
    UI_TOL = 28.0

    def __init__(self, capture, touch, log=print, templates_dir: Path = TEMPLATE_DIR, sleep=time.sleep):
        self.capture, self.touch, self.log, self.sleep = capture, touch, log, sleep
        d = Path(templates_dir)
        self.vision = Vision(load_card_templates(d / CARD_TEMPLATES))
        ui = np.load(d / UI_TEMPLATES) if (d / UI_TEMPLATES).exists() else {}
        self.ui = {k: ui[k] for k in ui}
        self.tuning_path = d / TUNING_FILE
        tun = None
        if self.tuning_path.exists():
            try:
                tun = json.loads(self.tuning_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                tun = None
        self.strategy = Strategy(tuning=tun)

    def save_tuning(self):
        try:
            self.tuning_path.parent.mkdir(parents=True, exist_ok=True)
            self.tuning_path.write_text(json.dumps(self.strategy.tuning, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as e:
            self.log(f"法術參數存檔失敗：{e}")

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
        pending: list[dict] = []
        result = None
        out_since = None
        while time.monotonic() - t0 < max_s:
            img = self.capture()
            f = self.vision.frame(img)
            if f.bubble:
                self.touch.tap(540, 1500); self.sleep(0.6); continue
            if f.in_battle:
                seen_battle, out_since = True, None
                now = time.monotonic()
                # 確認上一張有沒有出成（聖水條約慢半拍）：不阻塞，下一輪再看
                for pv in [x for x in pending if x["rec"]["ok"] is None]:
                    if f.elixir <= pv["before"] - pv["cost"] * 0.5:
                        pv["rec"]["ok"] = True
                    elif now > pv["deadline"]:
                        pv["rec"]["ok"] = False
                        self.log(f"  ⚠ 沒出成（聖水沒扣）：{pv['rec']['card']} @ {pv['rec']['t']}s")
                p = st.decide(f)
                for msg in st.notes:
                    self.log(msg)
                st.notes.clear()
                if p:
                    self.touch.swipe(SLOTS[p.slot], CARD_Y, p.x, p.y, 180, hold_ms=150)
                    rec = dict(t=round(now - t0, 1), card=p.card, x=p.x, y=p.y, why=p.why, elixir=f.elixir, ok=None)
                    plays.append(rec)
                    pending.append(dict(rec=rec, before=f.elixir, cost=CARDS.get(p.card, {}).get("cost", 0),
                                        deadline=now + 1.4))
                    self.log(f"{p.why}：{p.card} → ({p.x},{p.y})  聖水 {f.elixir}")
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
        for p in plays:
            if p["ok"] is None:                   # 對戰結束前最後幾張：結束就算出成
                p["ok"] = True
        failed = sum(1 for p in plays if not p["ok"])
        spells = st.spell_log
        miss = sum(1 for x in spells if x["miss"])
        if spells:
            self.log(f"法術 {len(spells)} 發，空招 {miss} 發；目前參數 {json.dumps(st.tuning, ensure_ascii=False)}")
        self.save_tuning()
        return dict(result=result, seconds=round(time.monotonic() - t0), plays=plays, failed_plays=failed,
                    battle_seen=seen_battle, spells=spells, spell_misses=miss, tuning=st.tuning)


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
    ap.add_argument("--no-review", dest="review", action="store_false", help="打完不做錄影檢討")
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
    if results and a.record and a.review:          # 賽後錄影檢討：塔損、防守反應、推進效果
        from .review import review_folder
        try:
            review_folder(out, update_playbook=a.update_playbook, log=log)
        except Exception as e:                      # 檢討失敗不影響對戰結果
            log(f"錄影檢討失敗：{e}")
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
