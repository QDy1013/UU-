"""无黑框双击启动入口（Windows 双击 .pyw 默认由 pythonw/pyw 静默运行）。"""

import ctypes
import os
import sys
import tempfile
import traceback
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
os.chdir(BASE_DIR)

if __name__ == "__main__":
    try:
        from app import main

        main()
    except Exception:
        err_text = traceback.format_exc()
        log_path = Path(tempfile.gettempdir()) / "uu_stream_advisor_error.log"
        try:
            log_path.write_text(err_text, encoding="utf-8")
        except Exception:
            pass
        try:
            ctypes.windll.user32.MessageBoxW(
                0,
                f"UU 码率参谋启动失败，错误已保存到：\n{log_path}\n\n{err_text[:600]}",
                "UU 码率参谋 · 启动异常",
                0x10,
            )
        except Exception:
            pass
