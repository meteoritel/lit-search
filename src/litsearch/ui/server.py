"""仅监听本机回环地址的浏览器接口。"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import socket
import sys
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from threading import Thread
from typing import Callable

from .._version import __version__
from ..client import SearchClient
from ..http import Http, _reject_json_constant, _validate_json_unicode
from ..models import ConfigError, NetworkError, SearchCancelled, UsageError
from ..screening import Snapshot
from .views import DOWNLOADS, View, default_sort, search_plan
from .workspace import Conflict, Workspace

HOST = "127.0.0.1"
HEALTH = {"app": "litsearch", "version": __version__}
IMPORT_LIMIT = 32 * 1024 * 1024
FORM_LIMIT = 256 * 1024
ASSETS = {
    "papers.js": "text/javascript",
    "app.js": "text/javascript",
    "style.css": "text/css",
    "logo.svg": "image/svg+xml",
}


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"

    def __init__(
        self,
        *,
        cwd: Path,
        port: int | None = None,
        env: dict[str, str] | None = None,
        http: Http | None = None,
        auto_exit: bool = True,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.workspace = Workspace(
            cwd, dict(os.environ if env is None else env), port, http or Http(), clock
        )
        self.auto_exit = auto_exit
        self.token = secrets.token_urlsafe(32)
        assets = files(__package__).joinpath("assets")
        page = assets.joinpath("index.html").read_text(encoding="utf-8")
        self.home = page.replace("{{TOKEN}}", self.token).encode()
        self.assets = {
            "/" + name: (assets.joinpath(name).read_bytes(), mime) for name, mime in ASSETS.items()
        }
        super().__init__((HOST, self.workspace.config.ui_port), Handler)

    def server_bind(self) -> None:
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def service_actions(self) -> None:
        if self.auto_exit and self.workspace.expired():
            self.auto_exit = False
            Thread(target=self.shutdown, daemon=True).start()

    def server_close(self) -> None:
        self.workspace.close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server: LocalServer
    timeout = 15

    def log_message(self, format: str, *args: object) -> None:
        # URL 和请求体都不进入访问日志。
        pass

    def _send(self, body: bytes, mime: str, status: int = 200, filename: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'none'",
        )
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: dict, status: int = 200) -> None:
        self._send(
            json.dumps(payload, ensure_ascii=False, allow_nan=False).encode(), "application/json", status
        )

    def _authorized(self) -> bool:
        host = self.headers.get("Host")
        if host not in (f"{HOST}:{self.server.server_port}", f"localhost:{self.server.server_port}"):
            return False
        if len(self.headers.get_all("Host", [])) != 1:
            return False
        if self.command == "GET" and self.path in {"/", "/api/health", *self.server.assets}:
            return True
        if self.headers.get_all("Origin", []) not in ([], [f"http://{host}"]):
            return False
        if self.headers.get_all("Sec-Fetch-Site", []) not in ([], ["same-origin"]):
            return False
        token = self.headers.get("X-Litsearch-Token", "")
        return token.isascii() and secrets.compare_digest(token, self.server.token)

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def _handle(self) -> None:
        try:
            if not self._authorized():
                self._json({"error": "会话无效，请刷新页面"}, 403)
            elif self.command == "GET":
                self._get()
            else:
                self._post()
        except (UsageError, ConfigError) as exc:
            self._json({"error": str(exc)}, 400)
        except (Conflict, SearchCancelled) as exc:
            self._json({"error": str(exc)}, 409)
        except NetworkError as exc:
            self._json({"error": str(exc)}, 502)
        except (ConnectionError, TimeoutError):
            return
        except Exception:
            logging.exception("本机请求处理失败")
            self._json({"error": "处理失败，请检查日志"}, 500)

    def _get(self) -> None:
        server = self.server
        if self.path == "/api/health":
            self._json(HEALTH)
        elif self.path == "/":
            self._send(server.home, "text/html")
        elif self.path in server.assets:
            self._send(*server.assets[self.path])
        elif self.path == "/api/bootstrap":
            self._json({**HEALTH, "port": server.server_port, **server.workspace.bootstrap()})
        elif match := re.fullmatch(r"/api/jobs/([a-f0-9]+)", self.path):
            self._json(server.workspace.job_state(match[1]))
        else:
            self._json({"error": "地址不存在"}, 404)

    def _post(self) -> None:
        lengths = self.headers.get_all("Content-Length", [])
        if (
            "Transfer-Encoding" in self.headers
            or len(lengths) != 1
            or not re.fullmatch(r"[0-9]{1,12}", lengths[0])
        ):
            raise UsageError("需要明确的请求长度")
        size = int(lengths[0])
        limit = IMPORT_LIMIT if self.path == "/api/snapshot/import" else FORM_LIMIT
        if size > limit:
            self._json({"error": f"请求超过 {limit // 1024} KiB 上限"}, 413)
            return
        try:
            body = json.loads(
                self.rfile.read(size).decode("utf-8-sig") if size else "{}",
                parse_constant=_reject_json_constant,
            )
            _validate_json_unicode(body)
        except (ValueError, RecursionError) as exc:
            raise UsageError("需要合法的 UTF-8 JSON") from exc
        if not isinstance(body, dict):
            raise UsageError("请求必须是 JSON 对象")

        workspace = self.server.workspace
        path = self.path
        if path == "/api/config":
            self._json(workspace.configure(body))
        elif path in ("/api/ping", "/api/client/leave"):
            workspace.heartbeat(body.get("client_id", ""), leave=path == "/api/client/leave")
            self._json({"ok": True})
        elif path == "/api/shutdown":
            self._json({"ok": True})
            self.server.shutdown()
        elif path in ("/api/search", "/api/explain"):
            plan = search_plan(body, workspace.config)
            if path == "/api/explain":
                self._json(SearchClient(workspace.config).explain(plan))
            else:
                view = View.parse({**body, **asdict(plan)}, sort=plan.sort)
                self._json({"job_id": workspace.start(plan, view)}, 202)
        elif match := re.fullmatch(r"/api/jobs/([a-f0-9]+)/cancel", path):
            self._json(workspace.job_state(match[1], cancel=True))
        elif path == "/api/snapshot/import":
            self._json(workspace.load(Snapshot.from_dict(body)))
        elif path in ("/api/screen", "/api/enrich", "/api/export"):
            snapshot = workspace.current(body.get("snapshot_id"))
            view = View.parse(body, sort=default_sort(snapshot))
            if path == "/api/screen":
                self._json(view.display(snapshot))
            elif path == "/api/enrich":
                self._json(workspace.enrich(snapshot, body.get("ids", []), view))
            else:
                fmt = body.get("format")
                if not isinstance(fmt, str) or fmt not in DOWNLOADS:
                    raise UsageError("不支持的下载格式")
                name, mime = DOWNLOADS[fmt]
                self._send(view.download(snapshot, fmt), mime, filename=name)
        else:
            self._json({"error": "地址不存在"}, 404)
