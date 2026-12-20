"""共用設定：路徑、常數。可用環境變數覆寫。"""
from __future__ import annotations

import os
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
CACHE_DIR = PROJECT_DIR / "cache"
RESULTS_DIR = Path(os.environ.get("AGT_RESULTS") or PROJECT_DIR / "results")
APK_DIR = CACHE_DIR / "apks"
STATE_FILE = CACHE_DIR / "state.json"      # 哪些 MuMu 實例歸測試台管理、套用了哪個規格

# Claude 測試代理
DEFAULT_MODEL = os.environ.get("AGT_MODEL", "claude-opus-5-5")
DEFAULT_EFFORT = os.environ.get("AGT_EFFORT", "medium")
SCREENSHOT_LONG_SIDE = 1024   # 截圖縮到長邊 1024 再送給 Claude（座標再換算回去）

# 自動判定 bug 的門檻
LOW_FPS = 20            # 平均 FPS 低於這個值持續 LOW_FPS_SECONDS 秒 → 效能問題
LOW_FPS_SECONDS = 15
FREEZE_SECONDS = 8      # 遊戲在前景、但這麼久沒有新畫格 → 畫面凍結
HIGH_CPU = 90           # 遊戲行程 CPU%（以全部核心為 100%）持續偏高
MEM_GROWTH_MB = 400     # 開場 2 分鐘之後，記憶體比基準多長這麼多 → 疑似記憶體洩漏
BLACK_SCREEN_SECONDS = 12
# 畫面對操作沒反應：連續 N 次操作畫面不變，而且持續這麼久（操作很快時，避免幾秒內就誤判）
FREEZE_SAME_SCREENS = 5
FREEZE_SECONDS = 15


def ensure_dirs() -> None:
    for d in (CACHE_DIR, RESULTS_DIR, APK_DIR):
        d.mkdir(parents=True, exist_ok=True)
