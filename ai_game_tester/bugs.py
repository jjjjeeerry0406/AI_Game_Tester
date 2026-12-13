"""Bug 紀錄：去重、截圖、log 片段、當下效能數據，存成 bugs.json。"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

SEVERITIES = ["critical", "major", "minor", "info"]
SEVERITY_ZH = {"critical": "嚴重", "major": "重大", "minor": "輕微", "info": "資訊"}
CATEGORIES = ["crash", "freeze", "performance", "memory", "network", "visual", "ui", "gameplay",
              "audio", "other"]
CATEGORY_ZH = {"crash": "閃退", "freeze": "凍結/無回應", "performance": "效能", "memory": "記憶體",
               "network": "網路", "visual": "畫面", "ui": "介面", "gameplay": "遊戲邏輯",
               "audio": "音效", "other": "其他"}


@dataclass
class Bug:
    id: str
    first_seen: float
    last_seen: float
    instance: str
    profile: str
    severity: str
    category: str
    title: str
    description: str
    repro_steps: list[str] = field(default_factory=list)
    source: str = "auto"            # auto（自動偵測）/ ai（Claude 判斷）
    screenshot: str = ""            # 相對於該次測試資料夾
    log_file: str = ""
    metrics: dict = field(default_factory=dict)
    occurrences: int = 1


def _signature(category: str, title: str) -> str:
    t = re.sub(r"\d+", "#", title.lower())
    t = re.sub(r"[^\w#]+", " ", t).strip()
    return f"{category}:{t[:80]}"


signature = _signature   # 知識庫用同一套簽章跨測試、跨規格比對同一個問題


class BugStore:
    def __init__(self, folder: Path, instance: str, profile: str):
        self.folder = Path(folder)
        self.instance, self.profile = instance, profile
        (self.folder / "bugs").mkdir(parents=True, exist_ok=True)
        self.bugs: dict[str, Bug] = {}
        self.lock = threading.Lock()

    def add(self, *, category: str, title: str, description: str, severity: str = "major",
            repro_steps=None, source: str = "auto", screenshot_png: bytes | None = None,
            log_lines: list[str] | None = None, metrics: dict | None = None) -> tuple[Bug, bool]:
        """新增或累加次數。回傳 (bug, 是否為新 bug)。"""
        category = category if category in CATEGORIES else "other"
        severity = severity if severity in SEVERITIES else "major"
        sig = _signature(category, title)
        now = time.time()
        with self.lock:
            bug = self.bugs.get(sig)
            if bug:
                bug.occurrences += 1
                bug.last_seen = now
                if SEVERITIES.index(severity) < SEVERITIES.index(bug.severity):
                    bug.severity = severity
                self._save()
                return bug, False
            bid = f"BUG-{len(self.bugs) + 1:03d}"
            bug = Bug(bid, now, now, self.instance, self.profile, severity, category, title.strip()[:200],
                      description.strip(), list(repro_steps or []), source, metrics=metrics or {})
            if screenshot_png:
                p = self.folder / "bugs" / f"{bid}.png"
                p.write_bytes(screenshot_png)
                bug.screenshot = str(p.relative_to(self.folder)).replace("\\", "/")
            if log_lines:
                p = self.folder / "bugs" / f"{bid}.log"
                p.write_text("\n".join(log_lines), encoding="utf-8")
                bug.log_file = str(p.relative_to(self.folder)).replace("\\", "/")
            self.bugs[sig] = bug
            self._save()
            return bug, True

    def list(self) -> list[Bug]:
        with self.lock:
            return sorted(self.bugs.values(), key=lambda b: (SEVERITIES.index(b.severity), b.first_seen))

    def _save(self):
        data = [asdict(b) for b in sorted(self.bugs.values(), key=lambda b: b.id)]
        tmp = self.folder / "bugs.json.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.folder / "bugs.json")


def load_all(results_dir: Path) -> list[dict]:
    """讀取所有測試的 bug（控制台 Bug 分頁用）。每筆多一個 _dir 欄位指向該次測試資料夾。"""
    out = []
    for f in sorted(Path(results_dir).glob("*/*/bugs.json")):
        try:
            for b in json.loads(f.read_text(encoding="utf-8")):
                b["_dir"] = str(f.parent)
                b["_run"] = f.parent.parent.name
                out.append(b)
        except (OSError, ValueError):
            continue
    return out
