"""隨機壓力測試（不需要 Claude）：大量隨機點擊、滑動、連點、搖桿移動、切背景、斷網。

權重偏向畫面邊緣與角落（多數手遊的按鈕在那裡），以及左下搖桿／右下跳躍區。
"""
from __future__ import annotations

import random

INTENSITY = {   # 每輪動作數
    "low": 3,
    "medium": 6,
    "high": 12,
}


def _point(w: int, h: int, rnd: random.Random) -> tuple[int, int]:
    r = rnd.random()
    if r < 0.35:   # 邊緣帶（上下左右 15%）
        side = rnd.choice("tblr")
        if side == "t":
            return rnd.randrange(w), rnd.randrange(int(h * 0.15))
        if side == "b":
            return rnd.randrange(w), rnd.randrange(int(h * 0.85), h)
        if side == "l":
            return rnd.randrange(int(w * 0.15)), rnd.randrange(h)
        return rnd.randrange(int(w * 0.85), w), rnd.randrange(h)
    if r < 0.5:    # 右下（跳躍／攻擊鍵常見位置）
        return rnd.randrange(int(w * 0.7), w), rnd.randrange(int(h * 0.6), h)
    return rnd.randrange(w), rnd.randrange(h)


def actions(w: int, h: int, intensity: str = "medium", rnd: random.Random | None = None,
            allow_disruptive: bool = True) -> list[dict]:
    rnd = rnd or random.Random()
    out = []
    for _ in range(INTENSITY.get(intensity, 6)):
        r = rnd.random()
        x, y = _point(w, h, rnd)
        a = {"type": "tap", "x": x, "y": y, "x2": 0, "y2": 0, "ms": 0, "count": 0, "text": ""}
        if r < 0.45:
            pass
        elif r < 0.6:
            x2, y2 = _point(w, h, rnd)
            a.update(type="swipe", x2=x2, y2=y2, ms=rnd.randint(80, 600))
        elif r < 0.72:   # 左下搖桿往隨機方向走
            cx, cy = int(w * 0.15), int(h * 0.75)
            a.update(type="hold_move", x=cx, y=cy, x2=cx + rnd.randint(-int(w * .1), int(w * .1)),
                     y2=cy + rnd.randint(-int(h * .1), int(h * .1)), ms=rnd.randint(800, 3000))
        elif r < 0.82:
            a.update(type="rapid_tap", count=rnd.randint(5, 30))
        elif r < 0.9:
            a.update(type="long_press", ms=rnd.randint(500, 2000))
        elif r < 0.95:
            a.update(type="double_tap")
        elif r < 0.975:
            a.update(type="back")
        elif allow_disruptive and r < 0.99:
            a.update(type="background_resume", ms=rnd.randint(1000, 6000))
        elif allow_disruptive:
            a.update(type="network_drop", ms=rnd.randint(2000, 8000))
        out.append(a)
    return out
