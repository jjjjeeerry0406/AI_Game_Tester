"""把 MuMu 視窗嵌入 tkinter Frame（沿用 air_jerry_pikmin/android_vpn/embed.py）。


原理：Win32 SetParent 把外部視窗變成我們 Frame 的子視窗，並拿掉標題列/邊框；
還原時把父視窗、樣式、位置都改回去，外部程式不受影響（關掉控制器不會關掉模擬器）。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

user32 = ctypes.WinDLL("user32", use_last_error=True)

GWL_STYLE = -16
WS_CHILD = 0x40000000
WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_SYSMENU = 0x00080000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_VISIBLE = 0x10000000
SWP_NOZORDER = 0x0004
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
SW_RESTORE = 9
SW_SHOW = 5

user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetParent.restype = wintypes.HWND
user32.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
user32.GetParent.restype = wintypes.HWND
user32.GetParent.argtypes = [wintypes.HWND]
user32.IsWindow.argtypes = [wintypes.HWND]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]


@dataclass
class Embedded:
    hwnd: int
    old_parent: int
    old_style: int
    old_rect: tuple[int, int, int, int]


def is_window(hwnd: int) -> bool:
    return bool(hwnd) and bool(user32.IsWindow(hwnd))


def has_foreign_parent(hwnd: int) -> bool:
    """視窗是否已被嵌入到別的視窗裡（MuMu 原生視窗是最上層，沒有父視窗）。"""
    return is_window(hwnd) and bool(user32.GetParent(hwnd))


def embed(hwnd: int, parent: int) -> Embedded:
    """把 hwnd 放進 parent（tk Frame 的 winfo_id()）。失敗丟 OSError。"""
    if not is_window(hwnd):
        raise OSError(f"視窗 {hwnd:#x} 不存在")
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    style = user32.GetWindowLongPtrW(hwnd, GWL_STYLE)
    info = Embedded(hwnd, user32.GetParent(hwnd) or 0, style, (r.left, r.top, r.right, r.bottom))
    user32.ShowWindow(hwnd, SW_RESTORE)   # 最小化/最大化中的視窗先還原
    new = (style | WS_CHILD | WS_VISIBLE) & ~(WS_POPUP | WS_CAPTION | WS_THICKFRAME | WS_SYSMENU
                                            | WS_MINIMIZEBOX | WS_MAXIMIZEBOX)
    user32.SetWindowLongPtrW(hwnd, GWL_STYLE, new)
    ctypes.set_last_error(0)
    if not user32.SetParent(hwnd, parent) and ctypes.get_last_error():
        user32.SetWindowLongPtrW(hwnd, GWL_STYLE, style)
        raise ctypes.WinError(ctypes.get_last_error())
    return info


def fit(hwnd: int, width: int, height: int, x: int = 0, y: int = 0) -> None:
    user32.SetWindowPos(hwnd, None, x, y, max(1, width), max(1, height),
                        SWP_NOZORDER | SWP_FRAMECHANGED | SWP_SHOWWINDOW)


def release(info: Embedded) -> None:
    """還原成原本的獨立視窗。"""
    if not is_window(info.hwnd):
        return
    user32.SetParent(info.hwnd, info.old_parent or None)
    user32.SetWindowLongPtrW(info.hwnd, GWL_STYLE, info.old_style)
    left, top, right, bottom = info.old_rect
    user32.SetWindowPos(info.hwnd, None, left, top, right - left, bottom - top,
                        SWP_NOZORDER | SWP_FRAMECHANGED | SWP_SHOWWINDOW)
    user32.ShowWindow(info.hwnd, SW_SHOW)
