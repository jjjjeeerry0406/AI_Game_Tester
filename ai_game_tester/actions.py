"""執行操作（Claude 與隨機壓測共用）。座標一律是實際螢幕座標。"""
from __future__ import annotations

import time

from .device import Device


def _clamp(v, lo, hi):
    return max(lo, min(int(v), hi))


def execute(dev: Device, action: dict, screen: tuple[int, int], pkg: str, relaunch) -> str:
    """執行一個動作，回傳給紀錄用的簡短描述。relaunch()：重開遊戲的函式。"""
    w, h = screen
    t = action.get("type")
    x, y = _clamp(action.get("x", 0), 0, w - 1), _clamp(action.get("y", 0), 0, h - 1)
    x2, y2 = _clamp(action.get("x2", 0), 0, w - 1), _clamp(action.get("y2", 0), 0, h - 1)
    ms = int(action.get("ms") or 0)
    count = int(action.get("count") or 0)

    if t == "tap":
        dev.tap(x, y)
        return f"tap({x},{y})"
    if t == "double_tap":
        dev.shell(f"input tap {x} {y}; input tap {x} {y}")
        return f"double_tap({x},{y})"
    if t == "long_press":
        ms = _clamp(ms or 800, 300, 5000)
        dev.long_press(x, y, ms)
        return f"long_press({x},{y},{ms}ms)"
    if t == "swipe":
        ms = _clamp(ms or 300, 50, 3000)
        dev.swipe(x, y, x2, y2, ms)
        return f"swipe({x},{y}->{x2},{y2},{ms}ms)"
    if t == "hold_move":
        ms = _clamp(ms or 2000, 300, 6000)
        dev.swipe(x, y, x2, y2, ms, background=True)
        time.sleep(0.15)
        return f"hold_move({x},{y}->{x2},{y2},{ms}ms)"
    if t == "rapid_tap":
        count = _clamp(count or 10, 2, 100)
        dev.rapid_tap(x, y, count)
        return f"rapid_tap({x},{y}×{count})"
    if t == "text":
        txt = str(action.get("text") or "test 123")[:200]
        dev.text(txt)
        return f"text({txt!r})"
    if t == "back":
        dev.key("KEYCODE_BACK")
        return "back"
    if t == "home":
        dev.key("KEYCODE_HOME")
        return "home"
    if t == "wait":
        ms = _clamp(ms or 2000, 200, 10000)
        time.sleep(ms / 1000)
        return f"wait({ms}ms)"
    if t == "relaunch":
        relaunch()
        return "relaunch"
    if t == "background_resume":
        ms = _clamp(ms or 3000, 500, 30000)
        dev.key("KEYCODE_HOME")
        time.sleep(ms / 1000)
        dev.launch_app(pkg)
        return f"background_resume({ms}ms)"
    if t == "network_drop":
        ms = _clamp(ms or 5000, 1000, 20000)
        from .profiles import network_drop
        network_drop(dev, ms)
        return f"network_drop({ms}ms)"
    return f"unknown({t})"
