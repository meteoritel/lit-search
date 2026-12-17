"""Europe PMC 的字段映射、分页、来源限制与主题查询。"""

import json
from urllib.parse import parse_qs, urlparse

import pytest

import litsearch
from conftest import make_http, make_plan


def item(identifier, **fields):
    return {"id": str(identifier), "source": "MED", "doi": f"10.1/{identifier}",
            "title": "Marine protist communities", "pubYear": "2024",
            "abstractText": "Seasonal sampling in Daya Bay.", "language": "eng", **fields}


def page(items, total=None, cursor=None):
    return json.dumps({"hitCount": len(items) if total is None else total,
                       "resultList": {"result": items}, "nextCursorMark": cursor}).encode()


def test_mapping_and_encoded_cursor_through_full_search():
    http, opener = make_http([
        page([item(i) for i in range(100)], total=101, cursor="cursor+next"),
        page([item(100, citedByCount=5, isOpenAccess="Y", pubTypeList={"pubType": ["Journal Article"]})], total=101),
    ])
    result = litsearch.SearchClient(litsearch.Config(), http).search(make_plan(
        sources=["europepmc"], limit=101, year="2021-2026", sort="rrf", merge_policy="doi"))
    second = parse_qs(urlparse(opener.urls[1]).query)
    assert second["cursorMark"] == ["cursor+next"]
    assert "PUB_YEAR:[2021 TO 2026]" in second["query"][0]
    record = next(r for r in result.records if r.doi == "10.1/100")
    assert record.source_id == "MED:100"
    assert record.retrieval_hits[0]["rank"] == 101
    assert record.abstract_source == "europepmc"
    assert record.is_open_access is True
    assert record.language == "en"
    assert record.work_type == "article"
    assert record.citation_count == 5


def test_strict_unsupported_conditions_are_rejected_before_any_source_request():
    http, opener = make_http([])
    with pytest.raises(litsearch.UsageError):
        litsearch.SearchClient(litsearch.Config(api_keys={"openalex": "key"}), http).search(
            make_plan(sources=["openalex", "europepmc"], work_type="article", strict_filters=True))
    assert opener.urls == []


def test_local_filters_use_a_bounded_scan_and_warn():
    plan = make_plan(sources=["europepmc"], limit=1, min_citations=10, language="en")
    http, _ = make_http([page([item(i, citedByCount=0, language="fre") for i in range(3)], total=50)])
    result = litsearch.SearchClient(litsearch.Config(), http).search(plan)
    assert result.records == []
    assert result.report.queries[0].fetched_count == 3
    assert result.report.queries[0].stop_reason == "scan_budget"
    assert result.report.queries[0].filter_execution == {
        "min_citations": "local", "language": "local",
    }
    warnings = [d for d in result.report.diagnostics if d.code == "provider_warning"]
    assert len(warnings) == 2
    assert all(d.source == "europepmc" and d.query == "q" for d in warnings)


def test_unsupported_conditions_are_structured_in_explain():
    http, _ = make_http([])
    plan = make_plan(
        sources=["europepmc"], work_type="article", institution="Uni", fetch_sort="citations")
    explained = litsearch.SearchClient(litsearch.Config(), http).explain(plan)
    assert {(d["code"], d["field"]) for d in explained["diagnostics"]} == {
        ("unsupported_filter", "institution"),
        ("unsupported_filter", "work_type"),
        ("unsupported_filter", "fetch_sort"),
    }
    execution = explained["sources"][0]["filter_execution"]
    assert execution["institution"] == execution["work_type"] == execution["fetch_sort"] == "unsupported"


@pytest.mark.parametrize("payload", [
    {"hitCount": "bad", "resultList": {"result": []}},
    {"hitCount": 1, "resultList": {"result": [{"doi": "10.1/no-id"}]}},
    {"hitCount": 1, "resultList": {"result": [item(1, pubYear=True)]}},
])
def test_malformed_source_responses_fail_explicitly(payload):
    http, _ = make_http([json.dumps(payload).encode()])
    with pytest.raises(litsearch.NetworkError):
        litsearch.SearchClient(litsearch.Config(), http).search(make_plan(sources=["europepmc"]))


def test_topic_queries_compile_per_source_and_explain_offline():
    http, opener = make_http([])
    plan = make_plan(queries=[], sources=["openalex", "crossref", "europepmc"], concepts=[
        ["South China Sea", "Daya Bay"], ["protist", "ciliate"], ["seasonal"],
    ])
    explanation = litsearch.SearchClient(litsearch.Config(), http).explain(plan)
    queries = explanation["compiled_queries"]
    expected = {
        "openalex": [
            '("South China Sea" OR "Daya Bay") AND ("protist" OR "ciliate") AND ("seasonal")',
            '("South China Sea" OR "Daya Bay") AND ("protist" OR "ciliate")',
        ],
        "crossref": [
            '"South China Sea" "protist" "seasonal"',
            '"Daya Bay" "ciliate" "seasonal"',
            '"South China Sea" "protist"',
        ],
        "europepmc": [
            '(TITLE_ABS:"South China Sea" OR TITLE_ABS:"Daya Bay") AND '
            '(TITLE_ABS:"protist" OR TITLE_ABS:"ciliate") AND (TITLE_ABS:"seasonal")',
            '(TITLE_ABS:"South China Sea" OR TITLE_ABS:"Daya Bay") AND '
            '(TITLE_ABS:"protist" OR TITLE_ABS:"ciliate")',
        ],
    }
    actual = {source: [row["query"] for row in queries if row["source"] == source]
              for source in expected}
    assert actual == expected
    assert opener.urls == []


def test_concepts_are_soft_ranking_evidence():
    unrelated = item(2, title="Physical oceanography", abstractText=None)
    http, _ = make_http([page([unrelated, item(1)]), page([unrelated, item(1)])])
    result = litsearch.SearchClient(litsearch.Config(), http).search(make_plan(
        sources=["europepmc"], queries=[], concepts=[["Daya Bay"], ["protist"], ["seasonal"]], sort="hybrid"))
    assert [record.doi for record in result.records] == ["10.1/1", "10.1/2"]
    by_doi = {record.doi: record for record in result.records}
    assert by_doi["10.1/1"].ranking_evidence["concept_coverage"] == 1.0
    assert by_doi["10.1/2"].ranking_evidence["concept_coverage"] == 0.0
    assert by_doi["10.1/1"].ranking_score > 0
    assert by_doi["10.1/2"].ranking_score == 0
