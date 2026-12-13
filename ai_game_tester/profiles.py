"""手機規格模擬。

兩層：
1. 硬體層（MuMu 設定，重開實例後生效）：CPU 核心數、記憶體、解析度／DPI、GPU 等級
   （MuMu 的 low/middle/high 對應回報 Adreno 530/640/740）、FPS 上限、品牌／機型字串。
2. 執行期（不必重開，需 root）：
   - 網路狀況：tc netem 加延遲／抖動／掉包／頻寬限制（模擬 4G、3G、訊號差）
   - 背景 CPU 負載：在模擬器內跑忙碌迴圈，吃掉部分 CPU，模擬低階手機算力不足／發熱降頻

限制（請在報告中注意）：模擬器每顆核心的速度等於你電腦的 CPU，無法真正變慢；
「低階」規格靠減少核心數＋背景負載近似。GPU 也是電腦顯卡，GPU 等級只影響遊戲偵測到的型號與畫質預設。
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass

from . import mumu
from .device import Device


@dataclass
class Profile:
    id: str
    name: str
    cpu: int
    mem_gb: float
    width: int
    height: int
    dpi: int
    gpu: str            # low / middle / high
    fps: int            # 最大幀率
    brand: str
    model: str
    model_code: str = ""      # ro.product.model（例如 SM-A055F），遊戲常用它判斷機型
    network: str = "wifi"     # 見 NETWORKS
    cpu_hog: int = 0          # 背景忙碌執行緒數

    def summary(self) -> str:
        return (f"{self.cpu} 核 / {self.mem_gb:g} GB / {self.width}x{self.height}@{self.dpi}dpi / "
                f"GPU {self.gpu} / {self.fps} fps / 網路 {self.network}"
                + (f" / 背景負載 {self.cpu_hog}" if self.cpu_hog else ""))

    def to_dict(self) -> dict:
        return asdict(self)


PROFILES: dict[str, Profile] = {p.id: p for p in [
    Profile("low", "低階手機", 2, 2, 720, 1600, 320, "low", 30, "Samsung", "Galaxy A05",
            "SM-A055F", network="4g", cpu_hog=1),
    Profile("entry", "入門手機", 4, 3, 720, 1600, 320, "low", 60, "Xiaomi", "Redmi 12C",
            "22120RN86G", network="4g"),
    Profile("mid", "中階手機", 4, 4, 1080, 2400, 420, "middle", 60, "Samsung", "Galaxy A55", "SM-A556B"),
    Profile("high", "高階手機", 6, 8, 1080, 2400, 420, "high", 90, "Google", "Pixel 8", "Pixel 8"),
    Profile("flagship", "旗艦手機", 8, 12, 1440, 3120, 560, "high", 120, "Samsung", "Galaxy S24 Ultra", "SM-S928B"),
    Profile("tablet", "平板", 6, 6, 1600, 2560, 320, "middle", 60, "Samsung", "Galaxy Tab S9 FE", "SM-X510"),
    Profile("weaknet", "中階＋訊號差", 4, 4, 1080, 2400, 420, "middle", 60, "Samsung", "Galaxy A35",
            "SM-A356B", network="weak"),
]}

# tc netem 參數
NETWORKS = {
    "wifi": None,
    "4g": "delay 60ms 15ms loss 0.3% rate 20mbit",
    "3g": "delay 180ms 40ms loss 1% rate 2mbit",
    "weak": "delay 450ms 120ms loss 5% rate 512kbit",
}

# netem 不可用時的替代：(掉包 %, 頻寬 kbit/s)
FALLBACK = {"4g": (0.3, 20000), "3g": (1, 2000), "weak": (5, 512)}
CHAIN = "AGT_NET"

MEM_STEPS = [0.75, 1, 1.5, 1.75, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]


def hardware_settings(p: Profile) -> dict:
    mem = min(MEM_STEPS, key=lambda m: abs(m - p.mem_gb))
    return {
        "performance_mode": "custom",
        "performance_cpu.custom": p.cpu,
        "performance_mem.custom": f"{mem:.6f}",
        "resolution_mode": "custom",
        "resolution_width.custom": f"{p.width:.6f}",
        "resolution_height.custom": f"{p.height:.6f}",
        "resolution_dpi.custom": f"{p.dpi:.6f}",
        "gpu_mode": p.gpu,
        "max_frame_rate": p.fps,
        "phone_brand": p.brand,
        "phone_model": p.model,
        "phone_miit": p.model_code or p.model,
        # root：網路模擬、背景負載、精確的 PSS 記憶體都需要（只開在測試台管理的實例）
        "root_permission": "true",
    }


def check_host_resources(p: Profile) -> None:
    """開機前確認主機撐得住這個規格。
    模擬器開機時，Windows 會為它的記憶體預留「認可量」；實體記憶體不夠時會把系統磁碟上的
    pagefile.sys 擴大。系統磁碟空間不夠時會把磁碟塞滿，連其他模擬器一起出問題。"""
    import ctypes
    import os
    import shutil

    class _Mem(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    need_gb = p.mem_gb + 1   # 模擬器本身的額外開銷
    try:
        m = _Mem()
        m.dwLength = ctypes.sizeof(m)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        commit_free_gb = m.ullAvailPageFile / 2 ** 30   # 不用擴大 pagefile 還能認可的量
    except (AttributeError, OSError):
        return   # 非 Windows：不檢查
    if commit_free_gb >= need_gb + 2:
        return
    sys_drive = os.environ.get("SystemDrive", "C:") + "\\"
    disk_free_gb = shutil.disk_usage(sys_drive).free / 2 ** 30
    if disk_free_gb < need_gb + 10:
        raise RuntimeError(
            f"主機資源不足以開「{p.name}」（{p.mem_gb} GB）：剩餘可認可記憶體 {commit_free_gb:.1f} GB，"
            f"系統磁碟 {sys_drive} 只剩 {disk_free_gb:.1f} GB，開機時 pagefile 擴大可能把磁碟塞滿。"
            f"請改用記憶體較小的規格，或先關掉其他模擬器／騰出磁碟空間。")


def apply_hardware(index: str, p: Profile, restart: bool = True, log=print) -> str | None:
    """寫入 MuMu 設定並重開實例（只限歸測試台管理的實例）。回傳新的 adb serial。"""
    mumu.require_own(index)
    if restart:
        check_host_resources(p)
    values = hardware_settings(p)
    try:
        mumu.set_settings(index, values)
    except RuntimeError as e:   # 部分版本不接受 90/120 fps，退回 60 再試
        if p.fps > 60:
            log(f"{mumu.PREFIX}{index} 不支援 {p.fps} fps 上限（{e}），改用 60")
            values["max_frame_rate"] = 60
            mumu.set_settings(index, values)
        else:
            raise
    mumu.set_profile_tag(index, p.id)
    log(f"{mumu.PREFIX}{index} 已套用規格「{p.name}」：{p.summary()}")
    if restart:
        log(f"{mumu.PREFIX}{index} 重開中，讓規格生效…")
        return mumu.restart(index)
    return None


# ---------- 執行期 ----------

def _iface(dev: Device) -> str:
    out = dev.shell("ip route get 8.8.8.8")
    parts = out.split()
    return parts[parts.index("dev") + 1] if "dev" in parts else "wlan0"


def apply_network(dev: Device, kind: str, log=print) -> bool:
    """先試 tc netem（延遲＋抖動＋掉包＋頻寬）；核心沒有 netem 時（MuMu 6.8 就沒有）
    改用 iptables：隨機掉包＋以封包速率近似頻寬限制（無法模擬延遲）。"""
    clear_network(dev)
    spec = NETWORKS.get(kind)
    if not spec:
        return True
    if not dev.ensure_root():
        log(f"{dev.serial}：模擬網路需要 root（MuMu 設定開啟 root），略過")
        return False
    iface = _iface(dev)
    out = dev.shell(f"tc qdisc add dev {iface} root netem {spec} 2>&1")
    if not out.strip():
        log(f"{dev.serial}：網路模擬 {kind}（netem：{spec}）")
        return True
    loss, kbit = FALLBACK[kind]
    pps = max(10, int(kbit * 1000 / 8 / 1200))     # 以平均 1200 bytes／封包換算
    cmds = [f"iptables -N {CHAIN}",
            f"iptables -I INPUT -i {iface} -j {CHAIN}",
            f"iptables -I OUTPUT -o {iface} -j {CHAIN}",
            *ADB_EXEMPT.format(chain=CHAIN).split("\n"),
            f"iptables -A {CHAIN} -m statistic --mode random --probability {loss / 100:.4f} -j DROP",
            f"iptables -A {CHAIN} -m limit --limit {pps}/sec --limit-burst {pps} -j RETURN",
            f"iptables -A {CHAIN} -j DROP"]
    err = dev.shell(" && ".join(c + " 2>&1" for c in cmds))
    if "iptables" in err.lower() or "invalid" in err.lower():
        clear_network(dev)
        log(f"{dev.serial}：網路模擬失敗：{err.strip()[:200]}")
        return False
    log(f"{dev.serial}：網路模擬 {kind}（核心不支援 netem，改用 iptables：掉包 {loss}%、"
        f"約 {kbit} kbit/s；延遲無法模擬）")
    return True


def clear_network(dev: Device) -> None:
    if not dev.is_root():
        return
    iface = _iface(dev)
    dev.shell(f"tc qdisc del dev {iface} root 2>/dev/null; "
              f"while iptables -D INPUT -i {iface} -j {CHAIN} 2>/dev/null; do :; done; "
              f"while iptables -D OUTPUT -o {iface} -j {CHAIN} 2>/dev/null; do :; done; "
              f"iptables -F {CHAIN} 2>/dev/null; iptables -X {CHAIN} 2>/dev/null")


DROP_CHAIN = "AGT_DROP"
# MuMu 的 adb 走模擬器內的 wlan0（主機 10.0.2.2 → adbd:5555），任何斷網／限速都要放行它，否則測試台會失聯
ADB_EXEMPT = ("iptables -A {chain} -p tcp --dport 5555 -j RETURN\n"
              "iptables -A {chain} -p tcp --sport 5555 -j RETURN")


def network_drop(dev: Device, ms: int) -> None:
    """斷網 ms 毫秒（保留 adb）。恢復由模擬器內的背景指令負責：就算 adb 斷了也一定會恢復。"""
    if not dev.ensure_root():
        return
    iface = _iface(dev)
    c = DROP_CHAIN
    restore = (f"iptables -D INPUT -i {iface} -j {c}; iptables -D OUTPUT -o {iface} -j {c}; "
               f"iptables -F {c}; iptables -X {c}")
    setup = "; ".join([f"iptables -N {c}", *ADB_EXEMPT.format(chain=c).split("\n"),
                       f"iptables -A {c} -j DROP", f"iptables -I INPUT -i {iface} -j {c}",
                       f"iptables -I OUTPUT -o {iface} -j {c}"])
    secs = max(1, int(ms / 1000))
    dev.shell(f"{restore} 2>/dev/null; {setup}; nohup sh -c 'sleep {secs}; {restore}' "
              f">/dev/null 2>&1 </dev/null &", timeout=15)
    time.sleep(secs + 0.5)


def recover_network(index: str) -> None:
    """adb 失聯時，經由 MuMuManager 自己的通道把網路與防火牆規則還原。"""
    cmd = ("svc wifi enable; for c in AGT_NET AGT_DROP; do "
           "while iptables -D INPUT -i wlan0 -j $c 2>/dev/null; do :; done; "
           "while iptables -D OUTPUT -o wlan0 -j $c 2>/dev/null; do :; done; "
           "iptables -F $c 2>/dev/null; iptables -X $c 2>/dev/null; done")
    mumu._run("sh", "-v", str(index), "-c", cmd, timeout=30)


HOG_PIDS = "/data/local/tmp/agt_hog.pids"


def start_cpu_hog(dev: Device, threads: int) -> None:
    stop_cpu_hog(dev)
    if threads <= 0:
        return
    # 背景忙碌迴圈（nice 10），輸出全部導走以免 adb shell 卡住，記下 pid 以便結束
    dev.shell(f"for i in $(seq {int(threads)}); do nohup nice -n 10 sh -c 'while :; do :; done' "
              f">/dev/null 2>&1 </dev/null & echo $! >> {HOG_PIDS}; done", timeout=15)


def stop_cpu_hog(dev: Device) -> None:
    dev.shell(f"[ -f {HOG_PIDS} ] && kill $(cat {HOG_PIDS}) 2>/dev/null; rm -f {HOG_PIDS}")


def apply_runtime(dev: Device, p: Profile, log=print) -> None:
    dev.ensure_root()
    apply_network(dev, p.network, log)
    start_cpu_hog(dev, p.cpu_hog)


def clear_runtime(dev: Device) -> None:
    clear_network(dev)
    stop_cpu_hog(dev)
