"""标准流编码配置。"""

from __future__ import annotations

import sys


def force_utf8_stdio() -> None:
    """将标准输出与错误输出切换为 UTF-8，避免非 ASCII 文本在旧代码页下输出失败。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            reconfigure = getattr(stream, "reconfigure", None)
            if reconfigure is not None:
                reconfigure(encoding="utf-8", errors="replace", newline="")
        except (AttributeError, ValueError):
            pass
