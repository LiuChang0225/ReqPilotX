"""Add frozen source excerpts to a *private* review copy without modifying the score report."""

import argparse
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def attach_evidence(report, suites):
    references = {}
    for suite in suites:
        for case in json.loads(suite.read_bytes())["cases"]:
            for field in ("reference", "source_reference"):
                if field in case:
                    references[case[field + "_sha256"]] = suite.parent / case[field]

    for doc in report["documents"]:
        if doc.get("checked") is False or doc.get("scope") == "structure":
            continue
        for field in ("reference", "source_reference"):
            key = doc.get(field + "_sha256")
            if not key:
                continue
            data = references[key].read_bytes()
            if hashlib.sha256(data).hexdigest() != key:
                raise ValueError("独立清单指纹不符，不能转移原文摘录。")
            ref = json.loads(data)
            source = field == "source_reference"
            rows = ref["units"] if source else ref
            by_id = {r["id"]: r for r in rows}
            if len(by_id) != len(rows) or any(
                r["sha256"] != doc["sha256"] for r in ([ref] if source else rows)
            ):
                raise ValueError("独立清单条目重复或原件不符。")
            for check in doc["checks"]:
                if (check.get("type") == "source") != source:
                    continue
                row = by_id.get(check["id"])
                if row and source:
                    check["excerpt"] = "\n".join(
                        a.get("text", "") for a in row["anchors"]
                    )
                elif row and isinstance(row.get("source"), str):
                    check["excerpt"] = row["source"]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--suite", required=True, type=Path, action="append")
    parser.add_argument("--storage", required=True, type=Path)
    args = parser.parse_args()
    storage = args.storage.resolve(strict=True)
    if not any(storage.glob("*/state.json")):
        parser.error("Choose the program-v3 directory with local review tasks.")
    audit = attach_evidence(json.loads(args.report.read_bytes()), args.suite)
    with NamedTemporaryFile(dir=storage, delete=False) as stream:
        stream.write(json.dumps(audit, ensure_ascii=False).encode("utf-8"))
    os.replace(stream.name, storage / "accuracy.json")


if __name__ == "__main__":
    main()
