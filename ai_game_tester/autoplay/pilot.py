"""自動駕駛的決策與操作（本機高頻層）。

每一步：截圖 → 判讀 → 依優先順序決定一個行動：
  1. 結束／死亡處理      看不到小地圖超過 10 秒＝對戰結束；看不到自己血條＝陣亡
  2. 塔下警告            被敵方塔鎖定 → 記下這個位置並後退；之後沒有我方小兵掩護不再靠近
  3. 低血量撤退          附近有敵方英雄時門檻較高；很低時用治癒
  4. 回城                殘血而且附近沒有敵人
  5. 戰鬥                目標優先：射程內血量最低的敵方英雄 → 最近的敵人；
                         技能看按鈕亮度判斷冷卻；敵方英雄貼太近就邊退邊打（搖桿＋普攻同時按＝多指）
  6. 移動                沿選定路線的小地圖路徑點前進（指揮層也可以直接給方向）
另外隨時：看到金色「+」才升級技能、定期點建議裝備。

指揮層（Claude）透過 ctl.json 下指令：
  {"mode": "auto"|"push"|"hold"|"retreat"|"recall"|"stop", "lane": "bottom"|"mid"|"top",
   "dir": [dx, dy]（push 用）, "aggression": 0~1}
每一步的狀態寫到 state.json，指揮層讀它就不必每次截圖。
"""
from __future__ import annotations

import collections
import json
import math
import os
import statistics
import time
from pathlib import Path

from . import vision
from .layout import Layout

MODES = ("auto", "push", "hold", "retreat", "recall", "stop")


class Pilot:
    HZ = 8
    END_AFTER_S = 10.0          # 看不到對戰畫面這麼久＝對戰結束
    DEAD_AFTER_S = 4.0          # 自己的血條消失這麼久＝陣亡（復活至少要 8 秒，特效遮擋通常 1～2 秒）
    RECALL_S = 8.0
    TOWER_ZONE_R = 0.08         # 小地圖上，塔的危險半徑
    TOWER_ZONE_TTL = 240.0
    WAYPOINT_R = 0.09

    def __init__(self, lay: Layout, capture, touch, lane: str = "bottom",
                 ctl_path: str | Path | None = None, state_path: str | Path | None = None,
                 log=print, clock=time.time, sleep=time.sleep):
        self.lay, self.capture, self.touch = lay, capture, touch
        self.default_lane = lane
        self.ctl_path = Path(ctl_path) if ctl_path else None
        self.state_path = Path(state_path) if state_path else None
        self.log, self.clock, self.sleep = log, clock, sleep
        self.hp_hist: collections.deque[float] = collections.deque(maxlen=3)
        self.tower_zones: list[tuple[float, float, float]] = []   # (x, y, 時間)
        self.btn_max: dict[str, float] = {}
        self.cast_at: dict[str, float] = {}
        self.last: dict[str, float] = {}
        self.joy_busy_until = 0.0
        self.recalling_until = 0.0
        self.no_hud_since = 0.0
        self.dead = False
        self.ended = False
        self.last_pos: tuple[float, float] | None = None
        self.in_match = False
        self.hp_missing_since = 0.0
        self.match_started: float | None = None
        self.match_ended: float | None = None
        self.events: collections.deque[str] = collections.deque(maxlen=12)
        self.stats = {"deaths": 0, "tower_warnings": 0, "recalls": 0, "ults": 0}
        self.state: dict = {}

    # ---------- 指揮層 ----------

    def command(self) -> dict:
        cmd = {"mode": "auto", "lane": self.default_lane, "dir": None, "aggression": 0.5}
        if self.ctl_path and self.ctl_path.exists():
            try:
                cmd.update(json.loads(self.ctl_path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
        if cmd["mode"] not in MODES:
            cmd["mode"] = "auto"
        if cmd["lane"] not in self.lay.lanes:
            cmd["lane"] = self.default_lane
        return cmd

    def event(self, msg: str) -> None:
        self.events.append(f"{time.strftime('%H:%M:%S')} {msg}")
        self.log(msg)

    # ---------- 小工具 ----------

    def _every(self, key: str, seconds: float, now: float) -> bool:
        if now - self.last.get(key, -1e9) >= seconds:
            self.last[key] = now
            return True
        return False

    def _ready(self, img, name: str, now: float) -> bool:
        """技能可以放：距離上次施放至少 1.5 秒，而且按鈕沒有變暗（冷卻中會變暗）。"""
        if now - self.cast_at.get(name, -1e9) < 1.5:
            return False
        b = vision.brightness(img, self.lay, self.lay.skills[name])
        top = max(self.btn_max.get(name, 0.0) * 0.999, b)   # 慢慢衰減，適應場景亮度變化
        self.btn_max[name] = top
        return b >= top * 0.75

    def _cast(self, name: str, now: float, target=None) -> None:
        p = self._p
        bx, by = p(self.lay.skills[name])
        if name in self.lay.aimed and target is not None:
            hx, hy = p(self.lay.hero)
            dx, dy = target[0] - hx, target[1] - hy
            L = math.hypot(dx, dy) or 1.0
            k = self._d(150)
            self.touch.swipe(bx, by, bx + dx / L * k, by + dy / L * k, 200)
        else:
            self.touch.tap(bx, by)
        self.cast_at[name] = now
        if name == "ult":
            self.stats["ults"] += 1

    def _move(self, dx: float, dy: float, ms: int, now: float) -> None:
        if now < self.joy_busy_until:
            return
        L = math.hypot(dx, dy)
        if L < 1e-6:
            return
        jx, jy = self._p(self.lay.joystick)
        k = self._d(self.lay.joystick_radius)
        self.touch.swipe_async(jx, jy, jx + dx / L * k, jy + dy / L * k, ms)
        self.joy_busy_until = now + ms / 1000

    def _lane_target(self, lane: str, pos) -> tuple[int, tuple[float, float]]:
        pts = self.lay.lanes[lane]
        i = min(range(len(pts)), key=lambda k: math.dist(pos, pts[k]))
        if math.dist(pos, pts[i]) < self.WAYPOINT_R and i < len(pts) - 1:
            i += 1
        return i, pts[i]

    def _home_dir(self, lane: str, pos, cmd) -> tuple[float, float]:
        if pos is not None:
            pts = self.lay.lanes[lane]
            i, _ = self._lane_target(lane, pos)
            back = pts[max(0, i - 1)]
            if math.dist(pos, back) < 0.03:
                back = pts[0]
            return back[0] - pos[0], back[1] - pos[1]
        if cmd.get("dir"):
            return -cmd["dir"][0], -cmd["dir"][1]
        return -1.0, 1.0                     # 我方主堡在左下

    def _near_tower(self, pos, now: float) -> bool:
        self.tower_zones = [z for z in self.tower_zones if now - z[2] < self.TOWER_ZONE_TTL]
        return pos is not None and any(math.dist(pos, z[:2]) < self.TOWER_ZONE_R for z in self.tower_zones)

    # ---------- 一步 ----------

    def step(self) -> dict:
        now = self.clock()
        img = self.capture()
        self._p, _, self._d = self.lay.scaler((img.shape[1], img.shape[0]))
        cmd = self.command()
        st = {"t": round(now, 2), "mode": cmd["mode"], "lane": cmd["lane"]}
        if cmd["mode"] == "stop":
            self.ended = True
            return self._publish({**st, "phase": "stopped"})

        if not vision.hud_present(img, self.lay):
            if not self.in_match:                 # 還在選英雄／載入：等對戰開始
                return self._publish({**st, "phase": "waiting"})
            self.no_hud_since = self.no_hud_since or now
            if now - self.no_hud_since > self.END_AFTER_S and not self.ended:
                self.ended = True
                self.match_ended = self.no_hud_since
                self.event("看不到對戰畫面超過 10 秒：對戰結束")
            return self._publish({**st, "phase": "ended" if self.ended else "no_hud"})
        self.no_hud_since = 0.0
        if not self.in_match:
            self.in_match = True
            self.match_started = now
            self.event("對戰開始")
        seen = vision.minimap_pos(img, self.lay)
        if seen is not None:
            self.last_pos = seen
        pos = seen or self.last_pos              # 綠圈偶爾被擋住：沿用最後位置

        raw = vision.own_hp(img, self.lay)
        if raw is None:
            # 血條偶爾被技能特效擋住一兩格：連續消失超過 DEAD_AFTER_S 才算陣亡
            self.hp_missing_since = self.hp_missing_since or now
            if not self.dead and now - self.hp_missing_since < self.DEAD_AFTER_S:
                return self._publish({**st, "phase": "alive", "action": "hp_hidden"})
            if not self.dead:
                self.dead = True
                self.stats["deaths"] += 1
                self.hp_hist.clear()
                self.recalling_until = 0.0
                self.last_pos = None
                self.event("陣亡")
            return self._publish({**st, "phase": "dead"})
        self.hp_missing_since = 0.0
        if self.dead:
            self.dead = False
            self.event("復活")
        self.hp_hist.append(raw)
        hp = statistics.median(self.hp_hist)

        hx, hy = self._p(self.lay.hero)
        unit_off = self._d(80)               # 血條在單位頭上，單位本體在下方
        enemies = [(math.hypot(b.x - hx, b.y + unit_off - hy), b) for b in vision.find_bars(img, self.lay, "red")]
        allies = [b for b in vision.find_bars(img, self.lay, "ally")
                  if math.hypot(b.x - hx, b.y + unit_off - hy) < self._d(900)]
        rng = self._d(self.lay.attack_range)
        in_range = sorted((e for e in enemies if e[0] < rng), key=lambda e: e[0])
        heroes = sorted((e for e in enemies if e[1].hero and e[0] < rng * 1.1), key=lambda e: e[1].w)
        warn = vision.tower_warning(img, self.lay)
        st.update(phase="alive", hp=round(hp, 2), pos=None if pos is None else [round(pos[0], 3), round(pos[1], 3)],
                  enemies=len(enemies), in_range=len(in_range), heroes=len(heroes), allies=len(allies),
                  tower_warning=warn)

        # 隨時：升級技能、買裝備
        if self._every("lvl", 0.8, now):
            for pt in self.lay.level_up.values():
                if vision.plus_visible(img, self.lay, pt):
                    self.touch.tap(*self._p(pt))
        if self._every("buy", 4.0, now):
            for pt in self.lay.buy:
                self.touch.tap(*self._p(pt))

        lane, mode = cmd["lane"], cmd["mode"]
        aggr = min(1.0, max(0.0, float(cmd.get("aggression", 0.5))))
        home = self._home_dir(lane, pos, cmd)

        # 回城中：沒被打斷就等它完成
        if now < self.recalling_until:
            if in_range:
                self.recalling_until = 0.0
                self.event("回城被打斷：附近出現敵人")
            else:
                return self._publish({**st, "action": "recalling"})

        # 1. 塔下警告
        if warn:
            if self._every("warnlog", 3.0, now):
                self.stats["tower_warnings"] += 1
                self.event("被敵方塔鎖定，後退並記下位置")
            if pos is not None:
                self.tower_zones.append((pos[0], pos[1], now))
            self.joy_busy_until = 0.0
            self._move(*home, 1400, now)
            return self._publish({**st, "action": "tower_retreat"})

        # 2. 低血量撤退
        low = (0.6 if heroes else 0.4) - (aggr - 0.5) * 0.2
        if mode == "retreat" or (hp < low and in_range):
            if hp < 0.25 and in_range and self._every("heal", 60.0, now):
                self.touch.tap(*self._p(self.lay.heal))
                self.event(f"血量 {hp:.0%}：治癒")
            self._move(*home, 800, now)
            return self._publish({**st, "action": "retreat"})

        # 3. 回城
        if mode == "recall" or (hp < 0.45 - (aggr - 0.5) * 0.2 and not in_range):
            if self._every("recall", 12.0, now):
                self.touch.tap(*self._p(self.lay.recall))
                self.recalling_until = now + self.RECALL_S
                self.stats["recalls"] += 1
                self.event(f"血量 {hp:.0%}，附近沒有敵人：回城")
            return self._publish({**st, "action": "recall"})

        # 4. 戰鬥
        if in_range and (mode != "hold" or in_range[0][0] < rng * 0.7):
            tgt = (heroes or in_range)[0]
            tb = tgt[1]
            tpos = (tb.x, tb.y + unit_off)
            if heroes and self._ready(img, "ult", now):
                self._cast("ult", now, tpos)
            if self._ready(img, "s1", now):
                self._cast("s1", now)
            if self._ready(img, "s2", now):
                self._cast("s2", now, tpos)
            if heroes and tgt[0] < self._d(350):          # 射手：敵方英雄貼太近就邊退邊打
                self._move(hx - tpos[0], hy - tpos[1], 350, now)
            ax, ay = self._p(self.lay.attack)
            for _ in range(3):
                self.touch.tap(ax, ay, 40)
            return self._publish({**st, "action": "fight", "target": "hero" if heroes else "unit"})

        # 5. 移動
        if mode == "hold":
            return self._publish({**st, "action": "hold"})
        if mode == "push" and cmd.get("dir"):
            self._move(cmd["dir"][0], cmd["dir"][1], 600, now)
            return self._publish({**st, "action": "push"})
        if pos is None:                                 # 還不知道位置：往敵方主堡（右上）走
            self._move(1.0, -1.0, 500, now)
            return self._publish({**st, "action": "advance_blind"})
        wp, target = self._lane_target(lane, pos)
        st["waypoint"] = wp
        if self._near_tower(pos, now) and len(allies) < 2:
            self._move(*home, 400, now)                 # 塔附近又沒有小兵掩護：等兵線
            return self._publish({**st, "action": "wait_for_minions"})
        self._move(target[0] - pos[0], target[1] - pos[1], 600, now)
        return self._publish({**st, "action": "advance"})

    def _publish(self, st: dict) -> dict:
        st["events"] = list(self.events)[-5:]
        st["stats"] = dict(self.stats)
        self.state = st
        if self.state_path and self._every("state", 0.5, st.get("t", 0)):
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.state_path)
        return st

    def run(self, max_seconds: float | None = None) -> dict:
        t0 = self.clock()
        while not self.ended:
            t = self.clock()
            try:
                self.step()
            except Exception as e:   # noqa: BLE001 — 單一步失敗不中止整場
                self.event(f"這一步出錯：{e}")
            if max_seconds and self.clock() - t0 > max_seconds:
                break
            self.sleep(max(0.0, 1 / self.HZ - (self.clock() - t)))
        return self.stats
