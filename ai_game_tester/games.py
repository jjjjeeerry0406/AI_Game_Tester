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
    default_focus: str = ""       # 沒填測試重點時給 Claude 的預設任務（例如「只玩訓練營、練好一隻角色」）
    allow_disruptive: bool = True  # False：不切背景／斷網／重開（例如需要連線、會被判定斷線的遊戲）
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


AOV = Game(
    id="aov",
    name="傳說對決 Arena of Valor",
    package="com.garena.game.kgtw",
    target_label="（不需要）",
    allow_disruptive=False,   # 對戰中斷線／切背景會被判定掛機，也會打斷練習
    hints=(
        "This is Arena of Valor (傳說對決, Garena Taiwan), a 5v5 MOBA. Typical battle controls in landscape: "
        "a virtual movement joystick in the bottom-left (use hold_move to walk); the large basic-attack "
        "button in the bottom-right, with skill 1, skill 2 and the ultimate (skill 3) in an arc around it. "
        "Tap a skill to cast it at the nearest target, or swipe from the skill button toward a direction to "
        "aim it. Recall (回城) and Heal / the summoner spell are small buttons near the bottom centre-right. "
        "The minimap is top-left (tap it to look, it does not move the hero). Gold and the recommended item "
        "to buy appear on the left; tapping the recommended item buys it with in-match gold (free, allowed). "
        "Skills are levelled up with the small + icons that appear next to them. Your hero is the one "
        "standing above the blue health bar with your name; enemies have red bars, minions are small. "
        "Basics: stay behind your own minions, last-hit enemy minions for gold, never stand under the enemy "
        "tower without your minions in front of it, retreat and recall when health is low, take objectives "
        "(towers) when the enemy is dead or away. The lobby is in Traditional Chinese: 對戰 = battle, "
        "訓練營 = training camp, 英雄 = heroes, 確認 = confirm, 開始 = start, 返回 = back."
    ),
    default_focus=(
        "目標：學會玩好一隻英雄，只在「訓練營」裡練習（教學關卡、單人練習、與電腦對戰都可以）。\n"
        "嚴格限制：\n"
        "- 只能進訓練營。絕對不要進入排位、一般對戰、任何會配到真人玩家的模式，也不要接受組隊或邀請。\n"
        "- 不要購買或儲值任何東西（鑽石、點券、商城、轉蛋、禮包、通行證都不行），不要聊天，不要改帳號設定，不要登出。\n"
        "  對戰中用金幣買裝備可以。\n"
        "- 遇到登入畫面、驗證碼或要求綁定帳號時停下來等待，在 plan 說明需要使用者處理。\n"
        "練習方式：\n"
        "- 先完成訓練營的新手教學。之後選一隻可以免費使用、操作簡單的英雄（優先選射手，例如瓦爾赫；"
        "沒有就選教學提供的英雄），之後都用同一隻練。\n"
        "- 把學到的東西寫進 learned：操作位置（control）、各技能的用途與連招、出裝順序、什麼時候撤退或回城（tip）、"
        "訓練營的路徑（feature_path）。每場結束後在 tip 寫下這場的表現與下一場要改進的地方。\n"
        "- 戰鬥中每一步可以送多個動作，例如 hold_move 走位的同時點普攻、放技能，不要每步只送一個動作。\n"
        "- 一樣要回報遇到的 bug（閃退、卡住、畫面錯誤）。"
    ),
    error_patterns=[],
)


def custom(package: str, name: str = "", hints: str = "") -> Game:
    """自訂遊戲（獨立工作室自己的 APK）。"""
    return Game(id="custom", name=name or package, package=package, hints=hints,
                target_label="（自訂遊戲不需要）")


PRESETS = {g.id: g for g in (ROBLOX, AOV)}
