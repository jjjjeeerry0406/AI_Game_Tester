"""MuMu Player 控制：透過官方命令列 MuMuManager.exe（沿用 air_jerry_pikmin 的做法）。

- 每台實例用編號 0、1、2…，adb 位址 127.0.0.1:<adb_port>。
- 規格（CPU／記憶體／解析度／GPU／FPS 上限／機型）用 `setting` 改，重開實例後生效。
- 完全隔離：測試台只看得到、只會操作「自己建立的實例」——名稱以 AGT- 開頭，
  而且記錄在 cache/state.json 裡，兩者都符合才算。同一套 MuMu 上的其他實例
  （例如你平常玩遊戲用的）不會被列出、不會被 adb 連線、不會被改設定或重開，也沒有辦法把它們加進來。
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path

from .config import STATE_FILE, ensure_dirs

PREFIX = "mumu-"
NAME_PREFIX = "AGT-"     # 測試台建立的實例一律用這個名稱開頭

_CANDIDATES = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Netease/MuMuPlayer/nx_main/MuMuManager.exe",
    Path(r"D:\Netease\MuMuPlayer\nx_main\MuMuManager.exe"),
    Path(r"D:\MuMu\nx_main\MuMuManager.exe"),
]
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_state_lock = threading.Lock()


def manager() -> Path | None:
    env = os.environ.get("MUMU_MANAGER")
    if env and Path(env).exists():
        return Path(env)
    for p in _CANDIDATES:
        if p.exists():
            return p
    try:  # 從解除安裝資訊找安裝位置
        import winreg
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for sub in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
                try:
                    with winreg.OpenKey(root, sub) as k:
                        for i in range(winreg.QueryInfoKey(k)[0]):
                            with winreg.OpenKey(k, winreg.EnumKey(k, i)) as app:
                                try:
                                    if "MuMu" not in winreg.QueryValueEx(app, "DisplayName")[0]:
                                        continue
                                    loc = winreg.QueryValueEx(app, "InstallLocation")[0]
                                except OSError:
                                    continue
                                p = Path(loc) / "nx_main/MuMuManager.exe"
                                if p.exists():
                                    return p
                except OSError:
                    pass
    except ImportError:
        pass
    return None


def available() -> bool:
    return manager() is not None


def adb_path() -> str:
    """優先用 MuMu 內附的 adb（版本與模擬器相符），其次 PATH 上的 adb。"""
    env = os.environ.get("AGT_ADB")
    if env and Path(env).exists():
        return env
    m = manager()
    if m and (m.parent / "adb.exe").exists():
        return str(m.parent / "adb.exe")
    return "adb"


def _run(*args, timeout: int = 120) -> dict:
    exe = manager()
    if not exe:
        raise RuntimeError("找不到 MuMuManager.exe，請先安裝 MuMu Player（或設定環境變數 MUMU_MANAGER）")
    r = subprocess.run([str(exe), *map(str, args)], capture_output=True, timeout=timeout,
                       creationflags=_NO_WINDOW)
    out = r.stdout.decode("utf-8", errors="replace").strip()
    try:
        data = json.loads(out) if out else {}
    except json.JSONDecodeError:
        raise RuntimeError(f"MuMuManager {' '.join(map(str, args))}：{out or r.stderr.decode(errors='replace')}")
    if isinstance(data, dict) and data.get("errcode", 0) not in (0, None):
        raise RuntimeError(f"MuMuManager {' '.join(map(str, args))} 失敗：{data.get('errmsg') or data}")
    return data


# ---------- 實例 ----------

def instances() -> dict[str, dict]:
    """{編號: info}，info 含 name、adb_port、is_android_started、main_wnd 等。"""
    data = _run("info", "-v", "all")
    if "index" in data:
        data = {str(data["index"]): data}
    return {k: v for k, v in data.items() if isinstance(v, dict)}


def serial_of(info: dict) -> str | None:
    port = info.get("adb_port")
    return f"{info.get('adb_host_ip') or '127.0.0.1'}:{port}" if port else None


def connect(serial: str) -> None:
    subprocess.run([adb_path(), "connect", serial], capture_output=True, timeout=15,
                   creationflags=_NO_WINDOW)


def own_instances() -> dict[str, dict]:
    """只回傳測試台自己的實例。"""
    reg = _registered()
    return {idx: info for idx, info in instances().items()
            if idx in reg and str(info.get("name", "")).startswith(NAME_PREFIX)}


def running() -> dict[str, str]:
    """{編號: adb serial}：測試台自己的實例中 Android 已開機的，並確保 adb 已連上。"""
    if not available():
        return {}
    out = {}
    for idx, info in own_instances().items():
        s = serial_of(info)
        if info.get("is_android_started") and s:
            connect(s)
            out[idx] = s
    return out


def launch(index: str, timeout: int = 300) -> str:
    """開機並等到 Android 開機完成，回傳 adb serial。"""
    index = str(index)
    require_own(index)
    _run("control", "-v", index, "launch")
    end = time.time() + timeout
    while time.time() < end:
        info = instances().get(index, {})
        s = serial_of(info)
        if info.get("is_android_started") and s:
            connect(s)
            r = subprocess.run([adb_path(), "-s", s, "shell", "getprop", "sys.boot_completed"],
                               capture_output=True, text=True, timeout=15, creationflags=_NO_WINDOW)
            if r.stdout.strip() == "1":
                return s
        time.sleep(3)
    raise TimeoutError(f"MuMu {index} 開機逾時")


def shutdown(index: str) -> None:
    require_own(index)
    _run("control", "-v", str(index), "shutdown")


def wait_stopped(index: str, timeout: int = 90) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if not instances().get(str(index), {}).get("is_process_started"):
            return
        time.sleep(2)
    raise TimeoutError(f"MuMu {index} 關機逾時")


def restart(index: str, timeout: int = 300) -> str:
    if instances().get(str(index), {}).get("is_process_started"):
        shutdown(index)
        wait_stopped(index)
    return launch(index, timeout)


def _next_name() -> str:
    used = {str(i.get("name", "")) for i in instances().values()}
    n = 1
    while f"{NAME_PREFIX}Test-{n}" in used:
        n += 1
    return f"{NAME_PREFIX}Test-{n}"


def create() -> str:
    """新增一台 Android 15 實例（屬於測試台），回傳編號。"""
    before = set(instances())
    _run("create", "-ver", "15", timeout=600)
    new = sorted(set(instances()) - before, key=int)
    if not new:
        raise RuntimeError("MuMu 新增實例失敗")
    idx = new[0]
    rename(idx, _next_name())
    _register(idx)
    return idx


def clone(src: str) -> str:
    """複製測試台自己的實例（連同已安裝的遊戲與登入狀態）。來源要先關機。"""
    require_own(src)
    before = set(instances())
    _run("clone", "-v", str(src), timeout=900)
    new = sorted(set(instances()) - before, key=int)
    if not new:
        raise RuntimeError("MuMu 複製實例失敗（來源實例需先關機）")
    idx = new[0]
    rename(idx, _next_name())
    _register(idx)
    return idx


def rename(index: str, name: str) -> None:
    _run("rename", "-v", str(index), "-n", name)


def delete(index: str) -> None:
    require_own(index)
    if instances().get(str(index), {}).get("is_process_started"):
        shutdown(index)
        wait_stopped(index)
    _run("delete", "-v", str(index), timeout=300)
    with _state_lock:
        st = _load_state()
        st["managed"].pop(str(index), None)
        _save_state(st)


# ---------- 設定（規格） ----------

def get_settings(index: str, *keys: str) -> dict:
    require_own(index)
    args = ["setting", "-v", str(index)]
    if keys:
        for k in keys:
            args += ["-k", k]
    else:
        args.append("-a")
    return _run(*args)


def set_settings(index: str, values: dict) -> None:
    require_own(index)
    args = ["setting", "-v", str(index)]
    for k, v in values.items():
        args += ["-k", k, "-val", str(v)]
    _run(*args)


# ---------- App ----------

def app_install(index: str, apk: str) -> None:
    require_own(index)
    _run("control", "-v", str(index), "app", "install", "-apk", apk, timeout=600)


def app_launch(index: str, pkg: str) -> None:
    require_own(index)
    _run("control", "-v", str(index), "app", "launch", "-pkg", pkg)


def app_close(index: str, pkg: str) -> None:
    require_own(index)
    _run("control", "-v", str(index), "app", "close", "-pkg", pkg)


# ---------- 測試台的實例名單 ----------

def _load_state() -> dict:
    try:
        st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st.setdefault("managed", {})
    return st


def _save_state(st: dict) -> None:
    ensure_dirs()
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def _registered() -> dict[str, dict]:
    with _state_lock:
        return _load_state()["managed"]


def _register(index: str) -> None:
    with _state_lock:
        st = _load_state()
        st["managed"][str(index)] = {"profile": None}   # 新實例：不沿用同編號舊實例的紀錄
        _save_state(st)


def managed() -> dict[str, dict]:
    """{編號: {"profile": 規格 id 或 None}}：測試台自己的實例（名單＋名稱都符合）。"""
    reg = _registered()
    own = own_instances() if available() else {}
    return {i: reg[i] for i in own}


def is_own(index: str) -> bool:
    return str(index) in managed()


def set_profile_tag(index: str, profile_id: str | None) -> None:
    require_own(index)
    with _state_lock:
        st = _load_state()
        st["managed"].setdefault(str(index), {})["profile"] = profile_id
        _save_state(st)


def require_own(index: str) -> None:
    if not is_own(index):
        raise PermissionError(f"{PREFIX}{index} 不是測試台建立的實例，測試台不會操作它。")
