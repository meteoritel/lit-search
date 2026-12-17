"""用固定响应走完文献筛选 Skill，校验可观察的命令与交付结果。"""

import io
import json
import os
import subprocess
import sys
import tempfile
from collections import deque
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parent
BOUNDS = {"manifest": (0, 8192), "digest": (20, 16384), "details": (8, 24576)}
QUERY = ["--concept", "estuary,estuarine", "--concept", "ciliate,ciliates",
         "--source", "crossref", "--limit", "8"]
FACETS = ["--local-type", "article"]
REVIEW_RULES = [*FACETS, "--sort", "bm25"]
RULES = [*REVIEW_RULES, "--require", "time series,monthly"]


def run_example(litsearch, directory):
    long_doi_suffix = "METHODS-" + "x" * 520

    def paper(suffix, title, abstract=None):
        return {"DOI": f"10.1000/{suffix}", "title": [title], "type": "journal-article",
                "abstract": abstract, "container-title": ["Estuarine Ecology"]}

    records = [
        paper("CORE", "Monthly ciliate dynamics in a coastal estuary",
              "We sampled a coastal estuary monthly for three years."),
        paper(long_doi_suffix, "A ciliate counting method for estuarine time series",
              "A monthly ciliate count protocol was validated against manual counts."),
        paper("NOISE", "A single ciliate survey in a coastal estuary",
              "Sampling was restricted to one day."),
        paper("MISSING", "Monthly ciliate counts in an estuary"),
        paper("BOUNDARY", "A monthly estuary ciliate dataset",
              "The monthly sampling record combined field counts and simulations."),
        paper("UNREAD", "A ciliate time series at the estuary mouth"),
    ]
    crossref = {"message": {"total-results": len(records), "items": records}}
    alternate = {"message": {"total-results": 1, "items": records[:1]}}
    epmc_query = {"hitCount": 0, "resultList": {"result": []}}
    response_queue = deque([("api.crossref.org", crossref), ("api.crossref.org", alternate),
                            ("www.ebi.ac.uk", epmc_query)])

    def opener(request, timeout):
        host, response = response_queue.popleft()
        assert request.host == host, request.full_url
        if host == "www.ebi.ac.uk":
            assert "10.1000%2Fmissing" in request.full_url
        return io.BytesIO(json.dumps(response).encode("utf-8"))

    transport = litsearch.Http(opener=opener, polite=0)

    def invoke(*args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            assert litsearch.main(list(args)) == 0, stderr.getvalue()
        return stdout.getvalue()

    def view(name, snapshot, *flags):
        output = invoke("--from-json", snapshot, *flags)
        Path(name + ".json").write_text(output, encoding="utf-8", newline="\n")
        page = json.loads(output)
        count, size = BOUNDS[page["view"]]
        assert len(page.get("records", [])) <= count and len(output.encode("utf-8")) <= size
        return page

    def save(name, value):
        Path(name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def judgment(rec_id, decision, tier, reason_code, evidence_quote):
        return dict(rec_id=rec_id, decision=decision, tier=tier,
                    reason_code=reason_code, evidence_quote=evidence_quote)

    with chdir(directory), patch.object(litsearch.cli, "Http", return_value=transport):
        preflight = json.loads(invoke(*QUERY, "--explain"))
        assert preflight["sources"][0]["query_count"] == 2
        assert Path(invoke(*QUERY, "--save-snapshot", "candidates.json").strip()).is_file()
        broad = view("broad", "candidates.json")
        assert broad["counts"]["candidates"] == 6
        assert broad["merge_stats"]["doi_merged"] == 1

        queue = view("queue", "candidates.json", *REVIEW_RULES, "--view", "digest", "--bucket", "B")
        assert any(row["rec_id"] == "r4" and row["enrichment_eligible"] for row in queue["records"])
        invoke("--from-json", "candidates.json", *FACETS, "--enrich-snapshot", "enriched.json", "--id", "r4",
               "--enrich-budget", "1")
        enriched_queue = view("enriched-queue", "enriched.json", *REVIEW_RULES, "--view", "digest", "--bucket", "B")
        assert any(row["rec_id"] == "r4" and row["enrichment_status"] == "not_found"
                   for row in enriched_queue["records"])

        baseline = view("before-require", "enriched.json", *REVIEW_RULES)
        manifest = view("final", "enriched.json", *RULES)
        assert baseline["content_version"] == manifest["content_version"]
        assert baseline["counts"]["passed_require"] == 6
        assert manifest["counts"]["passed_require"] == 5
        assert manifest["coverage"]["parent_snapshot_id"] == broad["snapshot_id"]
        broad_digest = view("before-require-digest", "enriched.json", *REVIEW_RULES, "--view", "digest")
        digest_args = [*RULES, "--view", "digest", "--page-size", "2"]
        page = view("digest-1", "enriched.json", *digest_args)
        ids = []
        page_number = 1
        while True:
            ids.extend(row["rec_id"] for row in page["records"])
            if page["next_cursor"] is None:
                break
            page_number += 1
            page = view(f"digest-{page_number}", "enriched.json", *digest_args, "--cursor", page["next_cursor"])
        assert sorted(ids) == ["r1", "r2", "r4", "r5", "r6"]
        sample_ids = [row["rec_id"] for row in broad_digest["records"] if row["rec_id"] not in ids]
        assert sample_ids == ["r3"]
        sample_id = sample_ids[0]

        batch1 = view("details-1", "enriched.json", *RULES, "--view", "details",
                      "--id", "r1", "--id", "r2", "--id", "r5")
        batch2 = view("details-2", "enriched.json", *RULES, "--view", "details",
                      "--id", "r1", "--id", sample_id, "--id", "r4", "--id", "r5")
        assert [row["rec_id"] for row in batch2["records"]] == ["r1", "r3", "r4", "r5"]
        assert "doi" in batch1["records"][1]["truncated_fields"]

        core = judgment("r1", "include", 1, "repeated_field_sampling", "monthly for three years")
        for number, details, judgments in (
            (1, batch1, [core, judgment("r2", "include", 2, "supporting_method", "protocol was validated"),
                         judgment("r5", "include", 2, "supporting_data", "combined field counts and simulations")]),
            (2, batch2, [core, judgment(sample_id, "exclude", 3, "single_visit", "restricted to one day"),
                         judgment("r4", "pending", None, "missing_abstract", None),
                         judgment("r5", "pending", None, "unclear_sampling", "combined field counts and simulations")]),
        ):
            save(f"batch-{number}.json", {"snapshot_id": details["snapshot_id"],
                 "content_version": details["content_version"], "details": [f"details-{number}.json"],
                 "decisions": judgments})
        session = {
            "question": "Which ciliate studies use repeated field sampling in an estuary?",
            "criteria": {"include": ["Repeated field sampling", "Directly supporting methods and data"],
                         "exclude": ["Single-visit studies"]},
            "snapshot": "enriched.json", "manifest": "final.json",
            "rule_iterations": [{"args": [], "manifest": "broad.json", "snapshot": "candidates.json",
                                 "reason": "Inspect recall"},
                                {"args": REVIEW_RULES, "manifest": "before-require.json", "reason": "Check missing abstracts"},
                                {"args": RULES, "manifest": "final.json", "reason": "Require repeated sampling terms"}],
            "enrichment": [{"source": "candidates.json", "target": "enriched.json", "ids": ["r4"], "budget": 1}],
            "review_ids": sorted(ids) + sample_ids, "audit_samples": sample_ids,
            "audit_sample_reasons": {sample_id: "Appeared in before-require-digest.json only"},
        }
        command = [sys.executable, str(SCRIPTS / "merge_reviews.py"), "session.json", "delivery",
                   "batch-1.json", "batch-2.json"]
        mislabeled = dict(session["rule_iterations"][-1], manifest="before-require.json")
        save("session.json", {**session, "rule_iterations": [*session["rule_iterations"][:-1], mislabeled]})
        rejected = subprocess.run(command, capture_output=True, encoding="utf-8")
        assert rejected.returncode == 2 and "规则" in rejected.stderr and not Path("delivery").exists()

        save("session.json", {key: value for key, value in session.items() if key != "snapshot"})
        rejected = subprocess.run(command, capture_output=True, encoding="utf-8")
        assert rejected.returncode == 2 and "snapshot" in rejected.stderr and not Path("delivery").exists()

        save("session.json", session)
        subprocess.run(command, check=True)

        tiers = json.loads(Path("delivery/tiers.json").read_text(encoding="utf-8"))
        assert {tier: [row["rec_id"] for row in rows] for tier, rows in tiers.items()} == {
            "1": ["r1"], "2": ["r2"], "3": ["r3"], "pending": ["r4", "r5", "r6"],
        }
        assert len(tiers["1"][0]["findings"]) == 1
        assert Path("delivery/selected.doi.txt").read_text(encoding="utf-8").splitlines() == [
            "10.1000/core", f"10.1000/{long_doi_suffix.lower()}",
        ]
        audit = json.loads(Path("delivery/audit.json").read_text(encoding="utf-8"))
        assert audit["content_version"] == manifest["content_version"]
        assert audit["counts_by_tier"] == {"1": 1, "2": 1, "3": 1, "pending": 3}
        assert audit["source_window"]["limit"] == 8 and audit["audit_samples"] == ["r3"]
        assert audit["source_window"]["sources"] == ["crossref"]
        assert len(audit["source_window"]["queries"]) == preflight["sources"][0]["query_count"]
        assert audit["included_without_doi"] == []
        assert audit["missing_ids"] == ["r6"] and audit["conflicting_ids"] == ["r5"]
    assert not response_queue


if __name__ == "__main__":
    sys.path.insert(0, str(SCRIPTS.parents[3] / "src"))
    litsearch = __import__("litsearch")
    with tempfile.TemporaryDirectory(prefix="litsearch-workflow-") as temp:
        directory = Path(temp).resolve()
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("LITSEARCH_", "OPENALEX_", "CROSSREF_"))}
        env.update(APPDATA=str(directory), HOME=str(directory), USERPROFILE=str(directory))
        with patch.dict(os.environ, env, clear=True):
            run_example(litsearch, directory)
    print("Offline screening workflow passed.")
