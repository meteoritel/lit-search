"""候选队列和定向补摘要的离线入口回归。"""

from __future__ import annotations

import json
import subprocess
import sys
from urllib.parse import parse_qs, urlparse

import litsearch
import pytest
from conftest import SleepRecorder, epmc_body as epmc, make_http, make_record, run_cli_ok as cli


def hit(rank, query="q", source="crossref"):
    return {"source": source, "query": query, "rank": rank}


def save_snapshot(tmp_path, *records):
    snapshot = litsearch.Snapshot(
        records=[litsearch.Candidate(f"r{index}", record) for index, record in enumerate(records, 1)],
        snapshot_id="a" * 32,
        plan=litsearch.QueryPlan(["protist"], ["crossref"],
                                 concepts=[["title:protist"], ["abstract:time series"]]),
        queries=[],
        merge_stats=litsearch.models.MergeStats(total_in=len(records), total_out=len(records)),
        diagnostics=[],
    )
    path = tmp_path / "candidates.json"
    path.write_text(json.dumps(snapshot.to_dict()), encoding="utf-8")
    return path


def test_review_buckets_page_before_require_and_explain_the_priority(tmp_path, capsys):
    path = save_snapshot(tmp_path,
        make_record(title="Protist observations", abstract="Surveys form a time series"),
        make_record(title="Protist monitoring", doi="10.10/partial"),
        make_record(title="Marine monitoring", retrieval_hits=[hit(11), hit(12, "q2")]),
        make_record(title="Plankton monitoring", retrieval_hits=[hit(10)]),
        make_record(title="Supplementary material for protist observations", abstract="A time series"),
        make_record(title="Freshwater monitoring", retrieval_hits=[hit(11), hit(12)]),
    )
    args = ["--from-json", str(path), "--require", "abstract:time series", "--max-results", "1"]
    assert cli(tmp_path, *args) == []
    manifest = json.loads(capsys.readouterr().out)
    assert manifest["counts"]["passed_require"] == 2
    assert manifest["triage"] == {"collection": "passed_exclude", "A": 1, "B": 3, "C": 2,
                                  "enrichment_eligible": 1}

    def fetch_bucket(bucket):
        cursor = None
        while True:
            flags = ["--cursor", cursor] if cursor else []
            assert cli(tmp_path, *args, "--view", "digest", "--bucket", bucket, "--page-size", "1",
                       *flags) == []
            page = json.loads(capsys.readouterr().out)
            assert page["bucket"] == bucket
            assert len(page["records"]) == 1
            yield page["records"][0]
            cursor = page["next_cursor"]
            if cursor is None:
                break

    expected = {
        "A": [("r1", ["all_groups_matched", "abstract_available"])],
        "B": [("r2", ["group_matched"]), ("r3", ["multiple_retrieval_lists"]), ("r4", ["top_10"])],
        "C": [("r5", ["ancillary"]), ("r6", ["no_priority_signal"])],
    }
    for bucket, reasons in expected.items():
        rows = list(fetch_bucket(bucket))
        assert [(row["rec_id"], row["bucket_reasons"]) for row in rows] == reasons
        assert all(row["bucket"] == bucket for row in rows)
        assert [row["rec_id"] for row in rows if row["enrichment_eligible"]] == (["r2"] if bucket == "B" else [])
        if bucket == "B":
            assert rows[0]["enrichment_status"] == "pending"


def test_targeted_enrichment_uses_selected_budget_and_reopens_positive_and_negative_cache(tmp_path, capsys):
    path = save_snapshot(tmp_path,
        make_record(title="Protist monitoring", doi="10.10/core", work_type="article", retrieval_hits=[hit(11)]),
        make_record(title="Protist records", doi="10.10/absent", work_type="article"),
        make_record(title="Protist coastal surveys", doi="10.10/coastal", work_type="article"),
        make_record(title="Protist advances in freshwater", doi="10.10/freshwater", work_type="article"),
        make_record(title="Protist preprint", doi="10.10/preprint", work_type="preprint"),
        make_record(title="Protist methods", doi="10.10/unselected", work_type="article"),
        make_record(title="Protist outlook", doi="10.10/core", work_type="article"),
        make_record(title="Animal movement", doi="10.10/weak", work_type="article"),
    )
    original_bytes = path.read_bytes()
    (tmp_path / "litsearch.toml").write_text("broken toml", encoding="utf-8")
    selectors = ["--local-type", "ARTICLE", "--exclude", "title:freshwater", "--exclude", "abstract:lake"]
    screen = [*selectors, "--require", "abstract:time series", "--view", "digest"]
    assert cli(tmp_path, "--from-json", path.name, *screen) == []
    assert json.loads(capsys.readouterr().out)["records"] == []

    ids = ["r4", "r5", "r8", "r2", "r1", "r3"]
    flags = [item for rec_id in ids for item in ("--id", rec_id)]
    urls = cli(tmp_path, "--from-json", path.name, "--enrich-snapshot", "enriched.json", "--enrich-budget", "2",
               *flags, *selectors, responses=[epmc([{
                   "doi": "10.10/core", "abstractText": "A time series in Daya Bay.",
               }])])
    assert [parse_qs(urlparse(url).query)["query"] for url in urls] == [['DOI:"10.10/absent" OR DOI:"10.10/core"']]
    enriched_path = tmp_path / "enriched.json"
    assert capsys.readouterr().out.strip() == str(enriched_path)
    assert path.read_bytes() == original_bytes
    enriched = litsearch.Snapshot.from_dict(json.loads(enriched_path.read_text(encoding="utf-8")))
    original = litsearch.Snapshot.from_dict(json.loads(original_bytes))
    assert enriched.snapshot_id != original.snapshot_id
    assert enriched.parent_snapshot_id == original.snapshot_id
    assert enriched.content_version != original.content_version
    assert [item.rec_id for item in enriched.records] == [item.rec_id for item in original.records]
    assert [item.record.retrieval_hits for item in enriched.records] == [item.record.retrieval_hits for item in original.records]
    details = enriched.details(["r1"])["records"][0]
    assert (details["abstract"], details["abstract_source"]) == ("A time series in Daya Bay.", "europepmc")

    replay = subprocess.run([sys.executable, "-m", "litsearch", "--from-json", enriched_path.name, *screen],
                            cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", check=True)
    assert [row["rec_id"] for row in json.loads(replay.stdout)["records"]] == ["r1"]
    assert cli(tmp_path, "--from-json", enriched_path.name, "--view", "digest", "--bucket", "B") == []
    rows = {row["rec_id"]: row for row in json.loads(capsys.readouterr().out)["records"]}
    assert rows["r2"]["enrichment_status"] == "not_found"
    assert rows["r3"]["enrichment_status"] == "pending"
    assert rows["r7"]["enrichment_status"] == "cached"

    urls = cli(tmp_path, "--from-json", enriched_path.name, "--enrich-snapshot", "again.json", "--enrich-budget", "1",
               "--id", "r7", "--id", "r2", "--id", "r3", *selectors,
               responses=[epmc([{"doi": "10.10/coastal", "abstractText": "A time series in a lake."}])])
    assert [parse_qs(urlparse(url).query)["query"] for url in urls] == [['DOI:"10.10/coastal"']]
    capsys.readouterr()
    assert cli(tmp_path, "--from-json", "again.json", *screen) == []
    assert [row["rec_id"] for row in json.loads(capsys.readouterr().out)["records"]] == ["r1", "r7"]


def test_enrichment_keeps_source_and_destination_intact_until_a_retry_succeeds(tmp_path, capsys):
    path = save_snapshot(tmp_path, make_record(title="Protist monitoring", doi="10.10/core"))
    original_bytes = path.read_bytes()
    target = tmp_path / "enriched.json"
    target.write_text("previous output", encoding="utf-8")
    source = ["--from-json", path.name, "--overwrite", "--id", "r1"]
    http, opener = make_http([])

    def run(args, transport=http, retry=None):
        policy = retry if retry is not None else litsearch.RetryPolicy()
        return litsearch.cli.run(litsearch.cli.build_parser().parse_args(args), tmp_path, transport, policy, SleepRecorder())

    with pytest.raises(litsearch.UsageError, match="不同的输出文件"):
        run([*source, "--enrich-snapshot", path.name])
    assert opener.urls == []

    args = [*source, "--enrich-snapshot", target.name]
    failed_http, failed = make_http([400])
    with pytest.raises(litsearch.NetworkError):
        run(args, failed_http)
    assert target.read_text(encoding="utf-8") == "previous output"
    assert path.read_bytes() == original_bytes

    retry_http, resumed = make_http([429, epmc([{"doi": "10.10/core", "abstractText": "A time series."}])])
    waits = SleepRecorder()
    assert run(args, retry_http, litsearch.RetryPolicy(sleep=waits)) == 0
    assert resumed.urls == failed.urls * 2
    assert len(waits.calls) == 1
    assert capsys.readouterr().out.strip() == str(target)
    snapshot = litsearch.Snapshot.from_dict(json.loads(target.read_text(encoding="utf-8")))
    assert snapshot.details(["r1"])["records"][0]["abstract"] == "A time series."


def test_optional_enrichment_includes_c_and_reuses_negative_cache(tmp_path):
    path = save_snapshot(tmp_path, make_record(title="Other topic", doi="10.1/other"))
    snapshot = litsearch.Snapshot.from_dict(json.loads(path.read_text(encoding="utf-8")))
    http, opener = make_http([epmc([])])
    client = litsearch.SearchClient(litsearch.Config(), http)
    assert not client.enrich_snapshot(snapshot, ["r1"]).abstract_cache
    derived = client.enrich_snapshot(snapshot, ["r1"], only_bucket_b=False)
    assert derived.parent_snapshot_id == snapshot.snapshot_id
    assert not snapshot.abstract_cache
    assert derived.abstract_cache == {"10.1/other": None}
    again = client.enrich_snapshot(derived, ["r1"], only_bucket_b=False)
    assert again.enrichment.cache_hits == again.enrichment.not_found == 1
    assert len(opener.urls) == 1
