"""回环 HTTP 端到端测试。所有外部来源均由主机路由替身应答。"""

import json
import os
import re
import subprocess
import sys
import time
import tomllib
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Event, Thread
from unittest.mock import Mock

import pytest
from conftest import RouterOpener, epmc_body, make_http, make_record

import litsearch.screening as screening
from litsearch import Candidate, Http, QueryPlan, ScreeningRules, Snapshot, UsageError
from litsearch.config import user_config_path
from litsearch.models import MergeStats
from litsearch.ui import existing_instance, main
from litsearch.ui.server import IMPORT_LIMIT, LocalServer
from litsearch.ui.views import View, command
from litsearch.ui.workspace import Workspace


class Browser:
    def __init__(self, port):
        self.port = port
        self.headers = {"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"}
        page, self.home_headers = self.request("/")
        self.token = re.search(r'name="litsearch-token" content="([^"]+)"', page.decode())[1]
        self.headers["X-Litsearch-Token"] = self.token

    def request(self, path, body=None, *, status=200, headers=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=4)
        try:
            data = json.dumps(body).encode() if body is not None else None
            connection.request(
                "GET" if body is None else "POST", path, data, self.headers if headers is None else headers
            )
            response = connection.getresponse()
            content = response.read()
            assert response.status == status, content
            assert "Access-Control-Allow-Origin" not in response.headers
            return content, response.headers
        finally:
            connection.close()

    def api(self, path, body=None, **kwargs):
        return json.loads(self.request("/api/" + path, body, **kwargs)[0])

    def wait(self, job_id):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            job = self.api("jobs/" + job_id)
            if job["status"] != "running":
                return job
        pytest.fail("检索任务未结束")


@contextmanager
def serve(tmp_path, *, env=None, clock=None, **routes):
    router = RouterOpener(**routes)
    environment = {"HOME": str(tmp_path), "APPDATA": str(tmp_path), **(env or {})}
    with LocalServer(
        cwd=tmp_path,
        port=0,
        env=environment,
        http=Http(opener=router, polite=0),
        auto_exit=clock is not None,
        clock=clock or time.monotonic,
    ) as server:
        assert server.server_address[0] == "127.0.0.1"
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield Browser(server.server_port), router, thread
        finally:
            server.shutdown()
            thread.join(3)
        assert not thread.is_alive()


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LITSEARCH_CONFIG", raising=False)


def test_origin_host_token_and_explicit_exit(tmp_path):
    with serve(tmp_path) as (browser, _, thread):
        assert "no-store" in browser.home_headers["Cache-Control"]
        assert len(browser.token) >= 32
        health = browser.api("health", headers={})
        assert set(health) == {"app", "version"} and health["app"] == "litsearch"
        assert existing_instance(browser.port)
        assert main(["--port", str(browser.port), "--no-browser"]) == 0
        assert browser.api("bootstrap")["sources"] == ["crossref", "europepmc"]
        browser.request("/", headers={"Host": "example.org"}, status=403)
        browser.api("bootstrap", headers={}, status=403)
        for invalid in (
            {"Host": "example.org"},
            {"Host": "127.0.0.1:1"},
            {"Origin": "null"},
            {"Origin": "https://elsewhere.example"},
            {"Sec-Fetch-Site": "cross-site"},
            {"X-Litsearch-Token": "wrong"},
        ):
            browser.api("shutdown", {}, headers={**browser.headers, **invalid}, status=403)
        browser.api("shutdown", {})
        thread.join(2)
        assert not thread.is_alive()


def test_settings_mask_keys_and_keep_high_priority_origins(tmp_path):
    (tmp_path / "litsearch.toml").write_text(
        '[presets.test]\nsource = "crossref"\nqueries=["x"]', encoding="utf-8"
    )
    env = dict(APPDATA=str(tmp_path), HOME=str(tmp_path), OPENALEX_API_KEY="env-secret")
    with serve(tmp_path, env=env) as (browser, _, _):
        state = browser.api("bootstrap")
        assert state["presets"]["test"]["sources"] == ["crossref"]
        assert "env-secret" not in json.dumps(state)
        config = browser.api("config", {"openalex_key": "new-secret", "port": 81, "mailto": "a@b.org"})
        assert "secret" not in json.dumps(config)
        assert config["origins"]["api_keys.openalex"] == "env:OPENALEX_API_KEY"
        assert set(config["overridden"]) == {"api_keys.openalex", "ui.port"}
        path = user_config_path(env)
        for body in ({}, {"openalex_key": None}, {"openalex_key": ""}):
            browser.api("config", body)
            assert tomllib.loads(path.read_text(encoding="utf-8"))["api_keys"]["openalex"] == "new-secret"
        browser.api("config", {"port": True}, status=400)
        browser.api("config", {"output_dir": "arbitrary"}, status=400)
        assert browser.api("config", {"clear_key": True})["openalex_configured"]
        saved = tomllib.loads(path.read_text(encoding="utf-8"))
        assert saved["ui"]["port"] == 81 and "openalex" not in saved["api_keys"]


def test_capture_screen_enrich_and_download_roundtrip(tmp_path):
    long_text = "An extensive marine study. " * 1500
    items = [
        {
            "title": ["Marine bacteria"],
            "DOI": "10.1/main",
            "abstract": long_text,
            "author": [{"family": "Lee", "given": "Yi"}],
            "is-referenced-by-count": 0,
        },
        {"title": ["Supplementary material for Marine bacteria"], "DOI": "10.1/supp"},
        {"title": ["Marine organisms"], "DOI": "10.1/empty"},
    ]
    page = json.dumps({"message": {"total-results": 3, "items": items}}).encode()
    extra = epmc_body([{"doi": "10.1/supp", "abstractText": "Extra evidence"}])
    with serve(tmp_path, crossref=[page], europepmc=[epmc_body([]), extra]) as (browser, router, _):
        query = {"queries": ["marine"], "oa_only": True, "require": [["bacteria"]]}
        preview = browser.api("explain", query)
        assert preview["plan"]["sort"] == "hybrid" and len(preview["compiled_queries"]) == 2
        assert preview["diagnostics"][0]["code"] == "unsupported_filter" and not router.urls
        job_id = browser.api("search", query, status=202)["job_id"]
        job = browser.wait(job_id)
        assert job["status"] == "completed", job
        result = job["result"]
        assert result["count"] == 2 and result["snapshot"]["count"] == 3
        assert "--require=bacteria" in result["cli"]
        original = result["snapshot"]["snapshot_id"]
        full = browser.api("screen", {"sort": "year", "page_size": 1, "page": 2})
        assert full["pages"] == 3 and len(full["records"]) == 1
        filtered = browser.api("screen", {"local_text": "LEE", "only_a": True, "has_abstract": True})
        assert len(filtered["records"]) == 1
        first = filtered["records"][0]
        assert first["citation_count"] == 0 and first["bucket"] == "A"
        assert first["abstract"] == long_text.strip()
        all_items = browser.api("screen", {"exclude": ["nonexistent"]})["records"]
        targets = [item for item in all_items if item["enrichment_eligible"]]
        assert {item["bucket"] for item in targets} == {"B", "C"}
        assert len(router.urls) == 2
        ids = [item["rec_id"] for item in targets]
        enriched = browser.api("enrich", {"ids": ids, "snapshot_id": original})
        assert enriched["enrichment"]["filled"] == enriched["enrichment"]["not_found"] == 1
        assert enriched["snapshot"]["snapshot_id"] != original
        browser.api("enrich", {"ids": ids, "snapshot_id": original}, status=409)
        repeated = browser.api("enrich", {"ids": ids})
        assert repeated["enrichment"]["cache_hits"] == 1
        assert {r["enrichment_status"] for r in repeated["records"]} == {"available", "not_found"}
        downloads = {}
        for fmt in ("json", "md", "csv", "doi", "snapshot"):
            content, headers = browser.request(
                "/api/export", {"format": fmt, "has_abstract": True, "page_size": 1}
            )
            assert headers["Content-Disposition"].startswith("attachment;")
            downloads[fmt] = content
            if fmt != "snapshot":
                assert b"10.1/empty" not in content and b"10.1/supp" in content
        assert len(downloads["doi"].splitlines()) == 2
        assert json.loads(downloads["json"])["count"] == 2
        assert Snapshot.from_dict(json.loads(downloads["snapshot"])).abstract_cache["10.1/empty"] is None
        for fmt, count in (("json", 2), ("snapshot", 3)):
            imported = browser.api("snapshot/import", json.loads(downloads[fmt]))
            assert imported["count"] == count
            assert browser.api("screen", {"require": [["extra"]]})["count"] == 1
        legacy = json.loads(downloads["json"])
        for item in legacy["results"]:
            del item["retrieval_hits"]
        legacy["queries"] = [{"label": "crossref · marine", "total_count": 3}]
        assert browser.api("snapshot/import", legacy)["sort"] == "bm25"
        converted, _ = browser.request("/api/export", {"format": "json"})
        assert json.loads(converted)["queries"] == legacy["queries"]
        legacy["queries"][0].pop("label")
        browser.api("snapshot/import", legacy, status=400)
        browser.api("snapshot/import", {"schema_version": 999}, status=400)
        browser.api(
            "snapshot/import",
            {},
            status=413,
            headers={**browser.headers, "Content-Length": str(IMPORT_LIMIT + 1)},
        )
        assert len(router.urls) == 3 and not router.remaining
        assert not list(tmp_path.iterdir())


def test_workspace_reuses_ranking_by_effective_rules_and_snapshot_version(tmp_path, monkeypatch):
    def candidate(rank, title, citations, abstract=None):
        record = make_record(
            doi=f"10.1/{rank}", title=title, citation_count=citations, abstract=abstract,
            retrieval_hits=[{"source": "openalex", "query": "marine", "rank": rank, "score": None}],
        )
        return Candidate(f"r{rank}", record)

    snapshot = Snapshot(
        records=[
            candidate(1, "Marine survey", 10, "Marine evidence"),
            candidate(2, "Marine survey", 20),
            candidate(3, "Supplementary material for Marine observations", 1),
        ],
        snapshot_id="a" * 32,
        plan=QueryPlan(["marine"], ["openalex"], concepts=[["marine"]]),
        queries=[], merge_stats=MergeStats(total_in=3, total_out=3), diagnostics=[],
    )
    http, opener = make_http([epmc_body([{"doi": "10.1/2", "abstractText": "Marine samples"}])])
    workspace = Workspace(tmp_path, {"HOME": str(tmp_path), "APPDATA": str(tmp_path)}, None, http)
    rank = Mock(wraps=screening._rank_and_limit)
    version = Mock(wraps=Snapshot.content_version.fget)
    monkeypatch.setattr(screening, "_rank_and_limit", rank)
    monkeypatch.setattr(Snapshot, "content_version", property(version))

    workspace.load(snapshot)
    parent = workspace.current(snapshot.snapshot_id)
    rules = ScreeningRules(sort="hybrid")
    first = View(rules, page_size=1).display(parent)
    second = View(rules, page=2, page_size=1).display(parent)
    last = View(rules, page=2, page_size=2).display(parent)
    assert [(p["records"][0]["doi"], p["records"][0]["bucket"]) for p in (first, second, last)] == [
        ("10.1/1", "A"), ("10.1/2", "B"), ("10.1/3", "C"),
    ]
    assert View(rules, page_size=1).download(parent, "doi").decode().splitlines() == [
        "10.1/1", "10.1/2", "10.1/3",
    ]
    equivalent = ScreeningRules(sort="hybrid", concepts=[[" marine ", "marine"]])
    initial = parent.screen(equivalent).digest(page_size=1)
    assert rank.call_count == version.call_count == 1
    continued = parent.screen(rules).digest(page_size=1, cursor=initial["next_cursor"])
    assert continued["records"][0]["rec_id"] == "r2"

    narrowed = ScreeningRules(sort="citations", require=[["survey"]])
    selected = parent.screen(narrowed)
    before = selected.digest(page_size=1)
    assert before["content_version"] == initial["content_version"]
    assert before["rules_version"] != initial["rules_version"]
    assert [item.record.doi for item in selected.records] == ["10.1/2", "10.1/1"]
    assert rank.call_count == 2 and version.call_count == 1

    enriched = workspace.enrich(parent, ["r2"], View(narrowed))
    child = workspace.current(enriched["snapshot"]["snapshot_id"])
    updated = child.screen(narrowed)
    assert rank.call_count == 3 and version.call_count == 2
    assert updated.snapshot.parent_snapshot_id == snapshot.snapshot_id
    assert updated.content_version != before["content_version"]
    assert updated.rules_version == before["rules_version"]
    assert [(r["doi"], r["bucket"]) for r in enriched["records"]] == [("10.1/2", "A"), ("10.1/1", "A")]
    assert [r["rec_id"] for r in selected.digest(bucket="B")["records"]] == ["r2"]
    assert [r["rec_id"] for r in updated.digest(bucket="C")["records"]] == ["r3"]
    with pytest.raises(UsageError, match="cursor"):
        updated.digest(page_size=1, cursor=before["next_cursor"])
    assert not opener.remaining


def test_cancel_and_replace_running_job_then_fail_cleanly(tmp_path):
    started = Event()
    release = Event()

    def hold():
        started.set()
        assert release.wait(4)
        return epmc_body([])

    with serve(tmp_path, europepmc=[hold, hold, 403]) as (browser, _, _):
        query = {"queries": ["ocean"], "sources": ["europepmc"]}
        job = browser.api("search", query, status=202)["job_id"]
        assert started.wait(3)
        assert browser.api("jobs/" + job)["progress"][0]["source"] == "europepmc"
        assert browser.api(f"jobs/{job}/cancel", {})["status"] == "cancelled"
        started.clear()
        stale = browser.api("search", query, status=202)["job_id"]
        assert started.wait(3)
        newest = browser.api("search", query, status=202)["job_id"]
        release.set()
        browser.api("jobs/" + stale, status=409)
        failed = browser.wait(newest)
        assert failed["status"] == "failed" and "403" in failed["error"]
        assert browser.api("bootstrap")["snapshot"] is None


def test_heartbeat_refresh_timeout_and_idle_grace(tmp_path):
    now = 0
    with serve(tmp_path, clock=lambda: now) as (browser, _, thread):
        for name in ["first", "second"]:
            browser.api("ping", {"client_id": name})
        browser.api("client/leave", {"client_id": "first"})
        now = 290
        browser.api("client/leave", {"client_id": "second"})
        now += 14
        browser.api("ping", {"client_id": "refreshed"})
        now += 299
        browser.api("bootstrap")
        now += 2
        browser.api("client/leave", {"client_id": "refreshed"})
        now += 16
        thread.join(2)
        assert not thread.is_alive()


def test_unrelated_port_fails_with_guidance(capsys):
    class Other(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_error(404)

    with HTTPServer(("127.0.0.1", 0), Other) as other:
        worker = Thread(target=other.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            assert main(["--port", str(other.server_port), "--no-browser"]) == 1
            assert "--port 0" in capsys.readouterr().err
        finally:
            other.shutdown()
            worker.join(2)


def test_help_uses_utf8_under_legacy_stdio_encoding(tmp_path):
    env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
    process = subprocess.run(
        [sys.executable, "-m", "litsearch.ui", "--help"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
    )
    assert process.returncode == 0, process.stderr
    text = process.stdout.decode("utf-8")
    assert "本地文献工作台入口" in text
    assert "--no-browser" in text and "--no-auto-exit" in text


@pytest.mark.parametrize(
    ("frozen", "os_name", "expected"),
    [
        (False, "nt", "litsearch"),
        (False, "posix", "litsearch"),
        (True, "nt", r".\litsearch.exe"),
        (True, "posix", "./litsearch"),
    ],
)
def test_cli_command_executable_matches_frozen_platform(monkeypatch, frozen, os_name, expected):
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(os, "name", os_name)
    snapshot = Snapshot(records=[], snapshot_id="s", plan=None, queries=[], merge_stats=MergeStats(), diagnostics=[])
    assert command(snapshot, ScreeningRules()).split()[0] == expected
