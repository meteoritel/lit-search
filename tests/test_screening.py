"""快照与限量视图的离线 CLI 和 Python 回归。"""

from __future__ import annotations

import json

import litsearch
import pytest
from conftest import SleepRecorder, make_http


def cli(tmp_path, *argv, responses=()):
    http, opener = make_http(responses)
    args = litsearch.build_parser().parse_args(argv)
    code = litsearch.run(args, tmp_path, http, litsearch.RetryPolicy(), SleepRecorder())
    assert code == 0
    return opener.urls


def crossref_page(records):
    return json.dumps({"message": {"total-results": len(records), "items": records}}).encode()


def paper(doi, title, **fields):
    return {"DOI": doi, "title": [title], "type": "journal-article", **fields}


def test_capture_round_trips_provider_integer_metadata(tmp_path, capsys):
    response = crossref_page([
        paper("10.10/low", "Lower citations", **{"is-referenced-by-count": -1}),
        paper("10.10/high", "Higher citations", **{"is-referenced-by-count": 2**63}),
    ])
    cli(tmp_path, "topic", "--source", "crossref", "--save-snapshot", "capture.json", responses=[response])
    capsys.readouterr()
    assert cli(tmp_path, "--from-json", "capture.json", "--view", "digest") == []
    rows = json.loads(capsys.readouterr().out)["records"]
    assert [(row["title"], row["citation_count"]) for row in rows] == [
        ("Higher citations", 2**63), ("Lower citations", -1),
    ]


def test_capture_rejects_unpaired_surrogates_as_remote_errors(tmp_path):
    response = crossref_page([paper("10.10/a", "Invalid Unicode \ud800")])
    with pytest.raises(litsearch.NetworkError, match="crossref.*JSON"):
        cli(tmp_path, "topic", "--source", "crossref", "--save-snapshot", "capture.json", responses=[response])
    assert not (tmp_path / "capture.json").exists()


def test_screening_preserves_each_candidate_id_for_shared_record():
    record = litsearch.Record(title="Monthly protist observations", doi="10.10/a")
    snapshot = litsearch.Snapshot(
        [litsearch.Candidate("first", record), litsearch.Candidate("second", record)],
        "a" * 32, litsearch.QueryPlan(["protist"], ["crossref"]), [], litsearch.MergeStats(), [],
    )
    result = snapshot.screen(litsearch.ScreeningRules(require=[["title:protist"]]))
    for page in (result.digest(), result.digest(bucket="B")):
        assert [row["rec_id"] for row in page["records"]] == ["first", "second"]


def test_unknown_facet_distinguishes_missing_and_literal_values(tmp_path, capsys):
    response = crossref_page([
        paper("10.10/a", "A record without venue"),
        paper("10.10/b", "A record with literal venue", **{"container-title": ["@Unknown"]}),
    ])
    cli(tmp_path, "topic", "--source", "crossref", "--save-snapshot", "capture.json", responses=[response])
    capsys.readouterr()
    assert cli(tmp_path, "--from-json", "capture.json") == []
    facet = json.loads(capsys.readouterr().out)["facets"]["journals"]
    assert facet["top"][0]["value"] == "@Unknown" and facet["unknown"] == 1
    args = ["--from-json", "capture.json", "--view", "digest", "--local-journal"]
    for selector, title in (("@unknown", "A record without venue"), ("@Unknown", "A record with literal venue")):
        assert cli(tmp_path, *args, selector) == []
        assert [row["title"] for row in json.loads(capsys.readouterr().out)["records"]] == [title]


def test_snapshot_cursor_rejects_updated_record_content():
    snapshot = litsearch.Snapshot(
        [litsearch.Candidate("first", litsearch.Record(title="First", citation_count=2)),
         litsearch.Candidate("second", litsearch.Record(title="Second", citation_count=1))],
        "a" * 32, litsearch.QueryPlan(["topic"], ["crossref"]), [], litsearch.MergeStats(), [],
    )
    snapshot = litsearch.Snapshot.from_dict(snapshot.to_dict())
    first = snapshot.screen().digest(page_size=1)
    assert first["records"][0]["rec_id"] == "first"
    snapshot.records[1].record.citation_count = 3
    result = snapshot.screen()
    assert result.digest(page_size=1)["records"][0]["rec_id"] == "second"
    with pytest.raises(litsearch.UsageError, match="cursor"):
        result.digest(page_size=1, cursor=first["next_cursor"])


def test_capture_preserves_merged_candidates_before_screening(tmp_path, capsys):
    search = ["topic", "--source", "crossref", "--limit", "3", "--require", "protist",
              "--max-results", "1"]
    response = crossref_page([
        paper("10.10/a", "Coastal protist surveys"),
        paper("10.10/a", "Coastal protist surveys"),
        paper("10.10/b", "Mountain hydrology"),
    ])
    assert cli(tmp_path, *search, "--explain") == []
    assert json.loads(capsys.readouterr().out)["plan"]["limit"] == 3

    assert len(cli(tmp_path, *search, "--save-snapshot", "capture.json", responses=[response])) == 1
    captured = capsys.readouterr()
    path = tmp_path / "capture.json"
    assert captured.out.splitlines() == [str(path)]
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["snapshot_schema_version"] == 1
    assert payload["plan"]["require"] == [["protist"]]
    assert payload["queries"][0]["returned_count"] == 3
    assert payload["merge_stats"]["doi_merged"] == 1
    assert [(r["rec_id"], r["doi"]) for r in payload["records"]] == [
        ("r1", "10.10/a"), ("r2", "10.10/b"),
    ]
    assert cli(tmp_path, *search, "--stdout", responses=[response]) != []
    assert json.loads(capsys.readouterr().out)["count"] == 1

    invalid_config = tmp_path / "litsearch.toml"
    invalid_config.write_text("broken toml", encoding="utf-8")
    assert cli(tmp_path, "--from-json", "capture.json") == []
    original = json.loads(capsys.readouterr().out)
    assert original["counts"]["shown"] == 2

    assert cli(tmp_path, "--from-json", "capture.json", "--local-type", "ARTICLE",
               "--require", "title:mountain") == []
    manifest = json.loads(capsys.readouterr().out)
    assert manifest["counts"] == {
        "fetched": 3, "mapped": 3, "returned": 3, "merge_input": 3, "candidates": 2,
        "passed_facets": 2, "passed_exclude": 2, "passed_require": 1, "truncated": 0, "shown": 1,
    }
    assert manifest["require"] == {
        "group_count": 1, "per_group": [1], "denominator": 2,
        "abstract_missing": 2, "abstract_missing_failed_require": 1,
    }

    snapshot = litsearch.Snapshot.from_dict(payload)
    rules = litsearch.ScreeningRules(work_types=["ARTICLE"], require=[["title:mountain"]])
    assert snapshot.screen(rules).manifest() == manifest


def legacy_result():
    record = litsearch.Record(doi="10.10/a", title="Protist dynamics", year=2020,
                              work_type="article", source="crossref", sources=["crossref"],
                              source_id="10.10/a")
    result = litsearch.SearchResult([record], litsearch.Report(
        litsearch.QueryPlan(["coastal"], ["crossref"]), [("crossref · coastal", 20)],
        litsearch.MergeStats(total_in=10, total_out=10),
        litsearch.FilterStats(before=10, excluded=4, passed_exclude=6, after=4),
        truncated=3, generated="2026-11-09",
    )).to_dict()
    result["version"] = "0.4.0"
    del result["enrichment"]
    del result["results"][0]["retrieval_hits"]
    return result


def test_legacy_result_distinguishes_saved_scope_and_ranking_availability(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    legacy = legacy_result()
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(legacy), encoding="utf-8")
    assert cli(tmp_path, "--from-json", "legacy.json") == []
    manifest = json.loads(capsys.readouterr().out)
    coverage = manifest["coverage"]
    assert coverage["kind"] == "legacy_result"
    assert coverage["original_filter_stats"]["before"] == 10
    assert coverage["original_truncated"] == 3
    assert coverage["retrieval_hits_available"] is False
    assert manifest["counts"]["fetched"] is None
    assert manifest["counts"]["shown"] == 1

    args = ["--from-json", "legacy.json"]
    assert litsearch.main([*args, "--sort", "hybrid"]) == 2
    assert "--sort bm25" in capsys.readouterr().err
    assert cli(tmp_path, *args, "--view", "digest", "--sort", "bm25", "--concept", "title:protist",
               "--local-journal", "@unknown") == []
    records = json.loads(capsys.readouterr().out)["records"]
    assert records[0]["rec_id"] == "r1"
    assert records[0]["ranking_score"] > 0
    assert records[0]["matched_groups"] == [1]

    assert litsearch.main([*args, "--fetch-sort", "relevance"]) == 2
    assert "--fetch-sort" in capsys.readouterr().err
    assert litsearch.main(["--from-json", "missing.json"]) == 2
    assert "无法读取" in capsys.readouterr().err

    legacy["queries"][0]["stop_reason"] = []
    path.write_text(json.dumps(legacy), encoding="utf-8")
    assert litsearch.main(args) == 2
    assert "queries" in capsys.readouterr().err
    legacy["schema_version"] = 2
    path.write_text(json.dumps(legacy), encoding="utf-8")
    assert litsearch.main(args) == 2
    assert "schema_version" in capsys.readouterr().err


def test_bounded_views_continue_in_final_order_and_reassemble_abstract(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    long_abstract = '潮汐🧪"记录' * 4000
    records = [
        paper(f"10.10/{i:02}", f"Protist {i:02} " + "潮🧪" * 400,
              **{"container-title": [f"{i:02} " + "期刊🧪" * 400], "is-referenced-by-count": 1})
        for i in range(45)
    ]
    records.append(paper("10.10/z", "Supplementary material", abstract=long_abstract))
    cli(tmp_path, "protist", "--source", "crossref", "--limit", "46",
        "--save-snapshot", "capture.json", responses=[crossref_page(records)])
    capsys.readouterr()

    args = ["--from-json", "capture.json", "--require", "title:protist"]
    assert cli(tmp_path, *args) == []
    stdout = capsys.readouterr().out
    manifest = json.loads(stdout)
    assert stdout.endswith("\n")
    assert len(stdout.encode("utf-8")) <= 8192
    assert manifest["facets"]["journals"]["other"] == 37
    assert manifest["facets"]["concepts"]["full"] == 45

    digest = [*args, "--view", "digest", "--page-size", "20"]
    assert cli(tmp_path, *digest) == []
    stdout = capsys.readouterr().out
    assert len(stdout.encode("utf-8")) <= 16384
    page = json.loads(stdout)
    assert 1 <= len(page["records"]) < 20
    assert "title" in page["records"][0]["truncated_fields"]
    assert page["records"][0]["abstract_missing"] is True
    cursor = page["next_cursor"]
    assert litsearch.main([*digest, "--cursor", cursor, "--exclude", "chironomid"]) == 2
    assert "cursor" in capsys.readouterr().err

    ids = []
    while True:
        ids += [record["rec_id"] for record in page["records"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
        assert cli(tmp_path, *digest, "--cursor", cursor) == []
        stdout = capsys.readouterr().out
        assert len(stdout.encode("utf-8")) <= 16384
        page = json.loads(stdout)
        assert 1 <= len(page["records"]) <= 20
    assert ids == [f"r{i}" for i in range(1, 46)]

    details = [*args, "--view", "details", "--id", "r46", "--id", "r1", "--sort", "bm25"]
    cursor = None
    pieces = []
    position = 0
    detail_ids = []
    while True:
        assert cli(tmp_path, *details, *(["--cursor", cursor] if cursor else [])) == []
        stdout = capsys.readouterr().out
        assert len(stdout.encode("utf-8")) <= 24576
        page = json.loads(stdout)
        for record in page["records"]:
            detail_ids.append(record["rec_id"])
            if record["rec_id"] == "r46":
                assert record["ranking_evidence"]["ranking_score"] is None
                assert record["ranking_evidence"]["ancillary"] is True
                assert record["abstract_start"] == position
                assert record["abstract_length"] == len(long_abstract)
                position = record["abstract_end"]
                pieces.append(record["abstract"])
            else:
                assert record["ranking_evidence"]["ranking_score"] > 0
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(pieces) > 1
    assert "".join(pieces) == long_abstract
    assert detail_ids[-1] == "r1"

    more = [item for i in range(1, 11) for item in ("--id", f"r{i}")]
    assert cli(tmp_path, *args, "--view", "details", *more) == []
    first = json.loads(capsys.readouterr().out)
    assert len(first["records"]) == 8
    assert first["next_cursor"] is not None
