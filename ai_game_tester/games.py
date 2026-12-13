"""受測遊戲設定。預設 Roblox；獨立工作室測自己的遊戲時，填自己 App 的套件名稱即可。

- package：Android 套件名稱
- launch_uri：可選，用深層連結直接進到某個關卡／體驗（{target} 會換成控制台填的目標）
- hints：給 Claude 測試代理的遊戲操作提示（越具體，探索越有效率）
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Game:
    id: str
    name: str
    package: str
    launch_uri: str = ""          # 例如 roblox://placeId={target}
    target_label: str = ""        # 控制台上「目標」欄位的說明
    hints: str = ""
    error_patterns: list[str] = field(default_factory=list)   # logcat 中代表遊戲錯誤的字串（不分大小寫）

    def uri_for(self, target: str) -> str | None:
        target = (target or "").strip()
        return self.launch_uri.format(target=target) if self.launch_uri and target else None


ROBLOX = Game(
    id="roblox",
    name="Roblox",
    package="com.roblox.client",
    launch_uri="roblox://placeId={target}",
    target_label="Place ID（體驗網址 roblox.com/games/<這串數字>/…）",
    hints=(
        "This is the Roblox Android client. Typical in-experience controls: a virtual thumbstick "
        "in the bottom-left (hold and drag to walk), a jump button in the bottom-right, the Roblox "
        "menu button (Roblox logo) in the top-left that opens Settings/Leave/Reset Character, chat "
        "and leaderboard buttons along the top. Experience-specific GUI (shops, inventories, "
        "quests, teleporters) is drawn by the game. Outside an experience, the Roblox app shows "
        "Home/Discover/Avatar/Chat tabs. Common Roblox failure screens: 'Disconnected' dialogs with "
        "an Error Code (e.g. 277, 279, 267), endless loading spinners, and blank grey worlds."
    ),
    error_patterns=["error code:", "disconnected", "lost connection", "kicked", "teleport failed"],
)


def custom(package: str, name: str = "", hints: str = "") -> Game:
    """自訂遊戲（獨立工作室自己的 APK）。"""
    return Game(id="custom", name=name or package, package=package, hints=hints,
                target_label="（自訂遊戲不需要）")


PRESETS = {g.id: g for g in (ROBLOX,)}
