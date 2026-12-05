"""电脑端内置轻量双端测速服务端：供平板浏览器扫码直连，测「电脑 -> 平板」真实端到端链路。"""

from __future__ import annotations

import io
import json
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, Optional
from urllib.parse import parse_qs, urlparse

try:
    import segno
except ImportError:
    segno = None


def generate_qr_svg(url: str) -> str:
    """用本地 segno 生成清爽无外网依赖的内联 SVG 二维码。"""
    if segno is None or not url:
        return ""
    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=4, border=1, dark="#1A1D23", light="#FFFFFF", xmldecl=False, svgclass="qr-svg")
    return buf.getvalue().decode("utf-8")


class PairSpeedServer:
    """后台线程运行的轻量 HTTP 测速服务（零额外框架依赖，内存开销 < 2 MB）。"""

    def __init__(
        self,
        tablet_html_path: Path,
        on_report: Callable[[Dict[str, object]], Dict[str, object]],
        get_status: Callable[[], Dict[str, object]],
        port_start: int = 18920,
    ) -> None:
        self._tablet_html_path = tablet_html_path
        self._on_report = on_report
        self._get_status = get_status
        self._port_start = port_start
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.port: Optional[int] = None

    def start(self) -> Optional[int]:
        if self._server is not None:
            return self.port

        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:
                # 静默模式，避免刷日志影响性能
                return

            def _send_cors(self) -> None:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")

            def _send_json(self, data: Dict[str, object], status: int = HTTPStatus.OK) -> None:
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self._send_cors()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self) -> None:
                self.send_response(HTTPStatus.NO_CONTENT)
                self._send_cors()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                path = parsed.path

                if path in ("/", "/index.html", "/tablet"):
                    try:
                        html = parent._tablet_html_path.read_bytes()
                    except Exception:
                        self._send_json({"error": "tablet page not found"}, HTTPStatus.NOT_FOUND)
                        return
                    self.send_response(HTTPStatus.OK)
                    self._send_cors()
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.end_headers()
                    self.wfile.write(html)
                    return

                if path == "/api/ping":
                    self._send_json({"ok": True, "ts": time.time()})
                    return

                if path == "/api/status":
                    self._send_json(parent._get_status())
                    return

                if path == "/api/stream":
                    # 电脑 -> 平板 真实单向测试流（模拟游戏视频流方向）
                    qs = parse_qs(parsed.query)
                    try:
                        duration = float(qs.get("seconds", ["3.0"])[0])
                    except ValueError:
                        duration = 3.0
                    duration = max(1.0, min(6.0, duration))

                    self.send_response(HTTPStatus.OK)
                    self._send_cors()
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()

                    chunk = b"\x5a" * (64 * 1024)  # 64 KB
                    chunk_hdr = f"{len(chunk):X}\r\n".encode("ascii")
                    deadline = time.perf_counter() + duration
                    max_bytes = 512 * 1024 * 1024
                    sent = 0
                    try:
                        while time.perf_counter() < deadline and sent < max_bytes:
                            self.wfile.write(chunk_hdr)
                            self.wfile.write(chunk)
                            self.wfile.write(b"\r\n")
                            sent += len(chunk)
                        self.wfile.write(b"0\r\n\r\n")
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        pass
                    return

                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path == "/api/report":
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        raw = self.rfile.read(min(length, 65536))
                        payload = json.loads(raw.decode("utf-8")) if raw else {}
                    except Exception:
                        self._send_json({"error": "invalid json"}, HTTPStatus.BAD_REQUEST)
                        return

                    payload["client_ip"] = self.client_address[0]
                    result = parent._on_report(payload)
                    self._send_json(result)
                    return

                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

        for port in range(self._port_start, self._port_start + 15):
            try:
                srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
                srv.daemon_threads = True
                self._server = srv
                self.port = port
                self._thread = threading.Thread(target=srv.serve_forever, daemon=True)
                self._thread.start()
                return port
            except OSError:
                continue
        return None

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
            self.port = None
