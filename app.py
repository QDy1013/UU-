"""UU 码率参谋 —— 轻量 Windows 桌面入口（支持单端测速 + 扫码双端端到端精测 + 跨网口令同步）。"""

from __future__ import annotations

import ctypes
import datetime
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Optional

import webview

from advisor.network_probe import LiveMonitor, measure_rtt_jitter_loss, measure_upload_bandwidth
from advisor.pair_server import PairSpeedServer, generate_qr_svg
from advisor.recommender import recommend_stream_settings
from advisor.system_health import collect_system_health

# pythonw.exe 无控制台运行时 stdout/stderr 为 None，提前重定向防止第三方库写日志崩溃
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

APP_DIR = Path(__file__).resolve().parent
WEB_DIR = APP_DIR / "web"
ICON_PATH = APP_DIR / "assets" / "icon.ico"
PNG_ICON_PATH = APP_DIR / "assets" / "icon.png"


def _enable_high_dpi() -> None:
    """开启 Windows 高分屏感知，确保 2K/4K 屏幕下文字与细线清晰锐利。"""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class StreamAdvisorApi:
    """暴露给前端页面的本地桌面 API（pywebview js_api）。"""

    def __init__(self) -> None:
        self._scan_lock = threading.Lock()
        self._monitor = LiveMonitor(max_points=20)
        self._tray = None
        self._last_notify_ts = 0.0
        self._tick_count = 0
        self._current_peer_profile = "wifi"

        self._last_metrics: Dict[str, object] = {
            "upload_mbps": None,
            "ping_ms": None,
            "jitter_ms": None,
            "loss_pct": None,
            "bufferbloat_ms": None,
            "loaded_ping_ms": None,
            "probe_ip": None,
            "node_label": "待测速",
            "rtt_source": "",
        }
        self._last_health: Optional[Dict[str, object]] = None

        # 双端实测状态（来自同网扫码直测，或跨网口令同步）
        self._tablet_report: Optional[Dict[str, object]] = None
        self._tablet_report_seq: int = 0

        self._pair_server = PairSpeedServer(
            tablet_html_path=WEB_DIR / "tablet.html",
            on_report=self._handle_tablet_report,
            get_status=self._get_pair_status_snapshot,
        )
        self._pair_server.start()

    def attach_tray(self, tray_icon) -> None:
        self._tray = tray_icon

    def shutdown(self) -> None:
        self._pair_server.stop()

    def _build_recommendation(self, peer_profile: Optional[str] = None) -> Dict[str, object]:
        prof = peer_profile or self._current_peer_profile
        proxy_warn = bool(self._last_health and self._last_health.get("route", {}).get("proxy_warning"))
        rec = recommend_stream_settings(
            upload_mbps=self._last_metrics.get("upload_mbps"),
            ping_ms=self._last_metrics.get("ping_ms"),
            jitter_ms=self._last_metrics.get("jitter_ms"),
            loss_pct=self._last_metrics.get("loss_pct"),
            peer_profile=prof,
            proxy_warning=proxy_warn,
            bufferbloat_ms=self._last_metrics.get("bufferbloat_ms"),
            tablet_report=self._tablet_report,
        )
        return rec.to_dict()

    def _get_pair_status_snapshot(self) -> Dict[str, object]:
        return {
            "ok": True,
            "metrics": self._last_metrics,
            "recommendation": self._build_recommendation(),
            "tablet_report": self._tablet_report,
        }

    def _handle_tablet_report(self, payload: Dict[str, object]) -> Dict[str, object]:
        """收到平板端直连测速结果时，立刻记录并重算最终最优推荐。"""
        self._tablet_report = {
            "mode": "direct",
            "throughput_mbps": payload.get("throughput_mbps"),
            "rtt_ms": payload.get("rtt_ms"),
            "jitter_ms": payload.get("jitter_ms"),
            "loss_pct": payload.get("loss_pct"),
            "bufferbloat_ms": payload.get("bufferbloat_ms"),
            "refresh_hz": payload.get("refresh_hz"),
            "screen_res": payload.get("screen_res"),
            "device_label": payload.get("device_label") or "平板",
            "client_ip": payload.get("client_ip") or "",
            "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
        }
        self._tablet_report_seq += 1
        rec = self._build_recommendation()
        return {
            "ok": True,
            "recommendation": rec,
            "tablet_report": self._tablet_report,
        }

    PUBLIC_TABLET_TEST_URL = "https://qdy1013.github.io/UU-/tablet.html"

    def get_pair_info(self) -> Dict[str, object]:
        """返回供平板扫码直连的本机地址、SVG 二维码以及外出跨网测速页二维码。"""
        if self._last_health is None:
            self._last_health = collect_system_health()
        primary_ip = (self._last_health or {}).get("route", {}).get("primary_ip")
        port = self._pair_server.port
        url = f"http://{primary_ip}:{port}" if (primary_ip and port) else ""
        qr_svg = generate_qr_svg(url) if url else ""
        remote_qr_svg = generate_qr_svg(self.PUBLIC_TABLET_TEST_URL)
        return {
            "url": url,
            "qr_svg": qr_svg,
            "remote_url": self.PUBLIC_TABLET_TEST_URL,
            "remote_qr_svg": remote_qr_svg,
            "port": port,
            "tablet_report": self._tablet_report,
            "seq": self._tablet_report_seq,
        }

    def poll_tablet_report(self, last_seq: int = 0) -> Dict[str, object]:
        """前端低开销轮询：若平板刚传回新实测数据，立即把新推荐推给桌面界面。"""
        if self._tablet_report_seq > last_seq and self._tablet_report is not None:
            return {
                "updated": True,
                "seq": self._tablet_report_seq,
                "tablet_report": self._tablet_report,
                "recommendation": self._build_recommendation(),
            }
        return {"updated": False, "seq": self._tablet_report_seq}

    def apply_remote_tablet_code(self, raw_input: str, peer_profile: str = "wifi") -> Dict[str, object]:
        """解析外出 5G 跨网测速口令（如 `24.6/32/5.4/0.0`）或纯下载速度数字（如 `25`）。"""
        self._current_peer_profile = peer_profile
        text = (raw_input or "").strip()
        nums = re.findall(r"\d+(?:\.\d+)?", text)
        if not nums:
            return {"ok": False, "error": "请输入平板实测下载速度（如 25）或粘贴同步口令（如 24.6/32/5.4/0）"}

        dl = float(nums[0])
        if dl <= 0.5 or dl > 2000:
            return {"ok": False, "error": "下载速度数值超出合理范围，请检查后重试"}

        rtt = float(nums[1]) if len(nums) >= 2 else 35.0
        jit = float(nums[2]) if len(nums) >= 3 else 6.0
        loss = float(nums[3]) if len(nums) >= 4 else 0.0

        self._tablet_report = {
            "mode": "paired_remote",
            "download_mbps": round(dl, 1),
            "rtt_ms": round(rtt, 1),
            "jitter_ms": round(jit, 1),
            "loss_pct": round(loss, 1),
            "device_label": "平板（跨网实测）",
            "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
        }
        self._tablet_report_seq += 1
        return {
            "ok": True,
            "seq": self._tablet_report_seq,
            "tablet_report": self._tablet_report,
            "recommendation": self._build_recommendation(peer_profile),
        }

    def clear_tablet_report(self, peer_profile: str = "wifi") -> Dict[str, object]:
        """清除平板实测数据，切回单端预设模式。"""
        self._current_peer_profile = peer_profile
        self._tablet_report = None
        self._tablet_report_seq += 1
        return {
            "ok": True,
            "seq": self._tablet_report_seq,
            "recommendation": self._build_recommendation(peer_profile),
        }

    def get_health(self) -> Dict[str, object]:
        self._last_health = collect_system_health()
        return self._last_health

    def recompute_recommendation(self, peer_profile: str = "wifi") -> Dict[str, object]:
        self._current_peer_profile = peer_profile
        # 用户主动切换底部四档接收端预设时，切回单端预设模式避免混淆
        self._tablet_report = None
        return self._build_recommendation(peer_profile)

    def run_full_scan(self, peer_profile: str = "wifi") -> Dict[str, object]:
        """执行完整一键体检：防翻车检查 + UU 真实机房/国内延迟抖动 + 稳态上传带宽测速。"""
        self._current_peer_profile = peer_profile
        with self._scan_lock:
            health = collect_system_health()
            self._last_health = health
            route = health.get("route", {})
            primary_nic = route.get("primary_nic")
            primary_ip = route.get("primary_ip")
            remote_peers = route.get("remote_peers") or []

            rtt_res = measure_rtt_jitter_loss(
                samples_per_host=6,
                timeout=1.6,
                remote_peers=remote_peers,
                primary_ip=primary_ip,
            )
            probe_ip = rtt_res.get("probe_ip")
            up_res = measure_upload_bandwidth(
                primary_nic=primary_nic,
                idle_ping_ms=rtt_res.get("ping_ms"),
                probe_ip=probe_ip,
                primary_ip=primary_ip,
            )

            rtt_src = str(rtt_res.get("rtt_source") or "")
            up_label = str(up_res.get("node_label") or "国内节点")
            combined_label = f"{rtt_src} · {up_label}" if rtt_src else up_label

            self._last_metrics = {
                "upload_mbps": up_res.get("upload_mbps"),
                "ping_ms": rtt_res.get("ping_ms"),
                "jitter_ms": rtt_res.get("jitter_ms"),
                "loss_pct": rtt_res.get("loss_pct"),
                "loaded_ping_ms": up_res.get("loaded_ping_ms"),
                "bufferbloat_ms": up_res.get("bufferbloat_ms"),
                "probe_ip": probe_ip,
                "node_label": combined_label,
                "rtt_source": rtt_src,
                "baseline_tx_mbps": up_res.get("baseline_tx_mbps", 0.0),
            }

            return {
                "metrics": self._last_metrics,
                "health": health,
                "recommendation": self._build_recommendation(peer_profile),
                "tablet_report": self._tablet_report,
                "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
            }

    def monitor_tick(self, peer_profile: str = "wifi") -> Dict[str, object]:
        """后台盯梢单次采样：低开销测延迟/抖动/实时上传，出现显著波动时提示降码率。"""
        self._current_peer_profile = peer_profile
        self._tick_count += 1
        health_update = None
        if self._last_health is None or self._tick_count % 5 == 0:
            self._last_health = collect_system_health()
            health_update = self._last_health

        route = (self._last_health or {}).get("route", {})
        primary_nic = route.get("primary_nic")
        primary_ip = route.get("primary_ip")
        probe_ip = self._last_metrics.get("probe_ip")
        if not probe_ip and route.get("remote_peers"):
            probe_ip = route["remote_peers"][0]

        sample = self._monitor.tick(primary_nic, probe_ip=probe_ip, primary_ip=primary_ip)
        ping_ms = sample["ping_ms"]
        jitter_ms = sample["jitter_ms"]
        loss_pct = sample["loss_pct"]

        rec_dict = None
        alert_message = ""
        alert_level = "warn"

        if self._last_metrics.get("upload_mbps") is not None or self._tablet_report is not None:
            if self._tablet_report is None:
                self._last_metrics["ping_ms"] = ping_ms
                self._last_metrics["jitter_ms"] = jitter_ms
                self._last_metrics["loss_pct"] = loss_pct

            rec_dict = self._build_recommendation(peer_profile)
            b_val = rec_dict["bitrate_mbps"]
            f_val = rec_dict["fps"]

            if loss_pct is not None and loss_pct >= 5.0:
                alert_level = "danger"
                alert_message = f"检测到明显丢包（{loss_pct:.0f}%），建议把码率暂降至 {b_val} Mbps / {f_val} 帧"
            elif jitter_ms is not None and jitter_ms >= 18.0:
                alert_level = "warn"
                alert_message = f"检测到网络抖动升高（{jitter_ms:.1f} ms），建议把码率调至 {b_val} Mbps 保流畅"
            elif ping_ms is not None and ping_ms >= 90.0:
                alert_level = "warn"
                alert_message = f"当前往返延迟偏高（{ping_ms:.0f} ms），建议控制码率在 {b_val} Mbps 内"

            now = time.time()
            if alert_message and self._tray is not None and (now - self._last_notify_ts) > 90.0:
                self._last_notify_ts = now
                try:
                    self._tray.notify(alert_message, "UU 码率参谋 · 网络波动提醒")
                except Exception:
                    pass

        return {
            "ping_ms": ping_ms,
            "jitter_ms": jitter_ms,
            "loss_pct": loss_pct,
            "live_tx_mbps": sample["live_tx_mbps"],
            "history_rtt": sample["history_rtt"],
            "target_label": sample.get("target_label", ""),
            "recommendation": rec_dict,
            "health": health_update,
            "alert_message": alert_message,
            "alert_level": alert_level,
        }


def _start_tray(window: webview.Window, api: StreamAdvisorApi):
    """在后台线程启动极简系统托盘图标（失败时静默降级）。"""
    try:
        import pystray
        from PIL import Image

        if PNG_ICON_PATH.exists():
            image = Image.open(PNG_ICON_PATH)
        else:
            image = Image.new("RGB", (64, 64), (37, 99, 235))

        def on_show(icon, item):
            try:
                window.restore()
                window.show()
            except Exception:
                pass

        def on_quit(icon, item):
            api.shutdown()
            try:
                icon.stop()
            except Exception:
                pass
            try:
                window.destroy()
            except Exception:
                os._exit(0)

        menu = pystray.Menu(
            pystray.MenuItem("显示主窗口", on_show, default=True),
            pystray.MenuItem("退出", on_quit),
        )
        tray = pystray.Icon("uu_stream_advisor", image, "UU 码率参谋", menu)
        api.attach_tray(tray)
        threading.Thread(target=tray.run, daemon=True).start()
        return tray
    except Exception:
        return None


def main() -> None:
    _enable_high_dpi()
    api = StreamAdvisorApi()

    index_file = WEB_DIR / "index.html"
    window = webview.create_window(
        title="UU 码率参谋",
        url=index_file.as_uri(),
        js_api=api,
        width=1020,
        height=735,
        min_size=(460, 620),
        resizable=True,
        background_color="#F5F6F8",
        text_select=False,
    )

    tray_holder = [None]

    def on_started():
        tray_holder[0] = _start_tray(window, api)

    def on_closed():
        api.shutdown()
        if tray_holder[0] is not None:
            try:
                tray_holder[0].stop()
            except Exception:
                pass

    window.events.closed += on_closed

    webview.start(
        func=on_started,
        gui="edgechromium" if sys.platform == "win32" else None,
        debug=False,
        icon=str(ICON_PATH) if ICON_PATH.exists() else None,
    )


if __name__ == "__main__":
    main()
