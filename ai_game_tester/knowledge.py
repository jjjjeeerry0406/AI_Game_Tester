"""遊戲知識庫：讓 AI 越玩越熟，並讓多台模擬器分工合作。

每款遊戲（套件名稱＋目標，例如某個 Roblox Place ID）一份，存在 cache/knowledge/<key>/：
- knowledge.json：程式讀寫用
- knowledge.md：給人看的版本（每次儲存時重新產生，手動修改不會被讀回）

內容：
- notes      ：AI 學到的操作方式、畫面、功能入口、小技巧（「學會怎麼玩」）
- features   ：功能清單，每個功能在哪些規格上測過幾次（覆蓋率）
- bugs       ：跨測試、跨規格累積的問題，以及重現驗證結果
- runs       ：每次測試的效能摘要（和上次比較＝回歸測試）

同一次測試工作階段的所有 TestRun 共用同一個 GameKnowledge 物件（執行緒安全），
任務認領（claim）與待驗證佇列只存在記憶體中，結束後不保留。
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from . import config
from .bugs import SEVERITIES, signature

NOTE_KINDS = ["control", "screen", "feature_path", "tip"]
NOTE_KIND_ZH = {"control": "操作方式", "screen": "畫面", "feature_path": "功能入口", "tip": "技巧與注意事項"}
MAX_NOTES_PER_KIND = 40
FEATURE_STEPS = 8          # 一個功能任務最多花幾步 Claude，之後換下一個
VERIFY_STEPS = 6           # 一個重現任務最多花幾步
CLAIM_TTL = 300            # 認領超過幾秒沒更新就視為放棄（例如該台當掉）

# 重現結果分類
SCOPE_ZH = {
    "all": "所有規格都會發生（遊戲本身的問題）",
    "spec": "只在部分規格發生（效能／相容性問題）",
    "single": "只在一種規格觀察到，尚未驗證",
    "unreproduced": "其他規格重現不出來（偶發或與規格有關，待觀察）",
}

# 回歸門檻：和上次同規格的測試相比
REGRESSION_RULES = [
    # (指標, 說明, 方向, 相對門檻)  方向 -1：變小是退步；+1：變大是退步
    ("fps_avg", "平均 FPS", -1, 0.10),
    ("fps_1pct_low", "1% Low FPS", -1, 0.20),
    ("mem_peak_mb", "記憶體峰值", +1, 0.15),
    ("cpu_app_avg", "遊戲 CPU", +1, 0.20),
    ("jank_total", "卡頓畫格", +1, 0.50),
]


def knowledge_key(package: str, target: str = "") -> str:
    key = package + (f"_{target}" if target else "")
    return re.sub(r"[^\w.\-]+", "_", key)[:120]


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip())[:80]


class GameKnowledge:
    def __init__(self, package: str, target: str = "", game_name: str = "", folder: Path | None = None):
        self.package, self.target, self.game_name = package, target, game_name or package
        self.folder = Path(folder) if folder else config.CACHE_DIR / "knowledge" / knowledge_key(package, target)
        self.lock = threading.RLock()
        self.data = self._load()
        # 只在這次工作階段有效
        self.claims: dict[str, dict] = {}          # instance → {"kind","name","since","steps","sig"}
        self.verify_queue: list[dict] = []         # 待其他規格重現的問題
        self.session_profiles: dict[str, str] = {}  # instance → profile id
        self._dirty_at = 0.0

    # ---------- 讀寫 ----------

    def _load(self) -> dict:
        empty = {"version": 1, "package": self.package, "target": self.target, "game": self.game_name,
                 "notes": {k: [] for k in NOTE_KINDS}, "features": {}, "bugs": {}, "runs": []}
        try:
            d = json.loads((self.folder / "knowledge.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return empty
        for k, v in empty.items():
            d.setdefault(k, v)
        for k in NOTE_KINDS:
            d["notes"].setdefault(k, [])
        return d

    def save(self):
        with self.lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            self.data["updated"] = time.time()
            tmp = self.folder / "knowledge.json.tmp"
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.folder / "knowledge.json")
            (self.folder / "knowledge.md").write_text(self.to_markdown(), encoding="utf-8")
            self._dirty_at = 0.0

    def _touch(self):
        """標記有變更；最多每 20 秒寫一次檔，避免每一步都寫。"""
        now = time.time()
        if not self._dirty_at:
            self._dirty_at = now
        if now - self._dirty_at > 20:
            self.save()

    # ---------- 工作階段 ----------

    def join(self, instance: str, profile_id: str | None):
        with self.lock:
            self.session_profiles[instance] = profile_id or "default"

    def leave(self, instance: str):
        with self.lock:
            self.claims.pop(instance, None)
            self.save()

    # ---------- 學習 ----------

    def learn(self, notes: list[dict], instance: str = ""):
        """AI 這一步學到的東西：[{kind, name, text}]。同名的筆記以新內容取代。"""
        with self.lock:
            for n in notes or []:
                kind, name, text = n.get("kind"), _norm(n.get("name", "")), (n.get("text") or "").strip()[:300]
                if kind not in NOTE_KINDS or not name or not text:
                    continue
                lst = self.data["notes"][kind]
                for x in lst:
                    if x["name"].lower() == name.lower():
                        x.update(text=text, updated=time.time(), by=instance)
                        break
                else:
                    lst.append({"name": name, "text": text, "updated": time.time(), "by": instance})
                if len(lst) > MAX_NOTES_PER_KIND:   # 保留最近更新的
                    lst.sort(key=lambda x: x["updated"], reverse=True)
                    del lst[MAX_NOTES_PER_KIND:]
                if kind == "feature_path":          # 知道怎麼進去的功能也加進功能清單
                    self._feature(name)["how_to_reach"] = text
            self._touch()

    def _feature(self, name: str) -> dict:
        return self.data["features"].setdefault(
            name, {"tested": {}, "total": 0, "first_seen": time.time(), "last_tested": 0, "how_to_reach": ""})

    def record_step(self, instance: str, feature: str, features_seen: list[str]):
        with self.lock:
            prof = self.session_profiles.get(instance, "default")
            feat = _norm(feature)
            if feat:
                f = self._feature(feat)
                f["tested"][prof] = f["tested"].get(prof, 0) + 1
                f["total"] += 1
                f["last_tested"] = time.time()
            for x in features_seen or []:
                if _norm(x):
                    self._feature(_norm(x))
            c = self.claims.get(instance)
            if c:
                c["steps"] += 1
                c["since"] = time.time()
            self._touch()

    # ---------- 分工 ----------

    def assignment(self, instance: str) -> dict | None:
        """目前任務；沒有或已用完步數就認領新的。回傳 {"kind": feature|verify, "name", ...}。"""
        with self.lock:
            c = self.claims.get(instance)
            limit = VERIFY_STEPS if c and c["kind"] == "verify" else FEATURE_STEPS
            if c and c["steps"] >= limit:
                if c["kind"] == "verify":       # 步數用完仍無結論 → 不算重現也不算失敗
                    self._verify_result(instance, c, "inconclusive")
                self.claims.pop(instance, None)
                c = None
            if not c:
                c = self._claim(instance)
            return dict(c) if c else None

    def finish_assignment(self, instance: str, result: str):
        """AI 回報任務結果：done / unreachable / reproduced / not_reproduced。"""
        with self.lock:
            c = self.claims.pop(instance, None)
            if not c:
                return
            if c["kind"] == "verify" and result in ("reproduced", "not_reproduced"):
                self._verify_result(instance, c, result)
            elif c["kind"] == "verify":
                self._verify_result(instance, c, "inconclusive")
            elif result == "unreachable":
                f = self._feature(c["name"])
                f["unreachable"] = f.get("unreachable", 0) + 1
            self._touch()

    def _claim(self, instance: str) -> dict | None:
        now = time.time()
        for k in [k for k, v in self.claims.items() if now - v["since"] > CLAIM_TTL]:
            self.claims.pop(k)
        prof = self.session_profiles.get(instance, "default")
        # 1) 先處理別台、別規格發現而這個規格還沒試過的重現任務
        for v in self.verify_queue:
            if v["origin_profile"] != prof and prof not in v["tried"] and not v.get("taken_by"):
                v["taken_by"] = instance
                c = {"kind": "verify", "name": v["title"], "sig": v["sig"], "steps": 0, "since": now,
                     "repro_steps": v["repro_steps"], "origin": f"{v['origin']}（{v['origin_profile']}）"}
                self.claims[instance] = c
                return c
        # 2) 認領這個規格測最少、且沒被別台認領的功能
        taken = {v["name"] for k, v in self.claims.items() if k != instance and v["kind"] == "feature"}
        cands = [(n, f) for n, f in self.data["features"].items()
                 if n not in taken and f.get("unreachable", 0) < 3]
        if not cands:
            return None
        n, _ = min(cands, key=lambda kv: (kv[1]["tested"].get(prof, 0), kv[1]["total"], kv[1]["first_seen"]))
        c = {"kind": "feature", "name": n, "steps": 0, "since": now,
             "how_to_reach": self.data["features"][n].get("how_to_reach", "")}
        self.claims[instance] = c
        return c

    # ---------- 問題與重現 ----------

    def record_bug(self, instance: str, bug, can_verify: bool) -> bool:
        """記錄一個問題出現在這台的規格上。回傳是否為知識庫裡的新問題。
        can_verify：重現步驟裡有 Claude 的操作（隨機點擊無法照著重現）。"""
        with self.lock:
            prof = self.session_profiles.get(instance, "default")
            sig = signature(bug.category, bug.title)
            b = self.data["bugs"].get(sig)
            new = b is None
            if new:
                b = self.data["bugs"][sig] = {
                    "title": bug.title, "category": bug.category, "severity": bug.severity,
                    "first_seen": time.time(), "seen_on": {}, "verify": {}, "repro_steps": bug.repro_steps[:8],
                    "description": bug.description[:500]}
            elif SEVERITIES.index(bug.severity) < SEVERITIES.index(b["severity"]):
                b["severity"] = bug.severity
            b["last_seen"] = time.time()
            b["seen_on"][prof] = b["seen_on"].get(prof, 0) + 1
            # 正在重現這個問題的那台自己也偵測到 → 算重現成功
            c = self.claims.get(instance)
            if c and c["kind"] == "verify" and c["sig"] == sig:
                self._verify_result(instance, c, "reproduced")
                self.claims.pop(instance, None)
            # 第一次在這次工作階段出現、且有其他規格的模擬器 → 排入重現佇列
            others = {p for i, p in self.session_profiles.items() if i != instance and p != prof}
            if can_verify and others and not any(v["sig"] == sig for v in self.verify_queue):
                self.verify_queue.append({"sig": sig, "title": bug.title, "repro_steps": bug.repro_steps[:8],
                                          "origin": instance, "origin_profile": prof, "tried": [prof]})
            self._touch()
            return new

    def _verify_result(self, instance: str, c: dict, result: str):
        prof = self.session_profiles.get(instance, "default")
        b = self.data["bugs"].get(c["sig"])
        if b is not None:
            b["verify"].setdefault(prof, []).append({"result": result, "time": time.time(), "by": instance})
        for v in self.verify_queue:
            if v["sig"] == c["sig"]:
                v["tried"].append(prof)
                v.pop("taken_by", None)

    def scope(self, sig: str) -> str:
        """問題的影響範圍：all / spec / single / unreproduced（見 SCOPE_ZH）。"""
        with self.lock:
            b = self.data["bugs"].get(sig)
            if not b:
                return "single"
            seen = set(b["seen_on"]) | {p for p, rs in b["verify"].items()
                                        if any(r["result"] == "reproduced" for r in rs)}
            failed = {p for p, rs in b["verify"].items()
                      if p not in seen and any(r["result"] == "not_reproduced" for r in rs)}
            tested = set(self.session_profiles.values()) | seen | failed
            if len(seen) >= 2 and not failed and seen >= tested:
                return "all"
            if len(seen) >= 2 or (seen and failed):
                return "spec" if len(seen) >= 2 else "unreproduced"
            return "single"

    # ---------- 回歸比較 ----------

    def add_run(self, instance: str, run_id: str, profile_id: str | None, metrics: dict, bugs: int) -> dict:
        """記錄這次的效能摘要，回傳和上次同規格測試的比較：{"previous": run_id, "changes": [...]}。"""
        with self.lock:
            prof = profile_id or "default"
            prev = next((r for r in reversed(self.data["runs"])
                         if r["profile"] == prof and r["run"] != run_id), None)
            self.data["runs"].append({"run": run_id, "instance": instance, "profile": prof, "time": time.time(),
                                      "metrics": {k: metrics.get(k) for k, *_ in REGRESSION_RULES}, "bugs": bugs})
            self.data["runs"] = self.data["runs"][-200:]
            self._touch()
            return compare_runs(prev, metrics) if prev else {}

    # ---------- 給 Claude 的摘要 ----------

    def prompt_context(self, instance: str, max_items: int = 40) -> str:
        with self.lock:
            prof = self.session_profiles.get(instance, "default")
            out = []
            notes = self.data["notes"]
            if any(notes.values()):
                out.append("What you (and other tester instances) have learned about this game so far:")
                for k in NOTE_KINDS:
                    for x in sorted(notes[k], key=lambda x: -x["updated"])[:max_items // 2]:
                        out.append(f"- [{k}] {x['name']}: {x['text']}")
            else:
                out.append("Knowledge base is empty: this is the first session on this game. Learn the "
                           "controls and screens and record them in \"learned\".")
            feats = sorted(self.data["features"].items(), key=lambda kv: (kv[1]["tested"].get(prof, 0), -kv[1]["total"]))
            if feats:
                out.append("")
                out.append(f"Feature coverage (tested on this device profile / on all profiles):")
                for n, f in feats[:max_items]:
                    flag = " (could not reach it before)" if f.get("unreachable") else ""
                    out.append(f"- {n}: {f['tested'].get(prof, 0)} / {f['total']}{flag}")
                if len(feats) > max_items:
                    out.append(f"- …and {len(feats) - max_items} more, all tested more often")
            others = [f"{i} is on {c['kind']} '{c['name']}'" for i, c in self.claims.items() if i != instance]
            if others:
                out.append("")
                out.append("Other tester instances right now: " + "; ".join(others) + ". Do not duplicate their work.")
            bugs = sorted(self.data["bugs"].values(), key=lambda b: (SEVERITIES.index(b["severity"]), -b["first_seen"]))
            out.append("")
            out.append("Known bugs from all instances and earlier sessions (do not re-report; reuse the exact "
                       "title if you see one again):")
            out.extend([f"- {b['title']}" for b in bugs[:max_items]] or ["(none)"])
            return "\n".join(out)

    # ---------- 匯出 ----------

    def to_markdown(self) -> str:
        d = self.data
        lines = [f"# 遊戲知識庫：{d.get('game') or self.package}", "",
                 f"套件 `{self.package}`" + (f"，目標 `{self.target}`" if self.target else ""),
                 f"更新時間：{time.strftime('%Y-%m-%d %H:%M', time.localtime(d.get('updated', time.time())))}", "",
                 "> 這份檔案由 AI Game Tester 自動產生，手動修改不會被讀回。", ""]
        for k in NOTE_KINDS:
            if d["notes"][k]:
                lines += [f"## {NOTE_KIND_ZH[k]}", ""]
                lines += [f"- **{x['name']}**：{x['text']}" for x in d["notes"][k]]
                lines.append("")
        if d["features"]:
            lines += ["## 功能覆蓋率", "", "| 功能 | 總測試步數 | 各規格 | 怎麼進去 |", "|---|---:|---|---|"]
            for n, f in sorted(d["features"].items(), key=lambda kv: -kv[1]["total"]):
                per = "、".join(f"{p} {c}" for p, c in f["tested"].items()) or "尚未測試"
                lines.append(f"| {n} | {f['total']} | {per} | {f.get('how_to_reach', '')} |")
            lines.append("")
        if d["bugs"]:
            lines += ["## 已知問題", "", "| 問題 | 嚴重度 | 出現的規格 | 重現驗證 | 判斷 |", "|---|---|---|---|---|"]
            for sig, b in d["bugs"].items():
                seen = "、".join(f"{p}×{c}" for p, c in b["seen_on"].items())
                ver = "、".join(f"{p}：{'/'.join(r['result'] for r in rs)}" for p, rs in b["verify"].items()) or "–"
                lines.append(f"| {b['title']} | {b['severity']} | {seen} | {ver} | {SCOPE_ZH[self.scope(sig)]} |")
            lines.append("")
        if d["runs"]:
            lines += ["## 歷次測試", "", "| 時間 | 規格 | 平均 FPS | 1% Low | 記憶體峰值 | 問題數 |", "|---|---|---:|---:|---:|---:|"]
            for r in d["runs"][-30:]:
                m = r["metrics"]
                lines.append(f"| {time.strftime('%m-%d %H:%M', time.localtime(r['time']))} | {r['profile']} | "
                             f"{m.get('fps_avg', '–')} | {m.get('fps_1pct_low', '–')} | {m.get('mem_peak_mb', '–')} | {r['bugs']} |")
        return "\n".join(lines) + "\n"


def compare_runs(prev: dict, metrics: dict) -> dict:
    """和上次同規格的測試比較，列出變差超過門檻的指標。"""
    changes = []
    pm = prev.get("metrics", {})
    for key, label, direction, thr in REGRESSION_RULES:
        a, b = pm.get(key), metrics.get(key)
        if not a or b is None:
            continue
        rel = (b - a) / abs(a)
        changes.append({"key": key, "label": label, "before": a, "after": b, "change": round(rel * 100, 1),
                        "regressed": rel * direction > thr})
    return {"previous": prev.get("run"), "previous_time": prev.get("time"), "changes": changes,
            "regressed": [c["label"] for c in changes if c["regressed"]]}
