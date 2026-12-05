"""真实网络探针：绕过 TUN 假 0ms 延迟、多节点稳态上传测速、物理网卡实时流量监测。"""

from __future__ import annotations

import statistics
import threading
import time
from collections import deque
from typing import Deque, Dict, List, Optional, Tuple

import psutil
import requests

# 国内高可用探测节点（复用 Keep-Alive HTTP 测真实端到端 RTT，不会被 TUN 伪造 0ms）
RTT_ENDPOINTS: List[Tuple[str, str]] = [
    ("华为云 204", "http://connectivitycheck.platform.hicloud.com/generate_204"),
    ("小米云 204", "http://connect.rom.miui.com/generate_204"),
    ("微软国内测试点", "http://www.msftconnecttest.com/connecttest.txt"),
    ("Vivo 204", "http://wifi.vivo.com.cn/generate_204"),
]

# 上传测速节点：同时覆盖公网节点与国内高校 LibreSpeed 节点
# type="public" 用于防校园网教育网内网虚高；type="cernet" 用于国内全直连兜底
UPLOAD_ENDPOINTS: List[Dict[str, str]] = [
    {
        "name": "Cloudflare 公网节点",
        "url": "https://speed.cloudflare.com/__up",
        "kind": "public",
    },
    {
        "name": "南京大学测速节点",
        "url": "http://test.nju.edu.cn/backend/empty.php",
        "kind": "cernet",
    },
    {
        "name": "南京大学 HTTPS 节点",
        "url": "https://test.nju.edu.cn/backend/empty.php",
        "kind": "cernet",
    },
]


def _make_session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False  # 忽略系统 HTTP 环境变量代理，尽量贴近直连
    s.headers.update({"User-Agent": "UU-Stream-Advisor/1.0"})
    return s


def measure_rtt_jitter_loss(samples_per_host: int = 6, timeout: float = 1.6) -> Dict[str, object]:
    """向国内可达节点发送 Keep-Alive 探针，测真实往返延迟、抖动与丢包率。

    注意：仅对预热建连成功的可达节点计算丢包率，避免单个域名临时不可达导致丢包率虚高。
    """
    all_rtts: List[float] = []
    per_host_jitters: List[float] = []
    sent = 0
    failed = 0
    reachable_hosts: List[str] = []

    def probe_host(name: str, url: str) -> Tuple[List[float], int, int, str]:
        s = _make_session()
        # 预热建连 2 次，过滤掉首次 DNS/TCP 建连耗时；若建连失败则视为该节点不可用而非丢包
        try:
            r0 = s.get(url, timeout=timeout)
            if r0.status_code >= 500:
                return [], 0, 0, ""
        except Exception:
            return [], 0, 0, ""

        rtts: List[float] = []
        s_cnt = 0
        f_cnt = 0
        for _ in range(samples_per_host):
            s_cnt += 1
            t0 = time.perf_counter()
            try:
                r = s.get(url, timeout=timeout)
                if r.status_code < 500:
                    rtts.append((time.perf_counter() - t0) * 1000.0)
                else:
                    f_cnt += 1
            except Exception:
                f_cnt += 1
            time.sleep(0.05)
        return rtts, s_cnt, f_cnt, name

    results: List[Tuple[List[float], int, int, str]] = []
    lock = threading.Lock()

    def runner(name: str, url: str) -> None:
        res = probe_host(name, url)
        with lock:
            results.append(res)

    threads = [threading.Thread(target=runner, args=(n, u), daemon=True) for n, u in RTT_ENDPOINTS]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=timeout * 2.5)

    for rtts, s_cnt, f_cnt, name in results:
        if s_cnt == 0:
            continue
        sent += s_cnt
        failed += f_cnt
        if rtts:
            reachable_hosts.append(name)
            all_rtts.extend(rtts)
            if len(rtts) >= 2:
                diffs = [abs(rtts[i] - rtts[i - 1]) for i in range(1, len(rtts))]
                per_host_jitters.append(sum(diffs) / len(diffs))

    if not all_rtts:
        return {
            "ping_ms": None,
            "jitter_ms": None,
            "loss_pct": 100.0,
            "reachable": [],
        }

    ping_ms = round(statistics.median(all_rtts), 1)
    jitter_ms = round(sum(per_host_jitters) / len(per_host_jitters), 1) if per_host_jitters else 0.0
    loss_pct = round((failed / sent) * 100.0, 1) if sent > 0 else 0.0

    return {
        "ping_ms": ping_ms,
        "jitter_ms": jitter_ms,
        "loss_pct": loss_pct,
        "reachable": reachable_hosts,
    }


def _stream_upload_once(url: str, warmup: float = 0.4, measure: float = 2.2, workers: int = 2) -> Optional[float]:
    """多线程流式上传，剔除前段 TCP 慢启动预热期，测稳态上传带宽（Mbps）。"""
    t_start = time.perf_counter()
    t_measure_start = t_start + warmup
    t_end = t_measure_start + measure
    chunk = b"0" * (64 * 1024)

    counted = 0
    ok_workers = 0
    lock = threading.Lock()

    def gen():
        nonlocal counted
        while time.perf_counter() < t_end:
            yield chunk
            if time.perf_counter() >= t_measure_start:
                with lock:
                    counted += len(chunk)

    def worker():
        nonlocal ok_workers
        s = _make_session()
        try:
            r = s.post(
                url,
                data=gen(),
                headers={"Content-Type": "application/octet-stream"},
                timeout=warmup + measure + 3.0,
            )
            if r.status_code < 500:
                with lock:
                    ok_workers += 1
        except Exception:
            pass

    ts = [threading.Thread(target=worker, daemon=True) for _ in range(workers)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=warmup + measure + 4.0)

    if ok_workers == 0 or counted <= 0:
        return None
    return round((counted * 8.0) / measure / 1_000_000.0, 1)


def _sample_nic_tx_mbps(nic_name: Optional[str], duration: float = 0.6) -> float:
    """采样指定物理网卡的当前实时上传速度（Mbps）。"""
    if not nic_name:
        return 0.0
    counters = psutil.net_io_counters(pernic=True)
    if nic_name not in counters:
        return 0.0
    b0 = counters[nic_name].bytes_sent
    time.sleep(duration)
    b1 = psutil.net_io_counters(pernic=True)[nic_name].bytes_sent
    if b1 < b0:
        return 0.0
    return round((b1 - b0) * 8.0 / duration / 1_000_000.0, 2)


def measure_upload_bandwidth(primary_nic: Optional[str] = None) -> Dict[str, object]:
    """综合公网与国内直连节点测稳态上传带宽，并计入当前正在运行的远程串流占用。"""
    # 先采 0.5 秒基线，如果用户此时正开着 UU 远程，把正在占用的上传带宽合理叠加回来
    baseline_tx = _sample_nic_tx_mbps(primary_nic, duration=0.5)

    public_result: Optional[Tuple[str, float]] = None
    cernet_result: Optional[Tuple[str, float]] = None

    for ep in UPLOAD_ENDPOINTS:
        if ep["kind"] == "public" and public_result is not None:
            continue
        if ep["kind"] == "cernet" and cernet_result is not None:
            continue
        speed = _stream_upload_once(ep["url"], warmup=0.4, measure=2.0, workers=2)
        if speed is not None and speed > 0.3:
            if ep["kind"] == "public":
                public_result = (ep["name"], speed)
            else:
                cernet_result = (ep["name"], speed)
        # 如果公网节点成功且不是特别慢，再快测一次国内直连作交叉核验
        if public_result is not None and cernet_result is not None:
            break

    chosen_speed: Optional[float] = None
    node_label = "测速失败"

    if public_result and cernet_result:
        pub_name, pub_spd = public_result
        cer_name, cer_spd = cernet_result
        # 典型高校校园网特征：教育网内网（如南京大学）飙到 > 80 Mbps，但出校公网只有 20~40 Mbps
        if cer_spd > pub_spd * 2.2 and cer_spd >= 70.0:
            chosen_speed = pub_spd
            node_label = f"{pub_name}（已避开校园网内网虚高）"
        elif pub_spd < 4.0 and cer_spd >= 10.0:
            # 若公网节点受海外链路或限速影响异常偏低，优先相信国内直连节点
            chosen_speed = cer_spd
            node_label = cer_name
        else:
            # 家庭宽带或普通网络：取两者较稳妥的中等偏保守值
            chosen_speed = round(min(pub_spd, cer_spd) * 0.6 + max(pub_spd, cer_spd) * 0.4, 1)
            node_label = "国内双节点交叉校准"
    elif cernet_result:
        node_label, chosen_speed = cernet_result
    elif public_result:
        node_label, chosen_speed = public_result

    # 若测速瞬间物理网卡原本就有活跃串流流量（例如正在用 UU 远程），加回 80% 避免低估总上传能力
    if chosen_speed is not None and baseline_tx >= 1.5:
        chosen_speed = round(chosen_speed + baseline_tx * 0.8, 1)

    return {
        "upload_mbps": chosen_speed,
        "node_label": node_label,
        "baseline_tx_mbps": baseline_tx,
    }


class LiveMonitor:
    """后台盯梢器：极低开销持续采样延迟、抖动、丢包与物理网卡实时上传速度。"""

    def __init__(self, max_points: int = 20) -> None:
        self._session = _make_session()
        self._endpoint_url = RTT_ENDPOINTS[0][1]
        self._warmed = False
        self._rtt_history: Deque[Optional[float]] = deque(maxlen=max_points)
        self._loss_history: Deque[int] = deque(maxlen=max_points)
        self._last_nic_bytes: Optional[int] = None
        self._last_nic_time: Optional[float] = None
        self._last_nic_name: Optional[str] = None

    def _pick_endpoint(self) -> None:
        for _, url in RTT_ENDPOINTS:
            try:
                r = self._session.get(url, timeout=1.5)
                if r.status_code < 500:
                    # 复用连接再预热一次，避免首包冷启动抖动
                    self._session.get(url, timeout=1.5)
                    self._endpoint_url = url
                    self._warmed = True
                    return
            except Exception:
                continue

    def _sample_live_tx(self, nic_name: Optional[str]) -> Optional[float]:
        if not nic_name:
            return None
        counters = psutil.net_io_counters(pernic=True)
        if nic_name not in counters:
            return None
        now = time.perf_counter()
        cur_bytes = counters[nic_name].bytes_sent
        if self._last_nic_name != nic_name or self._last_nic_bytes is None or self._last_nic_time is None:
            self._last_nic_name = nic_name
            self._last_nic_bytes = cur_bytes
            self._last_nic_time = now
            return 0.0
        dt = max(0.2, now - self._last_nic_time)
        delta = max(0, cur_bytes - self._last_nic_bytes)
        self._last_nic_bytes = cur_bytes
        self._last_nic_time = now
        return round((delta * 8.0) / dt / 1_000_000.0, 2)

    def tick(self, nic_name: Optional[str]) -> Dict[str, object]:
        if not self._warmed:
            self._pick_endpoint()

        rtt: Optional[float] = None
        t0 = time.perf_counter()
        try:
            r = self._session.get(self._endpoint_url, timeout=1.8)
            if r.status_code < 500:
                rtt = round((time.perf_counter() - t0) * 1000.0, 1)
        except Exception:
            self._warmed = False

        self._rtt_history.append(rtt)
        self._loss_history.append(0 if rtt is not None else 1)

        valid = [v for v in self._rtt_history if v is not None]
        recent_valid = valid[-8:]
        ping_avg = round(statistics.median(recent_valid), 1) if recent_valid else None
        if len(recent_valid) >= 2:
            diffs = [abs(recent_valid[i] - recent_valid[i - 1]) for i in range(1, len(recent_valid))]
            jitter = round(sum(diffs) / len(diffs), 1)
        else:
            jitter = 0.0

        loss_pct = round((sum(self._loss_history) / len(self._loss_history)) * 100.0, 1)
        live_tx_mbps = self._sample_live_tx(nic_name)

        return {
            "current_rtt": rtt,
            "ping_ms": ping_avg,
            "jitter_ms": jitter,
            "loss_pct": loss_pct,
            "live_tx_mbps": live_tx_mbps,
            "history_rtt": list(self._rtt_history),
        }
