"""本地文献工作台入口。"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import webbrowser
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from .._stdio import force_utf8_stdio
from ..config import load_config, user_config_path
from .server import HOST, LocalServer


def existing_instance(port: int) -> bool:
    if not port:
        return False
    connection = HTTPConnection(HOST, port, timeout=1)
    try:
        connection.request("GET", "/api/health")
        response = connection.getresponse()
        if response.status == 200:
            identity = json.loads(response.read(1024))
            return (
                isinstance(identity, dict)
                and identity.get("app") == "litsearch"
                and isinstance(identity.get("version"), str)
            )
    except (OSError, HTTPException, ValueError):
        # 端口是否可用以 bind 为准。
        return False
    finally:
        connection.close()
    return False


def _open(port: int, browser: bool) -> None:
    address = f"http://{HOST}:{port}/"
    if sys.stdout is not None:
        print(address, flush=True)
    if browser and not webbrowser.open(address):
        raise RuntimeError(f"无法打开浏览器，请使用 --no-browser 启动并访问 {address}")


def main(argv: list[str] | None = None) -> int:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(prog="litsearch-ui", description=__doc__)
    parser.add_argument("--port", type=int, help="监听端口，0 表示自动分配")
    parser.add_argument("--no-browser", action="store_true", help="不打开浏览器")
    parser.add_argument("--no-auto-exit", action="store_true", help="关闭标签页后继续运行")
    args = parser.parse_args(argv)
    path = user_config_path()
    log = (path.parent if path else Path.home()) / "litsearch-ui.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(filename=log, encoding="utf-8", format="%(asctime)s %(message)s")
        cwd = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
        port = load_config(cwd, port=args.port).ui_port
        if existing_instance(port):
            _open(port, not args.no_browser)
            return 0
        try:
            server = LocalServer(cwd=cwd, port=args.port, auto_exit=not args.no_auto_exit)
        except OSError as exc:
            if existing_instance(port):
                _open(port, not args.no_browser)
                return 0
            raise RuntimeError(
                f"端口 {port} 已被占用或无法监听。请使用 --port 0 或修改配置文件 [ui] 的 port。"
            ) from exc
        with server:
            _open(server.server_port, not args.no_browser)
            server.serve_forever(poll_interval=0.25)
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        logging.exception("启动失败")
        message = f"{exc}\n日志位于 {log}"
        if sys.platform == "win32" and sys.stderr is None:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "litsearch", 0x10)
        else:
            print(message, file=sys.stderr)
        return 1
