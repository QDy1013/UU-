"""UU 码率参谋 —— 轻量 Windows 桌面入口（Python + 系统自带 WebView2）。"""

from __future__ import annotations

import ctypes
import datetime
import os
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Optional

import webview

from advisor.network_probe import LiveMonitor, measure_rtt_jitter_loss, measure_upload_bandwidth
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

        self._last_metrics: Dict[str, object] = {
            "upload_mbps": None,
            "ping_ms": None,
            "jitter_ms": None,
            "loss_pct": None,
            "node_label": "待测速",
        }
        self._last_health: Optional[Dict[str, object]] = None

    def attach_tray(self, tray_icon) -> None:
        self._tray = tray_icon

    def get_health(self) -> Dict[str, object]:
        self._last_health = collect_system_health()
        return self._last_health

    def recompute_recommendation(self, peer_profile: str = "wifi") -> Dict[str, object]:
        proxy_warn = bool(self._last_health and self._last_health.get("route", {}).get("proxy_warning"))
        rec = recommend_stream_settings(
            upload_mbps=self._last_metrics.get("upload_mbps"),
            ping_ms=self._last_metrics.get("ping_ms"),
            jitter_ms=self._last_metrics.get("jitter_ms"),
            loss_pct=self._last_metrics.get("loss_pct"),
            peer_profile=peer_profile,
            proxy_warning=proxy_warn,
        )
        return rec.to_dict()

    def run_full_scan(self, peer_profile: str = "wifi") -> Dict[str, object]:
        """执行完整一键体检：防翻车硬件/代理检查 + 延迟抖动丢包 + 稳态上传带宽测速。"""
        with self._scan_lock:
            health = collect_system_health()
            self._last_health = health
            primary_nic = health.get("route", {}).get("primary_nic")
            proxy_warn = bool(health.get("route", {}).get("proxy_warning"))

            # 先测空载真实延迟/抖动/丢包，再测上传带宽，避免上传把延迟顶高互相干扰
            rtt_res = measure_rtt_jitter_loss(samples_per_host=4, timeout=2.0)
            up_res = measure_upload_bandwidth(primary_nic=primary_nic)

            self._last_metrics = {
                "upload_mbps": up_res.get("upload_mbps"),
                "ping_ms": rtt_res.get("ping_ms"),
                "jitter_ms": rtt_res.get("jitter_ms"),
                "loss_pct": rtt_res.get("loss_pct"),
                "node_label": up_res.get("node_label") or "国内节点",
                "baseline_tx_mbps": up_res.get("baseline_tx_mbps", 0.0),
            }

            rec = recommend_stream_settings(
                upload_mbps=self._last_metrics["upload_mbps"],
                ping_ms=self._last_metrics["ping_ms"],
                jitter_ms=self._last_metrics["jitter_ms"],
                loss_pct=self._last_metrics["loss_pct"],
                peer_profile=peer_profile,
                proxy_warning=proxy_warn,
            )

            return {
                "metrics": self._last_metrics,
                "health": health,
                "recommendation": rec.to_dict(),
                "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
            }

    def monitor_tick(self, peer_profile: str = "wifi") -> Dict[str, object]:
        """后台盯梢单次采样：低开销测延迟/抖动/实时上传，出现显著波动时提示降码率。"""
        self._tick_count += 1
        health_update = None
        if self._last_health is None or self._tick_count % 5 == 0:
            self._last_health = collect_system_health()
            health_update = self._last_health

        primary_nic = (self._last_health or {}).get("route", {}).get("primary_nic")
        proxy_warn = bool((self._last_health or {}).get("route", {}).get("proxy_warning"))

        sample = self._monitor.tick(primary_nic)
        ping_ms = sample["ping_ms"]
        jitter_ms = sample["jitter_ms"]
        loss_pct = sample["loss_pct"]

        # 若尚未跑过上传测速，只更新延迟显示，不覆盖上传为空的推荐
        rec_dict = None
        alert_message = ""
        alert_level = "warn"

        if self._last_metrics.get("upload_mbps") is not None:
            self._last_metrics["ping_ms"] = ping_ms
            self._last_metrics["jitter_ms"] = jitter_ms
            self._last_metrics["loss_pct"] = loss_pct

            rec = recommend_stream_settings(
                upload_mbps=self._last_metrics["upload_mbps"],
                ping_ms=ping_ms,
                jitter_ms=jitter_ms,
                loss_pct=loss_pct,
                peer_profile=peer_profile,
                proxy_warning=proxy_warn,
            )
            rec_dict = rec.to_dict()

            if loss_pct is not None and loss_pct >= 5.0:
                alert_level = "danger"
                alert_message = f"检测到明显丢包（{loss_pct:.0f}%），建议把码率暂降至 {rec.bitrate_mbps} Mbps / {rec.fps} 帧"
            elif jitter_ms is not None and jitter_ms >= 18.0:
                alert_level = "warn"
                alert_message = f"检测到网络抖动升高（{jitter_ms:.1f} ms），建议把码率调至 {rec.bitrate_mbps} Mbps 保流畅"
            elif ping_ms is not None and ping_ms >= 90.0:
                alert_level = "warn"
                alert_message = f"当前往返延迟偏高（{ping_ms:.0f} ms），建议控制码率在 {rec.bitrate_mbps} Mbps 内"

            # 出现明显波动且超过冷却时间，发一条克制的系统托盘提醒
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
            "recommendation": rec_dict,
            "health": health_update,
            "alert_message": alert_message,
            "alert_level": alert_level,
        }


def _start_tray(window: webview.Window, api: StreamAdvisorApi):
    """在后台线程启动极简系统托盘图标（可选，失败时静默降级）。"""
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
        width=480,
        height=760,
        min_size=(420, 620),
        resizable=True,
        background_color="#F5F6F8",
        text_select=False,
    )

    tray_holder = [None]

    def on_started():
        tray_holder[0] = _start_tray(window, api)

    def on_closed():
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
