"""防翻车体检模块：动态检测虚拟内存、显存占用、物理网卡及远程代理路由（零硬编码）。"""

from __future__ import annotations

import ctypes
import re
import socket
import subprocess
import winreg
from typing import Dict, List, Optional, Tuple

import psutil

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

# 常见虚拟/代理/容器网卡关键字（用于区分真实物理上网网卡）
VIRTUAL_NIC_KEYWORDS = (
    "loopback",
    "meta",
    "clash",
    "mihomo",
    "sing-box",
    "singbox",
    "wintun",
    "utun",
    "tun",
    "tap",
    "vethernet",
    "wsl",
    "hyper-v",
    "vmware",
    "virtualbox",
    "vbox",
    "tailscale",
    "zerotier",
    "radmin",
    "hamachi",
    "bluetooth",
    "蓝牙",
)

PROXY_NIC_KEYWORDS = (
    "meta",
    "clash",
    "mihomo",
    "sing-box",
    "singbox",
    "wintun",
    "utun",
    "tun",
    "v2ray",
    "nekoray",
    "flclash",
)

# 支持检测的远程串流服务端进程名（小写匹配）
STREAM_SERVER_NAMES = (
    "gameviewerserver.exe",
    "gameviewer.exe",
    "sunshine.exe",
    "parsecd.exe",
    "todesk_service.exe",
    "orayremote",
)


class _PERFORMANCE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("CommitTotal", ctypes.c_size_t),
        ("CommitLimit", ctypes.c_size_t),
        ("CommitPeak", ctypes.c_size_t),
        ("PhysicalTotal", ctypes.c_size_t),
        ("PhysicalAvailable", ctypes.c_size_t),
        ("SystemCache", ctypes.c_size_t),
        ("KernelTotal", ctypes.c_size_t),
        ("KernelPaged", ctypes.c_size_t),
        ("KernelNonpaged", ctypes.c_size_t),
        ("PageSize", ctypes.c_size_t),
        ("HandleCount", ctypes.c_ulong),
        ("ProcessCount", ctypes.c_ulong),
        ("ThreadCount", ctypes.c_ulong),
    ]


def _read_pagefile_max_gb() -> Tuple[bool, Optional[float]]:
    """从注册表读取分页文件配置，返回 (是否自动管理, 手动配置的最大总上限 GB)。"""
    try:
        key_path = r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
            raw_list, _ = winreg.QueryValueEx(key, "PagingFiles")
    except Exception:
        return True, None

    if not raw_list:
        return True, None

    auto_managed = False
    max_total_mb = 0
    has_manual = False

    for entry in raw_list:
        parts = str(entry).strip().split()
        if len(parts) >= 3:
            try:
                init_mb = int(parts[1])
                max_mb = int(parts[2])
            except ValueError:
                continue
            if init_mb == 0 and max_mb == 0:
                auto_managed = True
            else:
                has_manual = True
                max_total_mb += max_mb
        elif len(parts) == 1 and parts[0].startswith("?:"):
            auto_managed = True

    if auto_managed:
        return True, None
    if has_manual:
        return False, round(max_total_mb / 1024.0, 2)
    return True, None


def get_memory_health() -> Dict[str, object]:
    """零子进程读取系统提交内存（虚拟内存）与物理内存健康状况。"""
    pi = _PERFORMANCE_INFORMATION()
    pi.cb = ctypes.sizeof(pi)
    ok = ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(pi), pi.cb)

    if ok and pi.PageSize > 0:
        page_bytes = pi.PageSize
        commit_used_gb = round(pi.CommitTotal * page_bytes / (1024 ** 3), 1)
        commit_limit_gb = round(pi.CommitLimit * page_bytes / (1024 ** 3), 1)
        ram_total_gb = round(pi.PhysicalTotal * page_bytes / (1024 ** 3), 1)
        ram_avail_gb = round(pi.PhysicalAvailable * page_bytes / (1024 ** 3), 1)
    else:
        vm = psutil.virtual_memory()
        sw = psutil.swap_memory()
        ram_total_gb = round(vm.total / (1024 ** 3), 1)
        ram_avail_gb = round(vm.available / (1024 ** 3), 1)
        commit_used_gb = round((vm.used + sw.used) / (1024 ** 3), 1)
        commit_limit_gb = round((vm.total + sw.total) / (1024 ** 3), 1)

    auto_pf, manual_pf_max_gb = _read_pagefile_max_gb()
    if auto_pf:
        # 自动管理时通常最高可扩展到物理内存的 ~2~3 倍
        max_ceiling_gb = max(commit_limit_gb, round(ram_total_gb * 2.0, 1))
        ceiling_desc = "系统自动扩容"
    else:
        max_ceiling_gb = round(ram_total_gb + (manual_pf_max_gb or 0.0), 1)
        ceiling_desc = f"最高可扩 {max_ceiling_gb:.1f} GB"

    pct = round((commit_used_gb / commit_limit_gb) * 100.0, 1) if commit_limit_gb > 0 else 0.0
    headroom_max = max(0.0, max_ceiling_gb - commit_used_gb)

    if headroom_max < 6.0 or (pct >= 92.0 and not auto_pf and headroom_max < 10.0):
        level = "danger"
        status = "即将见底"
        advice = "虚拟内存余量紧张，开游戏极易连环闪退，建议增大分页文件或关闭后台"
    elif pct >= 82.0 or headroom_max < 12.0:
        level = "warn"
        status = "偏高"
        advice = "后台已占较多提交内存，打大型游戏前建议退出不用的软件"
    else:
        level = "ok"
        status = "充足"
        advice = ""

    detail = f"已提交 {commit_used_gb:.1f} / 当前 {commit_limit_gb:.1f} GB（{ceiling_desc}）"

    return {
        "level": level,
        "status": status,
        "detail": detail,
        "advice": advice,
        "commit_used_gb": commit_used_gb,
        "commit_limit_gb": commit_limit_gb,
        "commit_max_gb": max_ceiling_gb,
        "commit_pct": pct,
        "ram_total_gb": ram_total_gb,
        "ram_avail_gb": ram_avail_gb,
    }


def get_gpu_health() -> Dict[str, object]:
    """查询 NVIDIA 显卡显存使用情况；非 N 卡优雅降级。"""
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.used",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=CREATE_NO_WINDOW,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            line = proc.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 3:
                name = parts[0].replace("NVIDIA GeForce ", "")
                total_gb = round(float(parts[1]) / 1024.0, 1)
                used_gb = round(float(parts[2]) / 1024.0, 1)
                pct = round((used_gb / total_gb) * 100.0, 1) if total_gb > 0 else 0.0
                if pct >= 90.0:
                    level, status = "danger", "显存吃紧"
                elif pct >= 75.0:
                    level, status = "warn", "偏高"
                else:
                    level, status = "ok", "充足"
                return {
                    "level": level,
                    "status": status,
                    "detail": f"{used_gb:.1f} / {total_gb:.1f} GB · {name}",
                    "name": name,
                    "used_gb": used_gb,
                    "total_gb": total_gb,
                    "pct": pct,
                }
    except Exception:
        pass

    return {
        "level": "ok",
        "status": "已跳过",
        "detail": "未检测到 NVIDIA 独立显卡接口，已自动跳过显存体检",
        "name": "通用显卡",
        "used_gb": 0.0,
        "total_gb": 0.0,
        "pct": 0.0,
    }


def get_wifi_ssid() -> Optional[str]:
    """读取当前已连接的 Wi-Fi 名称（SSID）。"""
    try:
        proc = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            text=True,
            encoding="gbk",
            errors="ignore",
            timeout=2.5,
            creationflags=CREATE_NO_WINDOW,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if re.search(r"^\s*SSID\s*:", line) and "BSSID" not in line:
                    ssid = line.split(":", 1)[1].strip()
                    if ssid:
                        return ssid
    except Exception:
        pass
    return None


def inspect_network_adapters() -> Dict[str, object]:
    """动态识别当前上网物理网卡与代理 TUN 虚拟网卡。"""
    stats = psutil.net_if_stats()
    addrs = psutil.net_if_addrs()

    physical_nics: List[Tuple[str, str]] = []
    proxy_nics: List[Tuple[str, str]] = []

    for nic_name, nic_stat in stats.items():
        if not nic_stat.isup:
            continue
        low = nic_name.lower()
        ipv4s = [
            a.address
            for a in addrs.get(nic_name, [])
            if a.family == socket.AF_INET and not a.address.startswith("169.254.") and a.address != "127.0.0.1"
        ]
        if not ipv4s:
            continue
        ip = ipv4s[0]

        if any(k in low for k in PROXY_NIC_KEYWORDS) or ip.startswith(("198.18.", "198.19.")):
            proxy_nics.append((nic_name, ip))
            continue
        if any(k in low for k in VIRTUAL_NIC_KEYWORDS):
            continue
        physical_nics.append((nic_name, ip))

    # 优先选有线以太网，其次 WLAN
    primary_nic = None
    for name, ip in physical_nics:
        low = name.lower()
        if "ethernet" in low or "以太网" in low:
            primary_nic = (name, ip)
            break
    if primary_nic is None and physical_nics:
        primary_nic = physical_nics[0]

    ssid = get_wifi_ssid()
    nic_label = "未知网络"
    if primary_nic:
        if ssid and ("wlan" in primary_nic[0].lower() or "wi-fi" in primary_nic[0].lower()):
            nic_label = f"Wi-Fi ({ssid})"
        else:
            nic_label = primary_nic[0]

    return {
        "primary_nic": primary_nic[0] if primary_nic else None,
        "primary_ip": primary_nic[1] if primary_nic else None,
        "nic_label": nic_label,
        "ssid": ssid,
        "proxy_nics": proxy_nics,
        "has_proxy_tun": len(proxy_nics) > 0,
    }


def get_stream_route_health() -> Dict[str, object]:
    """检查远程串流服务端（UU 远程等）是否直连物理网卡，还是误走了代理 TUN。"""
    net_info = inspect_network_adapters()
    proxy_ips = {ip for _, ip in net_info["proxy_nics"]}
    proxy_names = [name for name, _ in net_info["proxy_nics"]]
    primary_ip = net_info["primary_ip"]

    stream_pids: Dict[int, str] = {}
    for p in psutil.process_iter(["pid", "name"]):
        try:
            pname = (p.info["name"] or "").lower()
            if any(target in pname for target in STREAM_SERVER_NAMES):
                stream_pids[p.info["pid"]] = p.info["name"]
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    direct_conns = 0
    proxy_conns = 0
    remote_peers: List[str] = []

    if stream_pids:
        try:
            for conn in psutil.net_connections(kind="inet"):
                if conn.pid not in stream_pids:
                    continue
                if not conn.laddr:
                    continue
                lip = conn.laddr.ip
                if lip in ("0.0.0.0", "127.0.0.1", "::", "::1"):
                    continue
                if lip in proxy_ips or lip.startswith(("198.18.", "198.19.")):
                    proxy_conns += 1
                elif primary_ip and lip == primary_ip:
                    direct_conns += 1
                    if conn.raddr and conn.raddr.ip and not conn.raddr.ip.startswith(("127.", "10.", "192.168.")):
                        remote_peers.append(conn.raddr.ip)
                elif not lip.startswith("169.254."):
                    direct_conns += 1
        except (psutil.AccessDenied, OSError):
            pass

    proxy_tag = proxy_names[0] if proxy_names else "代理网卡"
    nic_label = str(net_info["nic_label"])

    if not stream_pids:
        if net_info["has_proxy_tun"]:
            return {
                "level": "ok",
                "status": "待机",
                "detail": f"当前网络 {nic_label}（检测到 {proxy_tag} 运行中，开远程请保直连）",
                "nic_label": nic_label,
                "primary_nic": net_info["primary_nic"],
                "primary_ip": primary_ip,
                "proxy_warning": False,
                "stream_running": False,
                "remote_peers": [],
            }
        return {
            "level": "ok",
            "status": "直连就绪",
            "detail": f"当前出口 {nic_label}，未检测到代理虚拟网卡干扰",
            "nic_label": nic_label,
            "primary_nic": net_info["primary_nic"],
            "primary_ip": primary_ip,
            "proxy_warning": False,
            "stream_running": False,
            "remote_peers": [],
        }

    if proxy_conns > 0 and direct_conns == 0:
        return {
            "level": "danger",
            "status": "误走代理",
            "detail": f"检测到远程连接经由 {proxy_tag}，易卡顿丢包，请在代理规则设为直连",
            "nic_label": nic_label,
            "primary_nic": net_info["primary_nic"],
            "primary_ip": primary_ip,
            "proxy_warning": True,
            "stream_running": True,
            "remote_peers": list(dict.fromkeys(remote_peers))[:5],
        }
    if proxy_conns > 0:
        return {
            "level": "warn",
            "status": "留意直连",
            "detail": f"主串流经 {nic_label} 直连（发现 {proxy_conns} 个辅助通道经 {proxy_tag}）",
            "nic_label": nic_label,
            "primary_nic": net_info["primary_nic"],
            "primary_ip": primary_ip,
            "proxy_warning": True,
            "stream_running": True,
            "remote_peers": list(dict.fromkeys(remote_peers))[:5],
        }
    return {
        "level": "ok",
        "status": "纯直连",
        "detail": f"远程串流经 {nic_label} 直连发出，未受代理绕行影响",
        "nic_label": nic_label,
        "primary_nic": net_info["primary_nic"],
        "primary_ip": primary_ip,
        "proxy_warning": False,
        "stream_running": True,
        "remote_peers": list(dict.fromkeys(remote_peers))[:5],
    }


def collect_system_health() -> Dict[str, object]:
    """汇总全部防翻车体检项。"""
    mem = get_memory_health()
    gpu = get_gpu_health()
    route = get_stream_route_health()
    return {
        "memory": mem,
        "gpu": gpu,
        "route": route,
        "nic_label": route["nic_label"],
    }
