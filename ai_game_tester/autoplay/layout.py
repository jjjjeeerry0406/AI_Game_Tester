"""遊戲畫面配置。座標以「基準解析度」的像素寫，執行時依實際畫面等比換算。"""
from __future__ import annotations

from dataclasses import dataclass, field

Point = tuple[int, int]
Rect = tuple[int, int, int, int]       # x1, y1, x2, y2


@dataclass(frozen=True)
class Layout:
    name: str
    base: tuple[int, int]                     # 基準解析度（寬, 高），下面的座標都以它為準
    joystick: Point
    joystick_radius: int
    attack: Point
    skills: dict[str, Point]                  # 技能鍵：名稱 → 位置
    aimed: tuple[str, ...]                    # 需要往目標拖曳瞄準的技能
    level_up: dict[str, Point]                # 升級時出現金色「+」的位置
    recall: Point
    restore: Point
    heal: Point
    buy: tuple[Point, ...]                    # 建議裝備（點一下直接購買）
    hero: Point                               # 英雄在畫面上的位置（鏡頭跟著英雄）
    own_bar: Rect                             # 自己血條的搜尋範圍
    own_bar_left: int                         # 血條左端（從這裡開始數綠色）
    own_bar_full: int                         # 滿血時綠色的長度
    warning: Rect                             # 被塔鎖定時，英雄頭上的警告三角形範圍
    minimap: Rect
    hud: tuple[Rect, ...]                     # 判讀敵我血條時忽略的 HUD 區域
    hero_bar_min: int                         # 血條寬度超過這個值算英雄（小兵比較短）
    attack_range: int                         # 射程（像素，從英雄位置算）
    lanes: dict[str, tuple[tuple[float, float], ...]] = field(default_factory=dict)  # 小地圖路徑點（0~1）

    def scaler(self, size: tuple[int, int]):
        """回傳把基準座標換成實際座標的函式。size = (寬, 高)。"""
        sx, sy = size[0] / self.base[0], size[1] / self.base[1]

        def p(pt: Point) -> Point:
            return round(pt[0] * sx), round(pt[1] * sy)

        def r(rect: Rect) -> Rect:
            return round(rect[0] * sx), round(rect[1] * sy), round(rect[2] * sx), round(rect[3] * sy)

        def d(v: float) -> int:
            return round(v * sx)

        return p, r, d


# 傳說對決（橫向 20:9，基準 2400x1080；2026-12-17 在 MuMu 中階規格校準）
AOV = Layout(
    name="aov",
    base=(2400, 1080),
    joystick=(429, 811),
    joystick_radius=120,
    attack=(2000, 900),
    skills={"s1": (1664, 940), "s2": (1786, 736), "ult": (1990, 630)},
    aimed=("s2", "ult"),
    level_up={"ult": (1890, 516), "s2": (1696, 626), "s1": (1568, 842)},
    recall=(1140, 940),
    restore=(1300, 940),
    heal=(1466, 940),
    buy=((326, 410), (326, 530)),
    hero=(1200, 590),
    own_bar=(1100, 395, 1340, 435),
    own_bar_left=1133,
    own_bar_full=182,
    warning=(1140, 290, 1260, 380),
    minimap=(122, 0, 469, 347),
    hud=((0, 0, 480, 380), (480, 0, 820, 95), (1400, 0, 2400, 140), (2180, 120, 2400, 600),
         (1000, 640, 2400, 1080), (130, 360, 400, 600), (0, 900, 1000, 1080)),
    hero_bar_min=120,
    attack_range=820,
    lanes={
        # 我方主堡在小地圖左下，敵方在右上
        "bottom": ((0.08, 0.92), (0.50, 0.93), (0.93, 0.92), (0.93, 0.50), (0.93, 0.08)),
        "mid": ((0.08, 0.92), (0.30, 0.70), (0.50, 0.50), (0.70, 0.30), (0.93, 0.08)),
        "top": ((0.08, 0.92), (0.07, 0.50), (0.08, 0.07), (0.50, 0.07), (0.93, 0.08)),
    },
)

LAYOUTS = {AOV.name: AOV}
