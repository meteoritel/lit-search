"""cursor 分页与 429/5xx 退避重试。"""

from __future__ import annotations

import json
import urllib.parse

import pytest

import litsearch
import litsearch.providers as providers
from litsearch.providers import PROVIDERS
from conftest import SleepRecorder, load_fixture, make_http, make_plan

OA = PROVIDERS["openalex"]
CR = PROVIDERS["crossref"]
CONFIG = litsearch.Config(api_keys={"openalex": "test-key"})


def params_of(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)


# --------------------------------------------------------------------------- #
# cursor 分页
# --------------------------------------------------------------------------- #

def test_openalex_follows_cursor_until_limit_reached():
    http, opener = make_http([
        load_fixture("openalex_page1.json"),
        load_fixture("openalex_page2.json"),
    ])
    plan = make_plan(limit=3)
    result = OA.search("q", plan, http, litsearch.RetryPolicy(), CONFIG)

    assert result.total == 137
    assert [r.doi for r in result.records] == ["10.1000/aaa", None, "10.1000/ddd"]
    assert len(opener.urls) == 2
    assert params_of(opener.urls[0])["cursor"] == ["*"]
    assert params_of(opener.urls[0])["per_page"] == ["3"]
    assert params_of(opener.urls[1])["cursor"] == ["CURSOR2"]
    assert params_of(opener.urls[1])["per_page"] == ["1"]


def test_openalex_stops_when_next_cursor_is_null():
    http, opener = make_http([
        load_fixture("openalex_page1.json"),
        load_fixture("openalex_page2.json"),
    ])
    plan = make_plan(limit=500)
    result = OA.search("q", plan, http, litsearch.RetryPolicy(), CONFIG)
    assert len(result.records) == 3          # 第二页 next_cursor 为 null
    assert len(opener.urls) == 2
    assert params_of(opener.urls[0])["per_page"] == ["100"]


def test_openalex_truncates_when_remote_overdelivers():
    http, _ = make_http([load_fixture("openalex_page1.json")])
    plan = make_plan(limit=1)
    result = OA.search("q", plan, http, litsearch.RetryPolicy(), CONFIG)
    assert len(result.records) == 1


def test_crossref_uses_cursor_without_extra_requests():
    http, opener = make_http([load_fixture("crossref_page1.json")])
    plan = make_plan(sources=["crossref"], limit=3)
    result = CR.search("q", plan, http, litsearch.RetryPolicy(), litsearch.Config())
    assert len(opener.urls) == 1
    assert params_of(opener.urls[0])["cursor"] == ["*"]
    assert params_of(opener.urls[0])["rows"] == ["3"]
    assert [r.doi for r in result.records] == ["10.1000/aaa", "10.1000/ccc"]


def filtered_pages(source, total):
    citations = [0, 20, 10, 10, 30, 20, 21, 50, 50]
    items = []
    for rank, count in enumerate(citations, 1):
        doi = f"10.1/{rank}"
        if source == "crossref":
            item = {"DOI": doi, "is-referenced-by-count": count,
                    "language": "fr" if rank in (1, 5) else "EN-us"}
            if rank != 1:
                item["title"] = [f"Paper {rank}"]
            items.append(item)
        else:
            items.append({"id": str(rank), "source": "MED", "doi": doi, "citedByCount": count,
                          "language": "en-US" if rank in (1, 5) else "eng"})

    for start in range(0, min(total, len(items)), 4):
        batch = items[start:min(start + 4, total)]
        cursor = f"after+{start + 4}"
        if source == "crossref":
            payload = {"message": {"total-results": total, "items": batch, "next-cursor": cursor}}
        else:
            payload = {"hitCount": total, "resultList": {"result": batch}, "nextCursorMark": cursor}
        yield json.dumps(payload).encode()


@pytest.mark.parametrize("source", ["crossref", "europepmc"])
@pytest.mark.parametrize("minimum,total,expected_ranks,fetched,stop,below,wrong_language", [
    (10, 50, [2, 3, 4], 4, "limit", 1, 0),
    (20, 50, [2, 6, 7], 8, "limit", 3, 1),
    (20, 6, [2, 6], 6, "exhausted", 3, 1),
    (50, 50, [8, 9], 9, "scan_budget", 7, 0),
])
def test_filtered_pages_keep_remote_rank_and_stop_at_the_first_complete_window(
    monkeypatch, source, minimum, total, expected_ranks, fetched, stop, below, wrong_language,
):
    monkeypatch.setattr(providers, "CROSSREF_PAGE_SIZE", 4)
    monkeypatch.setattr(providers, "MAX_PER_PAGE", 4)
    http, opener = make_http(list(filtered_pages(source, total)))
    plan = make_plan(sources=[source], limit=3, min_citations=minimum, language="en", sort="rrf")
    result = litsearch.SearchClient(litsearch.Config(), http).search(plan)
    execution, = result.report.queries
    cursor_key = "cursor" if source == "crossref" else "cursorMark"
    assert [params_of(url)[cursor_key][0] for url in opener.urls] == [
        "*", *(f"after+{start}" for start in range(4, fetched, 4))
    ]
    assert [r.doi for r in result.records] == [f"10.1/{rank}" for rank in expected_ranks]
    assert [r.source_id for r in result.records] == [
        f"10.1/{rank}" if source == "crossref" else f"MED:{rank}" for rank in expected_ranks
    ]
    assert [r.retrieval_hits[0]["rank"] for r in result.records] == expected_ranks
    assert (execution.fetched_count, execution.mapped_count, execution.returned_count) == (
        fetched, fetched, len(expected_ranks)
    )
    assert execution.stop_reason == stop
    warnings = [d.message for d in result.report.diagnostics if d.code == "provider_warning"]
    assert any("--min-citations" in w and f"剔除 {below} 条" in w for w in warnings)
    assert any("--language" in w and f"剔除 {wrong_language} 条" in w for w in warnings)
    if source == "crossref":
        assert any("1 条含 DOI 的映射候选缺少标题" in w for w in warnings)


# --------------------------------------------------------------------------- #
# 退避重试
# --------------------------------------------------------------------------- #

def test_backoff_retries_429_then_succeeds():
    body = load_fixture("openalex_page2.json")
    http, opener = make_http([429, 429, body])
    sleeps = SleepRecorder()
    policy = litsearch.RetryPolicy(attempts=4, sleep=sleeps)
    out = litsearch.http.request_with_backoff(http, "https://example.org/x", policy)
    assert out == body
    assert sleeps.calls == [1.0, 2.0]
    assert len(opener.urls) == 3


def test_backoff_retries_5xx():
    body = load_fixture("openalex_page2.json")
    http, _ = make_http([503, body])
    policy = litsearch.RetryPolicy(attempts=3, sleep=lambda _: None)
    assert litsearch.http.request_with_backoff(http, "https://example.org/x", policy) == body


def test_backoff_exhaustion_raises_network_error():
    http, opener = make_http([500, 500])
    policy = litsearch.RetryPolicy(attempts=2, sleep=lambda _: None)
    with pytest.raises(litsearch.NetworkError):
        litsearch.http.request_with_backoff(http, "https://example.org/x", policy)
    assert len(opener.urls) == 2


def test_backoff_does_not_retry_plain_4xx():
    http, opener = make_http([400])
    policy = litsearch.RetryPolicy(attempts=4, sleep=lambda _: None)
    with pytest.raises(litsearch.NetworkError):
        litsearch.http.request_with_backoff(http, "https://example.org/x", policy)
    assert len(opener.urls) == 1


def test_429_message_hints_at_the_api_key():
    http, _ = make_http([429])
    policy = litsearch.RetryPolicy(attempts=1, sleep=lambda _: None)
    with pytest.raises(litsearch.NetworkError, match="key"):
        litsearch.http.request_with_backoff(http, "https://example.org/x", policy)


def test_delay_is_exponential_and_capped():
    policy = litsearch.RetryPolicy(base=1.0, cap=5.0)
    assert [policy.delay(i) for i in range(5)] == [1.0, 2.0, 4.0, 5.0, 5.0]


def test_search_inserts_polite_delay_between_requests():
    http, opener = make_http([load_fixture("openalex_page1.json")] * 3)
    sleeps = SleepRecorder()
    plan = make_plan(queries=["q1", "q2", "q3"], limit=2)
    http.sleep, http.polite = sleeps, 0.5
    litsearch.SearchClient(CONFIG, http).search(plan)
    assert len(opener.urls) == 3
    assert sleeps.calls == [0.5, 0.5]


def test_search_deduplicates_repeated_warnings():
    http, _ = make_http([load_fixture("crossref_page1.json")] * 2)
    plan = make_plan(queries=["q1", "q2"], sources=["crossref"], limit=3,
                     institution="Some Uni")
    report = litsearch.SearchClient(litsearch.Config(), http).search(plan).report
    windows = [d for d in report.diagnostics if d.code == "fetch_window_limited"]
    assert [d.query for d in windows] == ["q1", "q2"]
    assert [d.query for d in report.diagnostics if d.field == "institution"] == ["q1", "q2"]


def test_search_reports_totals_per_source_and_query():
    http, _ = make_http([load_fixture("openalex_page1.json")])
    plan = make_plan(queries=["q1"], limit=2)
    report = litsearch.SearchClient(CONFIG, http).search(plan).report
    assert report.totals == [("openalex · q1", 137)]
