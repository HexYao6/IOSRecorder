"""Entry point for the packaged (PyInstaller) Windows console executable."""
import sys
import traceback
from pathlib import Path

import server


def _fatal(exc):
    text = traceback.format_exc()
    log_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path.cwd()
    try:
        (log_dir / "console-error.log").write_text(text, encoding="utf-8")
    except OSError:
        pass
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None,
            "IOSRecorder 控制台启动失败：\n\n%s\n\n详情见同目录 console-error.log" % exc,
            "IOSRecorder 控制台",
            0x10,
        )


if __name__ == "__main__":
    try:
        sys.exit(server.main())
    except Exception as exc:  # noqa: BLE001
        _fatal(exc)
        sys.exit(1)
