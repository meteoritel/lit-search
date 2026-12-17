"""单个进程共享的任务、快照及标签页租期。"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Callable
from uuid import uuid4

from ..client import SearchClient
from ..config import load_config, preset_plan, save_user_config
from ..http import Http
from ..models import (
    Config,
    LitsearchError,
    QueryPlan,
    ScreeningRules,
    SearchCancelled,
    SearchProgress,
    UsageError,
)
from ..screening import Snapshot
from .views import ActiveSnapshot, View, defaults, form_values

GRACE = 15
HEARTBEAT_TIMEOUT = 300


class Conflict(LitsearchError):
    """另一项操作已更改了工作台状态。"""


@dataclass
class Job:
    job_id: str = field(default_factory=lambda: uuid4().hex)
    stop: Event = field(default_factory=Event)
    status: str = "running"
    progress: dict[str, SearchProgress] = field(default_factory=dict)
    result: dict | None = None
    error: str | None = None


class Workspace:
    def __init__(
        self,
        cwd: Path,
        env: dict[str, str],
        port: int | None,
        http: Http,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.cwd, self.env, self.port = cwd, env, port
        self.config = load_config(cwd, env, port=port)
        self.http = http
        self.lock = Lock()
        self.job: Job | None = None
        self.active: ActiveSnapshot | None = None
        self.enriching: Event | None = None
        self.clock = clock
        self.clients: dict[str, float] = {}
        self.idle_since: float | None = clock()

    def _settings(self) -> dict:
        cfg = self.config
        origins = {
            key: cfg.origins.get(key, "default") for key in ("api_keys.openalex", "mailto", "ui.port")
        }
        explicit = self.env.get("LITSEARCH_CONFIG")
        override = str((self.cwd / explicit).resolve()) if explicit else None
        masked = [
            key
            for key, origin in origins.items()
            if origin.startswith("env:") or origin in ("--port", override)
        ]
        return {
            "openalex_configured": bool(cfg.api_keys.get("openalex")),
            "mailto": cfg.mailto,
            "port": cfg.ui_port,
            "origins": origins,
            "overridden": masked,
        }

    def bootstrap(self) -> dict:
        with self.lock:
            sources = defaults(self.config)
            presets = {
                name: form_values(preset_plan(preset, sources, sort="hybrid"))
                for name, preset in self.config.presets.items()
            }
            return {
                "config": self._settings(),
                "sources": sources,
                "presets": presets,
                "snapshot": self.active.info() if self.active else None,
                "job_id": self.job.job_id if self.job and self.job.status == "running" else None,
            }

    def configure(self, body: dict) -> dict:
        if "port" in body and body["port"] is None:
            raise UsageError("端口必须为整数")
        if body.keys() - {"openalex_key", "clear_key", "mailto", "port"}:
            raise UsageError("未知设置项")
        with self.lock:
            save_user_config(**body, env=self.env)
            self.config = load_config(self.cwd, self.env, port=self.port)
            return self._settings()

    def heartbeat(self, client_id: str, *, leave: bool) -> None:
        if not isinstance(client_id, str) or not 1 <= len(client_id) <= 128:
            raise UsageError("需要有效的 client_id")
        with self.lock:
            if leave:
                self.clients.pop(client_id, None)
            else:
                self.clients[client_id] = self.clock()
            self._update_idle()

    def _update_idle(self) -> None:
        busy = self.enriching or (self.job and self.job.status == "running")
        if self.clients or busy:
            self.idle_since = None
        elif self.idle_since is None:
            self.idle_since = self.clock()

    def expired(self) -> bool:
        with self.lock:
            now = self.clock()
            self.clients = {
                key: seen for key, seen in self.clients.items() if now - seen < HEARTBEAT_TIMEOUT
            }
            self._update_idle()
            return self.idle_since is not None and now - self.idle_since >= GRACE

    def _cancel(self) -> None:
        if self.job and self.job.status == "running":
            self.job.stop.set()
            self.job.status = "cancelled"
        if self.enriching:
            self.enriching.set()

    def close(self) -> None:
        with self.lock:
            self._cancel()

    def start(self, plan: QueryPlan, view: View) -> str:
        with self.lock:
            self._cancel()
            self.job = job = Job()
            self._update_idle()
            Thread(target=self._capture, args=(job, self.config, plan, view), daemon=True).start()
            return job.job_id

    def _capture(self, job: Job, config: Config, plan: QueryPlan, view: View) -> None:
        def progress(update: SearchProgress) -> None:
            with self.lock:
                job.progress[update.source or update.stage] = update

        try:
            client = SearchClient(config, self.http, cancel_event=job.stop, on_progress=progress)
            active = ActiveSnapshot(client.capture(plan))
            result = view.display(active)
        except SearchCancelled:
            status, error = "cancelled", None
        except LitsearchError as exc:
            status, error = "failed", str(exc)
            for secret in config.api_keys.values():
                if secret:
                    error = error.replace(secret, "[redacted]")
        except Exception:
            logging.exception("检索任务异常")
            status, error = "failed", "检索任务异常，请检查日志"
        else:
            status, error = "completed", None
        with self.lock:
            if job is not self.job or job.status != "running":
                return
            if status == "completed":
                self.active = active
                job.result = result
            job.status, job.error = status, error
            self._update_idle()

    def job_state(self, job_id: str, *, cancel: bool = False) -> dict:
        with self.lock:
            job = self.job
            if not job or job.job_id != job_id:
                raise Conflict("任务已被替换，请刷新页面查看最新检索")
            if cancel and job.status == "running":
                job.stop.set()
                job.status = "cancelled"
                self._update_idle()
            return {
                "job_id": job_id,
                "status": job.status,
                "error": job.error,
                "progress": [asdict(p) for p in job.progress.values()],
                "result": job.result,
            }

    def current(self, snapshot_id: str | None) -> ActiveSnapshot:
        with self.lock:
            active = self.active
            if active is None:
                raise Conflict("请先检索或导入快照")
            if snapshot_id is not None and active.snapshot.snapshot_id != snapshot_id:
                raise Conflict("当前快照已更换，请刷新页面")
            return active

    def load(self, snapshot: Snapshot) -> dict:
        active = ActiveSnapshot(snapshot)
        view = View(ScreeningRules(sort=active.default_sort))
        result = view.display(active)
        with self.lock:
            self._cancel()
            self.job = None
            self.active = active
            self._update_idle()
        return result

    def enrich(self, active: ActiveSnapshot, ids: list[str], view: View) -> dict:
        with self.lock:
            if (
                self.enriching
                or (self.job and self.job.status == "running")
                or self.active is not active
            ):
                raise Conflict("快照正在更新，请稍后重试")
            self.enriching = stop = Event()
            self._update_idle()
        try:
            client = SearchClient(self.config, self.http, cancel_event=stop)
            snapshot = client.enrich_snapshot(active.snapshot, ids, rules=view.rules, only_bucket_b=False)
            derived = ActiveSnapshot(snapshot)
            result = view.display(derived)
            with self.lock:
                if stop.is_set():
                    raise Conflict("快照已更换，补摘要已取消")
                self.active = derived
                self.job = None
            return result
        finally:
            with self.lock:
                self.enriching = None
                self._update_idle()
