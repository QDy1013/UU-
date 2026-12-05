"""真实网络探针：UU 机房 TLS 直测、空载/负载延迟膨胀(Bufferbloat)、稳态上传与低开销盯梢。"""

from __future__ import annotations

import socket
import ssl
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
UPLOAD_ENDPOINTS: List[Dict[str, str]] = [
    {
        "name": "公网测速节点",
        "url": "https://speed.cloudflare.com/__up",
        "kind": "public",
    },
    {
        "name": "国内高校直连节点",
        "url": "http://test.nju.edu.cn/backend/empty.php",
        "kind": "cernet",
    },
    {
        "name": "国内高校 HTTPS 节点",
        "url": "https://test.nju.edu.cn/backend/empty.php",
        "kind": "cernet",
    },
]


def _make_session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"User-Agent": "UU-Stream-Advisor/2.0"})
    return s


def _probe_tls_once(
    ip: str,
    primary_ip: Optional[str] = None,
    timeout: float = 1.6,
    ctx: Optional[ssl.SSLContext] = None,
) -> Optional[float]:
    """向目标 IP:443 发一次 TLS 握手，按 TLSv1.3=1RTT / TLSv1.2=2RTT 换算真实单次往返延迟（ms）。"""
    ssl_ctx = ctx or ssl._create_unverified_context()
    try:
        kwargs = {"timeout": timeout}
        if primary_ip:
            kwargs["source_address"] = (primary_ip, 0)
        raw = socket.create_connection((ip, 443), **kwargs)
        t0 = time.perf_counter()
        tls = ssl_ctx.wrap_socket(raw, server_hostname=ip)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        ver = tls.version() or ""
        tls.close()
        divisor = 1.0 if ver == "TLSv1.3" else 2.0
        return elapsed_ms / divisor
    except Exception:
        return None


def _measure_uu_peer_tls_rtt(
    remote_peers: List[str],
    primary_ip: Optional[str] = None,
    samples: int = 6,
    timeout: float = 1.6,
) -> Optional[Dict[str, object]]:
    """直连当前远程串流正在使用的真实机房 IP（443 端口），测真实跨省 RTT/抖动/丢包。"""
    if not remote_peers:
        return None
    ctx = ssl._create_unverified_context()

    for ip in remote_peers[:2]:
        # 预热建连验证该 IP 443 支持 TLS
        if _probe_tls_once(ip, primary_ip=primary_ip, timeout=timeout, ctx=ctx) is None:
            continue

        rtts: List[float] = []
        failed = 0
        for _ in range(samples):
            val = _probe_tls_once(ip, primary_ip=primary_ip, timeout=timeout, ctx=ctx)
            if val is not None:
                rtts.append(val)
            else:
                failed += 1
            time.sleep(0.05)

        if rtts:
            ping_ms = round(statistics.median(rtts), 1)
            # 用四分位距与相邻差值综合衡量抖动，避免单点极端毛刺掩盖常态，同时捕捉高频抖动
            if len(rtts) >= 2:
                diffs = [abs(rtts[i] - rtts[i - 1]) for i in range(1, len(rtts))]
                jitter_ms = round(sum(diffs) / len(diffs), 1)
            else:
                jitter_ms = 0.0
            loss_pct = round((failed / samples) * 100.0, 1)
            return {
                "ping_ms": ping_ms,
                "jitter_ms": jitter_ms,
                "loss_pct": loss_pct,
                "reachable": [f"远程机房 {ip}"],
                "rtt_source": f"直测远程机房 ({ip})",
                "probe_ip": ip,
            }
    return None


def measure_rtt_jitter_loss(
    samples_per_host: int = 6,
    timeout: float = 1.6,
    remote_peers: Optional[List[str]] = None,
    primary_ip: Optional[str] = None,
) -> Dict[str, object]:
    """优先直测当前远程串流真实机房 RTT；未连远程或不可达时回退国内高可用 204 节点。"""
    if remote_peers:
        uu_res = _measure_uu_peer_tls_rtt(remote_peers, primary_ip=primary_ip, samples=6, timeout=timeout)
        if uu_res is not None:
            return uu_res

    all_rtts: List[float] = []
    per_host_jitters: List[float] = []
    sent = 0
    failed = 0
    reachable_hosts: List[str] = []

    def probe_host(name: str, url: str) -> Tuple[List[float], int, int, str]:
        s = _make_session()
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
            "rtt_source": "网络不可达",
            "probe_ip": None,
        }

    ping_ms = round(statistics.median(all_rtts), 1)
    jitter_ms = round(sum(per_host_jitters) / len(per_host_jitters), 1) if per_host_jitters else 0.0
    loss_pct = round((failed / sent) * 100.0, 1) if sent > 0 else 0.0

    return {
        "ping_ms": ping_ms,
        "jitter_ms": jitter_ms,
        "loss_pct": loss_pct,
        "reachable": reachable_hosts,
        "rtt_source": "国内基准节点",
        "probe_ip": None,
    }


def _stream_upload_with_loaded_rtt(
    url: str,
    probe_ip: Optional[str] = None,
    primary_ip: Optional[str] = None,
    warmup: float = 0.45,
    measure: float = 2.2,
    workers: int = 2,
) -> Tuple[Optional[float], Optional[float]]:
    """多线程流式上传并同步测量「满载延迟（Loaded RTT）」，精准捕捉路由器排队膨胀（Bufferbloat）。"""
    t_start = time.perf_counter()
    t_measure_start = t_start + warmup
    t_end = t_measure_start + measure
    chunk = b"0" * (64 * 1024)

    counted = 0
    ok_workers = 0
    loaded_rtts: List[float] = []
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

    def loaded_rtt_probe():
        """在满载上传稳态期间同步打探测包，抓出满载时的真实延迟。"""
        time.sleep(warmup + 0.15)
        ctx = ssl._create_unverified_context()
        s = _make_session()
        fallback_url = RTT_ENDPOINTS[0][1]
        if not probe_ip:
            try:
                s.get(fallback_url, timeout=1.2)
            except Exception:
                pass
        while time.perf_counter() < t_end - 0.1:
            if probe_ip:
                val = _probe_tls_once(probe_ip, primary_ip=primary_ip, timeout=1.4, ctx=ctx)
            else:
                t0 = time.perf_counter()
                try:
                    rr = s.get(fallback_url, timeout=1.4)
                    val = (time.perf_counter() - t0) * 1000.0 if rr.status_code < 500 else None
                except Exception:
                    val = None
            if val is not None:
                with lock:
                    loaded_rtts.append(val)
            time.sleep(0.32)

    ts = [threading.Thread(target=worker, daemon=True) for _ in range(workers)]
    probe_t = threading.Thread(target=loaded_rtt_probe, daemon=True)
    for t in ts:
        t.start()
    probe_t.start()
    for t in ts:
        t.join(timeout=warmup + measure + 4.0)
    probe_t.join(timeout=1.5)

    if ok_workers == 0 or counted <= 0:
        return None, None

    speed_mbps = round((counted * 8.0) / measure / 1_000_000.0, 1)
    loaded_ping = round(statistics.median(loaded_rtts), 1) if loaded_rtts else None
    return speed_mbps, loaded_ping


def _sample_nic_tx_mbps(nic_name: Optional[str], duration: float = 0.5) -> float:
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


def measure_upload_bandwidth(
    primary_nic: Optional[str] = None,
    idle_ping_ms: Optional[float] = None,
    probe_ip: Optional[str] = None,
    primary_ip: Optional[str] = None,
) -> Dict[str, object]:
    """综合公网与国内直连节点测稳态上传带宽 + 负载延迟膨胀(Bufferbloat)。"""
    baseline_tx = _sample_nic_tx_mbps(primary_nic, duration=0.5)

    public_result: Optional[Tuple[str, float, Optional[float]]] = None
    cernet_result: Optional[Tuple[str, float, Optional[float]]] = None

    for ep in UPLOAD_ENDPOINTS:
        if ep["kind"] == "public" and public_result is not None:
            continue
        if ep["kind"] == "cernet" and cernet_result is not None:
            continue
        speed, loaded_ping = _stream_upload_with_loaded_rtt(
            ep["url"],
            probe_ip=probe_ip,
            primary_ip=primary_ip,
            warmup=0.45,
            measure=2.0,
            workers=2,
        )
        if speed is not None and speed > 0.3:
            if ep["kind"] == "public":
                public_result = (ep["name"], speed, loaded_ping)
            else:
                cernet_result = (ep["name"], speed, loaded_ping)
        if public_result is not None and cernet_result is not None:
            break

    chosen_speed: Optional[float] = None
    chosen_loaded_ping: Optional[float] = None
    node_label = "测速失败"

    if public_result and cernet_result:
        pub_name, pub_spd, pub_lping = public_result
        cer_name, cer_spd, cer_lping = cernet_result
        if cer_spd > pub_spd * 2.2 and cer_spd >= 70.0:
            chosen_speed = pub_spd
            chosen_loaded_ping = pub_lping or cer_lping
            node_label = "公网实测（已滤除校园网内网虚高）"
        elif pub_spd < 4.0 and cer_spd >= 10.0:
            chosen_speed = cer_spd
            chosen_loaded_ping = cer_lping
            node_label = cer_name
        else:
            chosen_speed = round(min(pub_spd, cer_spd) * 0.6 + max(pub_spd, cer_spd) * 0.4, 1)
            chosen_loaded_ping = pub_lping or cer_lping
            node_label = "国内双节点交叉校准"
    elif cernet_result:
        node_label, chosen_speed, chosen_loaded_ping = cernet_result
    elif public_result:
        node_label, chosen_speed, chosen_loaded_ping = public_result

    if chosen_speed is not None and baseline_tx >= 1.5:
        chosen_speed = round(chosen_speed + baseline_tx * 0.8, 1)

    bufferbloat_ms: Optional[float] = None
    if chosen_loaded_ping is not None and idle_ping_ms is not None:
        bufferbloat_ms = round(max(0.0, chosen_loaded_ping - idle_ping_ms), 1)

    return {
        "upload_mbps": chosen_speed,
        "node_label": node_label,
        "baseline_tx_mbps": baseline_tx,
        "loaded_ping_ms": chosen_loaded_ping,
        "bufferbloat_ms": bufferbloat_ms,
    }


class LiveMonitor:
    """后台盯梢器：优先直盯远程串流真实机房延迟（若未运行则回退国内 204）+ 实时网卡上传速度。"""

    def __init__(self, max_points: int = 24) -> None:
        self._session = _make_session()
        self._ssl_ctx = ssl._create_unverified_context()
        self._endpoint_url = RTT_ENDPOINTS[0][1]
        self._warmed = False
        self._rtt_history: Deque[Optional[float]] = deque(maxlen=max_points)
        self._loss_history: Deque[int] = deque(maxlen=max_points)
        self._last_nic_bytes: Optional[int] = None
        self._last_nic_time: Optional[float] = None
        self._last_nic_name: Optional[str] = None
        self._target_label = "国内基准节点"

    def _pick_endpoint(self) -> None:
        for name, url in RTT_ENDPOINTS:
            try:
                r = self._session.get(url, timeout=1.5)
                if r.status_code < 500:
                    self._session.get(url, timeout=1.5)
                    self._endpoint_url = url
                    self._target_label = name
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

    def tick(
        self,
        nic_name: Optional[str],
        probe_ip: Optional[str] = None,
        primary_ip: Optional[str] = None,
    ) -> Dict[str, object]:
        rtt: Optional[float] = None
        if probe_ip:
            val = _probe_tls_once(probe_ip, primary_ip=primary_ip, timeout=1.5, ctx=self._ssl_ctx)
            if val is not None:
                rtt = round(val, 1)
                self._target_label = f"直盯远程机房 ({probe_ip})"
        if rtt is None and not probe_ip:
            if not self._warmed:
                self._pick_endpoint()
            t0 = time.perf_counter()
            try:
                r = self._session.get(self._endpoint_url, timeout=1.6)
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
            "target_label": self._target_label,
        }
