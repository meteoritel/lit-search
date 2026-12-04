"""按快照和 rec_id 汇总文献判读批次。"""

import argparse
import json
import sys
from collections import defaultdict
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory


sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "src"))
norm_doi = import_module("litsearch").norm_doi

IDENTITY = ("snapshot_id", "content_version")
TIERS = {"include": (1, 2), "exclude": (3,), "pending": (None,)}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_batch(path, identity):
    batch = read_json(path)
    if any(batch[key] != value for key, value in identity.items()):
        raise ValueError(f"批次和 Manifest 的快照版本不一致：{path}")
    evidence = defaultdict(list)
    for filename in batch["details"]:
        detail_path = path.parent / filename
        page = read_json(detail_path)
        if page["view"] != "details" or any(page[key] != value for key, value in identity.items()):
            raise ValueError(f"详情页类型或快照版本不匹配：{detail_path}")
        for row in page["records"]:
            evidence[row["rec_id"]].append(row)

    for finding in batch["decisions"]:
        rec_id = finding["rec_id"]
        decision, tier = finding["decision"], finding["tier"]
        reason, quote = finding["reason_code"], finding["evidence_quote"]
        if (tier is not None and type(tier) is not int) or tier not in TIERS.get(decision, ()):
            raise ValueError(f"无效的 decision/tier：{path} {rec_id}")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"缺少 reason_code：{path} {rec_id}")
        rows = evidence.get(rec_id)
        if not rows:
            raise ValueError(f"缺少对应的详情：{path} {rec_id}")
        if quote is None:
            valid_quote = decision == "pending"
        else:
            valid_quote = isinstance(quote, str) and bool(quote.strip()) and any(
                quote in (row[field] or "") for row in rows for field in ("title", "abstract")
            )
        if not valid_quote:
            raise ValueError(f"引句须来自详情页的题名或摘要片段：{path} {rec_id}")
        metadata = {field: rows[0][field] for field in ("title", "year", "venue", "abstract_source")}
        if "doi" not in rows[0].get("truncated_fields", []):
            metadata["doi"] = norm_doi(rows[0]["doi"])
        yield rec_id, metadata, (decision, tier, reason, quote)


def merge_reviews(session_path, batch_paths):
    session = read_json(session_path)
    manifest = read_json(session_path.parent / session["manifest"])
    if manifest["view"] != "manifest":
        raise ValueError("session.manifest 必须指向最终 Manifest")
    identity = {key: manifest[key] for key in IDENTITY}
    review_ids = list(dict.fromkeys(session["review_ids"]))
    expected = set(review_ids)
    audit_samples = session.get("audit_samples", [])
    if set(audit_samples) - expected:
        raise ValueError("audit_samples 中的 ID 必须在 review_ids 中")

    evidence = defaultdict(dict)
    metadata = {}
    for path in batch_paths:
        for rec_id, record, judgment in read_batch(path, identity):
            if rec_id not in expected:
                raise ValueError(f"判读 ID 不在 review_ids 中：{path} {rec_id}")
            metadata[rec_id] = record
            evidence[rec_id].setdefault(judgment, set()).add(str(path))

    tiers = {key: [] for key in ("1", "2", "3", "pending")}
    selected = {}
    missing, conflicts, included_without_doi = [], [], []
    for rec_id in review_ids:
        judgments = evidence[rec_id]
        positions = {(decision, tier) for decision, tier, _, _ in judgments}
        row = {"rec_id": rec_id, **metadata.get(rec_id, {}), "findings": [
            {"decision": decision, "tier": tier, "reason_code": reason, "evidence_quote": quote,
             "batches": sorted(paths)}
            for (decision, tier, reason, quote), paths in judgments.items()
        ]}
        decision, tier = "pending", None
        if not positions:
            missing.append(rec_id)
            row["reason_code"] = "missing_review"
        elif len(positions) > 1:
            conflicts.append(rec_id)
            row["reason_code"] = "conflicting_reviews"
        else:
            decision, tier = positions.pop()
        row.update(decision=decision, tier=tier)
        tiers[str(tier) if tier is not None else "pending"].append(row)
        if decision == "include":
            if doi := row.get("doi"):
                selected[doi] = None
            else:
                included_without_doi.append(rec_id)

    audit = {
        **session, **identity, "coverage": manifest["coverage"], "windows": manifest["windows"],
        "screening_counts": manifest["counts"], "counts_by_tier": {key: len(rows) for key, rows in tiers.items()},
        "batch_files": [str(path) for path in batch_paths], "missing_ids": missing, "conflicting_ids": conflicts,
        "included_without_doi": included_without_doi, "decisions": tiers,
    }
    return tiers, "".join(f"{doi}\n" for doi in selected), audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("batches", nargs="*", type=Path)
    args = parser.parse_args()
    try:
        tiers, dois, audit = merge_reviews(args.session, args.batches)
        if args.output_dir.exists():
            raise FileExistsError(f"输出目录已存在：{args.output_dir}")
        with TemporaryDirectory(dir=args.output_dir.parent) as tmp:
            staging = Path(tmp) / "delivery"
            staging.mkdir()
            (staging / "selected.doi.txt").write_text(dois, encoding="utf-8", newline="\n")
            for filename, data in (("tiers.json", tiers), ("audit.json", audit)):
                (staging / filename).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                                                encoding="utf-8", newline="\n")
            staging.rename(args.output_dir)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"文献判读汇总失败：{exc}\n")


if __name__ == "__main__":
    main()
