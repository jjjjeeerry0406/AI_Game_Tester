"""Claude 測試代理：看截圖 → 決定下一批操作 → 回報看到的 bug。

每一步是一次 Messages API 呼叫（由程式控制迴圈），輸出用 JSON Schema 結構化，
所以一定能解析成動作清單；同一份系統提示每步都一樣，可以被快取。
"""
from __future__ import annotations

import base64
import io
import json
import time

from PIL import Image

from .config import DEFAULT_EFFORT, DEFAULT_MODEL, SCREENSHOT_LONG_SIDE
from .games import Game
from .knowledge import NOTE_KINDS

ACTION_TYPES = ["tap", "double_tap", "long_press", "swipe", "hold_move", "rapid_tap", "text", "back",
                "home", "wait", "relaunch", "background_resume", "network_drop"]
STATES = ["loading", "menu", "in_game", "dialog", "error", "frozen", "black", "outside_game", "other"]
ASSIGNMENT_RESULTS = ["in_progress", "done", "unreachable", "reproduced", "not_reproduced"]

SCHEMA = {
    "type": "object",
    "properties": {
        "screen": {"type": "string", "description": "One-line description of what is on screen."},
        "state": {"type": "string", "enum": STATES},
        "feature": {"type": "string", "description": "Short name of the game feature being tested now."},
        "plan": {"type": "string", "description": "What these actions test and why (one or two sentences)."},
        "actions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ACTION_TYPES},
                    "x": {"type": "integer"}, "y": {"type": "integer"},
                    "x2": {"type": "integer"}, "y2": {"type": "integer"},
                    "ms": {"type": "integer"}, "count": {"type": "integer"},
                    "text": {"type": "string"},
                },
                "required": ["type", "x", "y", "x2", "y2", "ms", "count", "text"],
                "additionalProperties": False,
            },
        },
        "bugs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "severity": {"type": "string", "enum": ["critical", "major", "minor", "info"]},
                    "category": {"type": "string", "enum": ["crash", "freeze", "performance", "memory",
                                                            "network", "visual", "ui", "gameplay",
                                                            "audio", "other"]},
                    "description": {"type": "string"},
                    "repro_steps": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["title", "severity", "category", "description", "repro_steps"],
                "additionalProperties": False,
            },
        },
        "features_seen": {"type": "array", "items": {"type": "string"},
                          "description": "Features/buttons/menus visible now that are not yet in the coverage list."},
        "learned": {
            "type": "array",
            "description": "New or corrected knowledge worth keeping for future sessions (often empty).",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": NOTE_KINDS},
                    "name": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["kind", "name", "text"],
                "additionalProperties": False,
            },
        },
        "assignment_result": {"type": "string", "enum": ASSIGNMENT_RESULTS,
                              "description": "Status of your current assignment after this step."},
    },
    "required": ["screen", "state", "feature", "plan", "actions", "bugs", "features_seen", "learned",
                 "assignment_result"],
    "additionalProperties": False,
}

SYSTEM = """You are an autonomous QA tester driving a mobile game on an Android emulator. A developer \
runs you to find bugs and performance problems before release. Every step you get a screenshot plus \
context, and you answer with the next batch of input actions and any bugs you can see.

# Goals, in priority order
1. Coverage: find and exercise every feature: every button, menu, tab, dialog, shop page, settings \
toggle, movement and interaction in the world. Keep the coverage list in mind and prefer features that \
have been tested least. When everything visible has been covered, look for hidden or deeper features \
(scroll lists, open sub-menus, walk to new areas).
2. Stress: after a feature works normally once, abuse it: tap buttons rapidly (rapid_tap), open and \
close menus quickly, tap two things at once in quick succession, move while opening UI, spam jump, \
drag outside bounds, enter long or odd text into text fields, go to background and back \
(background_resume), drop the network for a few seconds (network_drop) while something is loading or \
saving, and relaunch the game (relaunch) mid-action to test recovery and save data.
3. Report bugs precisely.

# Learning the game
You are not starting from zero: the context includes a knowledge base written by you and other tester \
instances in earlier steps and sessions (controls, screens, how to reach each feature, tips). Trust it, \
but correct it when the game shows otherwise. Whenever you work out something reusable, add it to \
"learned" so the next session plays better:
- control: how an input works (e.g. "joystick": "drag from (90,620) in the bottom-left; jump is bottom-right").
- screen: what a screen is and how to leave it (e.g. "shop": "opened by the cart icon top-right; X closes it").
- feature_path: the exact route to a feature (the name must match the feature name you use in "feature").
- tip: anything that saves time or avoids traps (e.g. "tutorial must be finished before the map unlocks").
Use short stable names; re-using a name replaces the old note. Leave "learned" empty when nothing new.

# Assignments (several emulators test this game at the same time)
The context gives you an assignment so the instances split the work:
- feature: test this feature (normal use first, then stress it). Set assignment_result to "done" when it \
is well covered, "unreachable" if you cannot find or open it, otherwise "in_progress".
- verify: another instance with a different device profile found a bug. Follow its reproduction steps on \
this device and set assignment_result to "reproduced" (also report the bug with the exact same title) or \
"not_reproduced" once you have tried properly. This tells the developer whether the bug happens on every \
phone or only on some.
If you have no assignment, explore freely and prefer features with the lowest coverage. Always use \
"in_progress" while still working on it.

# What counts as a bug (report it in "bugs")
- Crashes, error dialogs, disconnects, endless loading, soft-locks (no way to continue), unresponsive buttons.
- Visual: missing or pink/black textures, flicker, z-fighting, objects through walls, wrong scaling, \
UI cut off by the screen edge or notch area, overlapping or clipped text, unreadable text at this resolution.
- UI/logic: a button doing the wrong thing, state not updating (counters, currency, inventory), \
inconsistent numbers, a menu that cannot be closed, input going through a dialog to the world behind it.
- Performance you can see: stutter, very low frame rate, long freezes (also use the metrics given).
Write the title so the same bug always gets the same title. Give concrete reproduction steps based on the \
action history. Do not re-report bugs already in the known-bugs list. Do not report normal loading screens \
that finish within a reasonable time, or your own mis-taps.

# Actions
Coordinates are pixels in the screenshot you are given (origin top-left), never outside it.
- tap(x,y), double_tap(x,y), long_press(x,y,ms)
- swipe(x,y -> x2,y2, ms): scroll lists or drag. hold_move(x,y -> x2,y2, ms): press and hold a \
virtual joystick for ms (1000-4000) to walk; it runs in the background, so the next action happens \
while walking (for example jump while moving).
- rapid_tap(x,y,count): count taps as fast as possible (stress, count 5-50).
- text(text): type into the focused text field. back, home.
- wait(ms): up to 10000, use while something loads.
- relaunch: force-stop and restart the game. background_resume(ms): go home, wait ms, come back.
- network_drop(ms): disconnect the network for ms (2000-15000), then restore it automatically.
Unused fields: 0 for numbers, "" for text. Send 1-6 actions per step; batch several when you are \
confident, a single one when the screen is unfamiliar.

# Rules
- Never buy anything with real money or premium currency (Robux, gems bought with money), never \
open payment pages, never change account, privacy or password settings, never log out.
- When typing into chat that other real players can see, use only neutral test text like "test 123". \
Never harass, spam or report other players.
- If the game shows a login or account screen you cannot pass, say so in "plan" and use wait.
- If the game left the target experience (state outside_game), go back into it or use relaunch.
- Keep "screen" and "plan" short. Answer in the language of the developer's focus instructions if given, \
otherwise English for plan/screen and Traditional Chinese (繁體中文) for bug titles, descriptions and steps."""


def prepare_image(png: bytes, long_side: int = SCREENSHOT_LONG_SIDE) -> tuple[str, float, tuple[int, int]]:
    """縮圖 → (base64 JPEG, 換算倍率, 縮圖尺寸)。Claude 給的座標 × 倍率 = 實際螢幕座標。"""
    im = Image.open(io.BytesIO(png)).convert("RGB")
    w, h = im.size
    scale = max(w, h) / long_side if max(w, h) > long_side else 1.0
    if scale > 1:
        im = im.resize((round(w / scale), round(h / scale)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    return base64.standard_b64encode(buf.getvalue()).decode(), scale, im.size


class ClaudeTester:
    # 每百萬 token 價格（美元），只用來在控制台顯示估計花費
    PRICES = {"claude-opus-5-5": (4, 20), "claude-sonnet-5-5": (2, 10), "claude-haiku-5-5": (0.1, 0.5),
              "claude-fable-5-2": (8, 40)}

    def __init__(self, game: Game, model: str = DEFAULT_MODEL, effort: str = DEFAULT_EFFORT,
                 focus: str = "", log=print):
        import anthropic
        self.anthropic = anthropic
        self.client = anthropic.Anthropic()
        self.game, self.model, self.effort, self.focus, self.log = game, model, effort, focus, log
        self.system = SYSTEM + "\n\n# Game\n" + (game.hints or f"Package {game.package}.")
        if focus.strip():
            self.system += "\n\n# Developer's focus instructions\n" + focus.strip()
        self.usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "calls": 0}
        self.disabled_reason = ""
        self.use_fallbacks = True

    def cost_usd(self) -> float:
        pin, pout = self.PRICES.get(self.model, (4, 20))
        u = self.usage
        return (u["input"] * pin + u["cache_write"] * pin * 1.25 + u["cache_read"] * pin * 0.1
                + u["output"] * pout) / 1e6

    def _create(self, content: list):
        kw = dict(
            model=self.model,
            max_tokens=16000,
            system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": content}],
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": SCHEMA}},
        )
        if self.use_fallbacks:   # 拒答時由伺服器自動改用合適的備援模型
            return self.client.beta.messages.create(**kw, betas=["server-side-fallback-2026-07-01"],
                                                    fallbacks="default")
        return self.client.messages.create(**kw)

    def decide(self, png: bytes, context: str) -> tuple[dict | None, float]:
        """回傳 (決策 dict 或 None, 座標倍率)。None 表示這一步沒有拿到決策（由呼叫端改用隨機壓測）。"""
        b64, scale, (w, h) = prepare_image(png)
        content = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
            {"type": "text", "text": f"Screenshot size: {w}x{h} px.\n\n{context}"},
        ]
        a = self.anthropic
        try:
            resp = self._create(content)
        except a.BadRequestError as e:
            if not self.use_fallbacks:
                self.log(f"Claude 請求錯誤：{e.message}")
                return None, scale
            # 伺服器端備援（拒答時自動改用其他模型）若與此請求不相容，關掉後重試一次
            self.use_fallbacks = False
            self.log(f"關閉伺服器端備援後重試（{e.message}）")
            return self.decide(png, context)
        except a.AuthenticationError:
            self.disabled_reason = "沒有可用的 Claude 憑證（執行 `ant auth login` 或設定 ANTHROPIC_API_KEY）"
            return None, scale
        except a.PermissionDeniedError as e:
            self.disabled_reason = f"Claude API 權限不足：{e.message}"
            return None, scale
        except a.RateLimitError:
            self.log("Claude 速率限制，這一步改用隨機壓測")
            time.sleep(5)
            return None, scale
        except a.APIStatusError as e:
            self.log(f"Claude API 錯誤 {e.status_code}：{e.message}")
            return None, scale
        except a.APIConnectionError:
            self.log("連不到 Claude API，這一步改用隨機壓測")
            return None, scale
        except TypeError as e:   # 沒有任何憑證時 SDK 在送出前就會丟 TypeError
            self.disabled_reason = f"沒有可用的 Claude 憑證（{e}）"
            return None, scale

        u = resp.usage
        self.usage["calls"] += 1
        self.usage["input"] += u.input_tokens or 0
        self.usage["output"] += u.output_tokens or 0
        self.usage["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
        self.usage["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0

        if resp.stop_reason == "refusal":
            self.log("Claude 拒絕了這一步，改用隨機壓測")
            return None, scale
        if resp.stop_reason == "max_tokens":
            self.log("Claude 回應被截斷，略過這一步")
            return None, scale
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            data = json.loads(text)
        except ValueError:
            self.log("Claude 回應不是有效 JSON，略過這一步")
            return None, scale
        if not isinstance(data, dict) or not isinstance(data.get("actions"), list):
            return None, scale
        data["actions"] = [x for x in data["actions"] if isinstance(x, dict) and x.get("type") in ACTION_TYPES][:6]
        data["learned"] = [x for x in data.get("learned") or [] if isinstance(x, dict)][:10]
        if data.get("assignment_result") not in ASSIGNMENT_RESULTS:
            data["assignment_result"] = "in_progress"
        return data, scale
