"""純畫面判讀：輸入 RGB numpy 陣列 (高, 寬, 3)，輸出數值。不碰裝置。"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .layout import Layout


@dataclass
class Bar:
    x: int          # 血條中心
    y: int
    w: int          # 長度（像素）
    hero: bool      # 夠長的算英雄


def _channels(img: np.ndarray):
    a = img.astype(np.int16)
    return a[..., 0], a[..., 1], a[..., 2]


def own_hp(img: np.ndarray, lay: Layout) -> float | None:
    """自己的血量比例（0~1）；看不到血條（死亡、結算畫面）回傳 None。
    血條每一格之間有幾個像素的間隔，所以允許 7 像素以內的缺口。"""
    p, r, d = lay.scaler((img.shape[1], img.shape[0]))
    x1, y1, x2, y2 = r(lay.own_bar)
    R, G, B = _channels(img[y1:y2, x1:x2])
    green = (G > 170) & (R < 140) & (B < 120) & (G - R > 60)
    cols = green.sum(axis=0) >= 2
    left = p((lay.own_bar_left, 0))[0] - x1
    lo, hi = max(0, left - d(30)), max(0, left + d(30))
    if not cols[lo:hi].any():
        return None
    start = lo + int(np.argmax(cols[lo:hi]))
    end, gap = start, 0
    for k in range(start + 1, len(cols)):
        if cols[k]:
            end, gap = k, 0
        else:
            gap += 1
            if gap > d(7):
                break
    return min(1.0, (end - start + 1) / d(lay.own_bar_full))


def _mask_hud(m: np.ndarray, lay: Layout) -> np.ndarray:
    _, r, _ = lay.scaler((m.shape[1], m.shape[0]))
    for rect in lay.hud:
        x1, y1, x2, y2 = r(rect)
        m[y1:y2, x1:x2] = False
    return m


def find_bars(img: np.ndarray, lay: Layout, color: str = "red", min_w: int = 30) -> list[Bar]:
    """找敵方（color="red"）或我方（color="ally"：藍色英雄、綠色小兵）血條。細長的才算；厚的同色方塊（物件、特效）不算。"""
    _, r, d = lay.scaler((img.shape[1], img.shape[0]))
    R, G, B = _channels(img)
    if color == "red":
        m = (R > 170) & (G < 80) & (B < 80)
    else:   # 我方：隊友英雄是藍色、我方小兵是綠色；自己的血條（綠）與魔力條（藍）不算
        m = ((B > 170) & (R < 100) & (B - R > 100)) | ((G > 170) & (R < 150) & (B < 120) & (G - R > 60))
        x1, y1, x2, y2 = r(lay.own_bar)
        m[max(0, y1 - d(10)):y2 + d(15), x1:x2] = False
    m = _mask_hud(m, lay)
    min_w, thick = d(min_w), d(14)
    used = np.zeros_like(m)
    out: list[Bar] = []
    for y in np.where(m.sum(axis=1) >= min_w)[0]:
        xs = np.where(m[y] & ~used[y])[0]
        if len(xs) < min_w:
            continue
        for seg in np.split(xs, np.where(np.diff(xs) > 3)[0] + 1):
            if len(seg) < min_w:
                continue
            x0, x1 = int(seg[0]), int(seg[-1])
            used[max(0, y - d(10)):y + d(10), x0:x1 + 1] = True
            mid = slice(x0 + (x1 - x0) // 4, x1 - (x1 - x0) // 4 + 1)
            if m[min(y + thick, m.shape[0] - 1), mid].mean() > 0.5:
                used[y:y + d(80), x0:x1 + 1] = True
                continue
            if not _has_dark_frame(img, int(y), x0, x1, d(15)):
                continue                      # 真正的血條上下都有黑色外框；場景裡的色塊沒有
            w = x1 - x0 + 1
            out.append(Bar((x0 + x1) // 2, int(y), w, w >= d(lay.hero_bar_min)))
    return _merge(out, d(15))


def _has_dark_frame(img: np.ndarray, y: int, x0: int, x1: int, win: int, dark: int = 60) -> bool:
    cols = np.linspace(x0, x1, 5).astype(int)[1:-1]
    lum = img[:, cols].mean(axis=2)
    above = lum[max(0, y - win):y]
    below = lum[y + 1:y + 1 + win]
    if not len(above) or not len(below):
        return False
    return float(np.median(above.min(axis=0))) < dark and float(np.median(below.min(axis=0))) < dark


def _merge(bars: list[Bar], dy: int) -> list[Bar]:
    """同一條血條（粗的英雄血條）可能在相鄰幾列各被抓到一次：合併成最長的那條。"""
    out: list[Bar] = []
    for b in sorted(bars, key=lambda b: -b.w):
        if any(abs(b.y - o.y) <= dy and abs(b.x - o.x) <= o.w // 2 + b.w // 2 for o in out):
            continue
        out.append(b)
    return out


def tower_warning(img: np.ndarray, lay: Layout) -> bool:
    """被敵方塔鎖定：英雄頭上出現紅色警告三角形（高、窄的紅色區塊）。"""
    _, r, d = lay.scaler((img.shape[1], img.shape[0]))
    x1, y1, x2, y2 = r(lay.warning)
    R, G, B = _channels(img[y1:y2, x1:x2])
    m = (R > 200) & (G < 140) & (B < 110) & (R - G > 110)
    rows = int((m.sum(axis=1) >= 3).sum())
    cols = np.where(m.sum(axis=0) >= 2)[0]
    width = int(cols[-1] - cols[0] + 1) if len(cols) else 0
    return rows >= d(18) and 0 < width <= d(80) and int(m.sum()) > d(120)


def minimap_pos(img: np.ndarray, lay: Layout) -> tuple[float, float] | None:
    """自己的英雄在小地圖上的位置（0~1）：自己的圖示外圈是亮綠色。找綠色最密集的地方。
    看不到（陣亡、不在對戰畫面）回傳 None。"""
    _, r, d = lay.scaler((img.shape[1], img.shape[0]))
    x1, y1, x2, y2 = r(lay.minimap)
    m = d(25)                                  # 圖示在地圖邊緣時會超出地圖範圍一點
    sx1, sy1 = max(0, x1 - m), max(0, y1 - m)
    sub = img[sy1:y2 + m, sx1:x2 + m]
    R, G, B = _channels(sub)
    green = ((G > 170) & (R < 150) & (B < 120) & (G - R > 50)).astype(np.int32)
    win = max(3, d(40))
    ii = np.pad(green.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    if ii.shape[0] <= win or ii.shape[1] <= win:
        return None
    box = ii[win:, win:] - ii[:-win, win:] - ii[win:, :-win] + ii[:-win, :-win]
    by, bx = np.unravel_index(int(np.argmax(box)), box.shape)
    area = (img.shape[1] / lay.base[0]) ** 2
    if box[by, bx] < 120 * area:
        return None
    ys, xs = np.nonzero(green[by:by + win, bx:bx + win])
    cx, cy = sx1 + bx + xs.mean(), sy1 + by + ys.mean()
    return (min(1.0, max(0.0, (cx - x1) / (x2 - x1))), min(1.0, max(0.0, (cy - y1) / (y2 - y1))))


def plus_visible(img: np.ndarray, lay: Layout, pt) -> bool:
    """升級用的「+」是否出現在這個位置（淡金／奶油色，約 RGB 230,210,165）。"""
    p, _, d = lay.scaler((img.shape[1], img.shape[0]))
    x, y = p(pt)
    k = d(30)
    R, G, B = _channels(img[max(0, y - k):y + k, max(0, x - k):x + k])
    cream = (R > 200) & (G > 170) & (B > 100) & (B < 215) & (R - B > 25)
    area = (img.shape[1] / lay.base[0]) ** 2
    return int(cream.sum()) > 150 * area


def brightness(img: np.ndarray, lay: Layout, pt, radius: int = 40) -> float:
    """按鈕中心區域的平均亮度；冷卻中的技能鍵會變暗。"""
    p, _, d = lay.scaler((img.shape[1], img.shape[0]))
    x, y = p(pt)
    k = d(radius)
    return float(img[max(0, y - k):y + k, max(0, x - k):x + k].mean())


def hud_present(img: np.ndarray, lay: Layout) -> bool:
    """對戰畫面：小地圖上同時有紅色（敵方）和藍色（我方）的塔圖示。結算、大廳畫面沒有。
    陣亡時看不到自己的綠圈，但小地圖還在，所以不會被當成對戰結束。"""
    _, r, _ = lay.scaler((img.shape[1], img.shape[0]))
    x1, y1, x2, y2 = r(lay.minimap)
    R, G, B = _channels(img[y1:y2, x1:x2])
    area = (img.shape[1] / lay.base[0]) ** 2
    red = int(((R > 180) & (G < 90) & (B < 90)).sum())
    blue = int(((B > 180) & (R < 120) & (G > 100)).sum())
    return red > 150 * area and blue > 150 * area
