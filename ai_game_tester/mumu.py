"""MuMu Player 控制：透過官方命令列 MuMuManager.exe（沿用 air_jerry_pikmin 的做法）。

- 每台實例用編號 0、1、2…，adb 位址 127.0.0.1:<adb_port>。
- 規格（CPU／記憶體／解析度／GPU／FPS 上限／機型）用 `setting` 改，重開實例後生效。
- 安全機制：只有「歸測試台管理」的實例才能被改規格、重開、刪除、執行測試。
  測試台自己新增／複製的實例會自動納入管理；既有實例（例如正在跑其他遊戲的）預設不碰，
  要用的話在控制台按「納入管理」。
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


def running() -> dict[str, str]:
    """{編號: adb serial}，只列 Android 已開機的實例，並確保 adb 已連上。"""
    if not available():
        return {}
    out = {}
    for idx, info in instances().items():
        s = serial_of(info)
        if info.get("is_android_started") and s:
            connect(s)
            out[idx] = s
    return out


def launch(index: str, timeout: int = 300) -> str:
    """開機並等到 Android 開機完成，回傳 adb serial。"""
    index = str(index)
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


def create(name: str | None = None) -> str:
    """新增一台 Android 15 實例（自動納入管理），回傳編號。"""
    before = set(instances())
    _run("create", "-ver", "15", timeout=600)
    new = sorted(set(instances()) - before, key=int)
    if not new:
        raise RuntimeError("MuMu 新增實例失敗")
    idx = new[0]
    if name:
        rename(idx, name)
    set_managed(idx, True)
    return idx


def clone(src: str, name: str | None = None) -> str:
    """複製實例（連同已安裝的 Roblox 與登入狀態），新實例自動納入管理。來源要先關機。"""
    before = set(instances())
    _run("clone", "-v", str(src), timeout=900)
    new = sorted(set(instances()) - before, key=int)
    if not new:
        raise RuntimeError("MuMu 複製實例失敗（來源實例需先關機）")
    idx = new[0]
    if name:
        rename(idx, name)
    set_managed(idx, True)
    return idx


def rename(index: str, name: str) -> None:
    _run("rename", "-v", str(index), "-n", name)


def delete(index: str) -> None:
    require_managed(index)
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
    args = ["setting", "-v", str(index)]
    if keys:
        for k in keys:
            args += ["-k", k]
    else:
        args.append("-a")
    return _run(*args)


def set_settings(index: str, values: dict) -> None:
    require_managed(index)
    args = ["setting", "-v", str(index)]
    for k, v in values.items():
        args += ["-k", k, "-val", str(v)]
    _run(*args)


# ---------- App ----------

def app_install(index: str, apk: str) -> None:
    _run("control", "-v", str(index), "app", "install", "-apk", apk, timeout=600)


def app_launch(index: str, pkg: str) -> None:
    _run("control", "-v", str(index), "app", "launch", "-pkg", pkg)


def app_close(index: str, pkg: str) -> None:
    _run("control", "-v", str(index), "app", "close", "-pkg", pkg)


# ---------- 管理名單 ----------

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


def managed() -> dict[str, dict]:
    """{編號: {"profile": 規格 id 或 None}}"""
    with _state_lock:
        return _load_state()["managed"]


def is_managed(index: str) -> bool:
    return str(index) in managed()


def set_managed(index: str, on: bool) -> None:
    with _state_lock:
        st = _load_state()
        if on:
            st["managed"].setdefault(str(index), {"profile": None})
        else:
            st["managed"].pop(str(index), None)
        _save_state(st)


def set_profile_tag(index: str, profile_id: str | None) -> None:
    with _state_lock:
        st = _load_state()
        st["managed"].setdefault(str(index), {})["profile"] = profile_id
        _save_state(st)


def require_managed(index: str) -> None:
    if not is_managed(index):
        raise PermissionError(f"{PREFIX}{index} 不歸測試台管理（避免動到你其他用途的模擬器）。"
                              "確定要用它測試的話，請先在控制台按「納入管理」。")
