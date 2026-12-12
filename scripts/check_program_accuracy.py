"""Compare a fresh local extraction with separately frozen references and adjudications."""

import argparse
import csv
import hashlib
import json
import math
import os
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

TARGET = 0.95
TYPES = {
    "应提": "requirement",
    "条件": "condition",
    "待定": "uncertain",
    "不计": "excluded",
}
STATUSES = {"complete", "partial", "missing", "unchecked", "excluded"}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprint(data):
    """Stable across JSON formatting changes, sensitive to all source/edge changes."""
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def by_id(records):
    rows = {}
    for row in records:
        rid = row.get("id")
        if not isinstance(rid, str) or not rid or rid in rows:
            raise ValueError("空标识或重复标识。")
        rows[rid] = row
    return rows


def metrics(checks, predictions=None):
    """One hit per frozen obligation and per reviewed primary decision location."""
    by_id(checks)
    obligations = [c for c in checks if c["type"] == "requirement"]
    n = len(obligations)
    names = (
        "expected",
        "complete",
        "partial",
        "missing",
        "unchecked",
        "recall",
        "precision",
        "predicted",
        "classified_recall",
        "hits",
    )
    result = dict.fromkeys(names)
    if not n:
        return dict(result, gate="structure_only")
    status = Counter(c["status"] for c in obligations)
    if set(status) - (STATUSES - {"excluded"}):
        raise ValueError("主项不能排除出分母。")
    for name in ("complete", "partial", "missing", "unchecked"):
        result[name] = status[name]
    result.update(expected=n)
    # A tagged location is not evidence of an independently reviewable demand.
    # These legacy obligation checks never decide source extraction acceptance.
    matched = [
        c
        for c in obligations
        if c["status"] in ("complete", "partial") and c["source_ids"]
    ]
    result["linked"] = len(matched)
    merged = [c["source_ids"][0] for c in matched if "误合" in c.get("tags", ())]
    result["shared_checks"] = len(merged)
    result["shared_sources"] = len(set(merged))
    locations = [c["source_ids"][0] for c in obligations if c["status"] == "complete"]
    if len(set(locations)) != len(locations):
        raise ValueError("多个完整主项共用评审位，须复核误合。")
    if status["unchecked"]:
        return dict(result, gate="pending_review")
    result["recall"] = status["complete"] / n
    if predictions is not None:
        if len(set(predictions)) != len(predictions):
            raise ValueError("需求清单有重复主项。")
        hits = len(set(locations).intersection(predictions))
        result.update(
            predicted=len(predictions),
            hits=hits,
            classified_recall=hits / n,
            precision=hits / len(predictions) if predictions else None,
        )
    return dict(result, gate="pending_review")


def source_metrics(program, reference, decisions):
    """Score printed units against a separate, pinned reference. No LLM inputs."""
    units = by_id(reference["units"])
    marks = by_id(decisions)
    items = by_id(program["items"])
    if (
        reference["sha256"] != program["sha256"]
        or reference["pages"] != program["pages"]
        or reference["scope"] != "full"
        or not units
        or units.keys() != marks.keys()
        or {a["page"] for u in units.values() for a in u["anchors"]}
        != set(range(1, program["pages"] + 1))
    ):
        raise ValueError("整文原文基准、页码或逐项核对记录不完整。")
    seen = Counter(i for m in decisions for i in m["source_ids"])
    rows = []
    for key, unit in units.items():
        mark = marks[key]
        restored, segmented = mark["restored"], mark["segmented"]
        ids = mark["source_ids"]
        if (
            any(v is not None and type(v) is not bool for v in (restored, segmented))
            or len(set(ids)) != len(ids)
            or not set(ids) <= items.keys()
            or not unit["anchors"]
            or unit["page"] != unit["anchors"][0]["page"]
            or (ids and items[ids[0]]["page"] != unit["page"])
            or (segmented and (len(ids) != 1 or seen[ids[0]] != 1))
        ):
            raise ValueError(f"{key} 的原文定位或独立边界无效。")
        # A correct transcription can span several fragments. A correct boundary
        # needs a unique owner, even when two obligations share the paragraph.
        if restored or segmented:
            for anchor in unit["anchors"]:
                box = anchor["box"]
                if not any(
                    items[i]["page"] == anchor["page"]
                    and all(
                        box[k] < items[i]["box"][k + 2]
                        and items[i]["box"][k] < box[k + 2]
                        for k in (0, 1)
                    )
                    for i in ids
                ):
                    raise ValueError(f"{key} 对照框与原文位置不相交。")
        pending = restored is None or segmented is None
        status = (
            "unchecked"
            if pending
            else "complete"
            if restored and segmented
            else "partial"
            if ids
            else "missing"
        )
        tags = [
            name
            for name, value in (("还原偏差", restored), ("拆分偏差", segmented))
            if value is False
        ]
        rows.append(
            dict(
                id=key,
                page=unit["page"],
                section=unit["section"],
                type="source",
                source_ids=ids,
                status=status,
                restored=restored,
                segmented=segmented,
                tags=tags,
                reason=mark["reason"],
                review_point=unit["kind"],
            )
        )
    # Count unmatched outputs in precision, even when no source was missed.
    for item in items.values():
        if item["id"] not in seen:
            rows.append(
                dict(
                    id="extra-" + item["id"],
                    page=item["page"],
                    section=item.get("section", ""),
                    type="source",
                    source_ids=[item["id"]],
                    status="partial",
                    tags=["多提"],
                    reason="输出未对应任何原文单元。",
                    segmented=False,
                )
            )
    n, m = len(units), len(items)
    summary = dict(
        units=n,
        items=m,
        restored=None,
        segmented=None,
        restoration=None,
        split_recall=None,
        split_precision=None,
    )
    if any(r["status"] == "unchecked" for r in rows):
        return rows, summary, "pending_review"
    restored = sum(r["restored"] for r in decisions)
    segmented = sum(r["segmented"] for r in decisions)
    summary.update(
        restored=restored,
        segmented=segmented,
        restoration=restored / n,
        split_recall=segmented / n,
        split_precision=segmented / m if m else None,
    )
    passed = restored >= math.ceil(TARGET * n) and segmented >= math.ceil(
        TARGET * max(n, m)
    )
    return rows, summary, "met" if passed else "below_target"


def align(program, reference, review, source_reference=None):
    """Fail closed on source changes. Do not transfer grades or IDs to new snapshots."""
    if program["sha256"] != review["sha256"] or program["pages"] != review["pages"]:
        raise ValueError("原件指纹或页数与复核记录不一致。")
    items = by_id(program["items"])
    frozen = by_id(reference)
    full = bool(frozen or source_reference is not None)
    scope = review.get("scope", "development" if full else "structure")
    if scope not in ({"development", "holdout"} if full else {"structure"}):
        raise ValueError("整文与结构节选的验收范围不匹配。")
    checks = by_id(review["checks"])
    # A structure-only oracle can carry source conflicts, never requirements.
    ancillary = {"structure"} if frozen else {"structure", "uncertain"}
    if set(frozen) != {k for k, c in checks.items() if c["type"] not in ancillary}:
        raise ValueError("复核记录与独立清单未一一对应。")
    stale = (
        fingerprint(program) != review["snapshot"]
        or review["version"] != program["version"]
    )
    output = []
    for key, check in checks.items():
        src = frozen.get(key)
        if check["status"] not in STATUSES or check["type"] not in set(
            TYPES.values()
        ) | {"structure"}:
            raise ValueError("复核类别或结论无效。")
        if src and (
            src["sha256"] != program["sha256"] or TYPES[src["verdict"]] != check["type"]
        ):
            raise ValueError("原件或参考主项的类型已改变。")
        # Keep independent source page/section to guide adjudication. Never guess live item IDs.
        if stale:
            output.append(
                dict(
                    {k: v for k, v in check.items() if k != "review_point"},
                    page=src["page"] if src else check["page"],
                    source_ids=[],
                    status="unchecked",
                    tags=["版本变更"],
                    reason="拆解快照已变化。请按独立原文清单重新核对。",
                )
            )
            continue
        ids = check["source_ids"]
        if not set(ids) <= set(items) or (
            ids and items[ids[0]]["page"] != check["page"]
        ):
            raise ValueError("复核定位不属于本次快照。")
        if check["status"] == "complete" and not ids:
            raise ValueError("完整项缺少独立原文定位。")
        if check["type"] == "requirement" and check["status"] == "complete":
            primary = items[ids[0]]
            if primary.get("continuation_of"):
                raise ValueError("跨页续段不能重复计为独立主项。")
            a = primary["box"]
            if not any(
                mark["page"] == primary["page"]
                and all(
                    a[k] < mark["box"][k + 2] and mark["box"][k] < a[k + 2]
                    for k in (0, 1)
                )
                for mark in src["anchors"]
            ):
                raise ValueError(f"{key} 对照框与独立原件位置不相交。")
        # A frozen reference describes what to inspect. It never supplies
        # content, classification or synthetic requirements to the extractor.
        clean = {k: v for k, v in check.items() if k != "review_point"}
        if src and isinstance(src.get("object"), str) and src["object"].strip():
            clean["review_point"] = src["object"].strip()
        output.append(clean)
    predictions = review.get("predictions")
    if (
        predictions is not None
        and not stale
        and (
            not set(predictions) <= set(items)
            or any(items[i].get("continuation_of") for i in predictions)
        )
    ):
        raise ValueError("需求清单不能引用其他文件的条目。")
    result = dict(
        key=review["key"],
        scope=scope,
        sha256=program["sha256"],
        pages=program["pages"],
        version=program["version"],
        snapshot=fingerprint(program),
        reference_sha256=review.get("reference_sha256"),
        checked=not stale,
        checks=output,
        summary=metrics(output, None if stale else predictions),
    )
    if source_reference is not None:
        result["source_reference_sha256"] = review.get("source_reference_sha256")
        if stale:
            result["summary"]["gate"] = "pending_review"
        else:
            rows, score, gate = source_metrics(
                program, source_reference, review["source_checks"]
            )
            by_id(output + rows)
            output.extend(rows)
            result["summary"].update(source=score, gate=gate)
    elif "source_checks" in review:
        raise ValueError("缺少原文基准。")
    if not stale and review.get("structure"):
        result["structure"] = review["structure"]
    return result


def extract(pdf, sha):
    from reqpilotx.application.extraction.program_items import compile_program
    from reqpilotx.application.fast_source_capture import capture_fast_source

    with TemporaryDirectory() as tmp:
        root = Path(tmp) / "capture"
        capture_fast_source(pdf, output_dir=root, expected_sha256=sha)
        return compile_program(root)


def load_cases(suite, snapshots=None):
    base = suite.parent
    cases = by_id(json.loads(suite.read_bytes())["cases"])
    if not cases:
        raise ValueError("空验收集。")
    reports = []
    for key, case in cases.items():

        def read_verified(field):
            path = base / case[field]
            if digest(path) != case[field + "_sha256"]:
                raise ValueError(f"{key} 的 {field} 指纹与基准不一致。")
            return path

        pdf = read_verified("pdf")
        source = (
            json.loads(read_verified("source_reference").read_bytes())
            if "source_reference" in case
            else None
        )
        ref = (
            json.loads(read_verified("reference").read_bytes())
            if "reference" in case
            else []
        )
        if not ref and source is None:
            raise ValueError("没有可用的独立基准。")
        review = json.loads(read_verified("review").read_bytes())
        if (
            review["key"] != key
            or case["pdf_sha256"] != review["sha256"]
            or case.get("reference_sha256") != review.get("reference_sha256")
            or case.get("source_reference_sha256")
            != review.get("source_reference_sha256")
        ):
            raise ValueError("验收对象、独立清单和复核记录不对应。")
        if isinstance(ref, dict):
            if ref.get("sample_sha256") != review["sha256"] or not review.get(
                "structure"
            ):
                raise ValueError("独立结构预标与复核记录不对应。")
            ref = []
        if snapshots is None:
            program = extract(pdf, review["sha256"])
        else:
            if not key.isalnum():
                raise ValueError("快照文件名不安全。")
            program = json.loads((snapshots / (key + ".json")).read_bytes())
        reports.append(align(program, ref, review, source))
    return dict(target=TARGET, documents=reports)


def compare_previous(report, previous):
    """Compare by frozen requirement keys only, never source IDs or ordinal positions."""
    for current in report["documents"]:
        if not current["checked"]:
            continue
        prior = next(
            (d for d in previous["documents"] if d["key"] == current["key"]), None
        )
        if not prior or not prior.get("checked"):
            continue
        if (
            prior["sha256"] != current["sha256"]
            or prior.get("reference_sha256") != current.get("reference_sha256")
            or not (
                current.get("reference_sha256")
                or current.get("source_reference_sha256")
            )
        ):
            raise ValueError("原件或独立参考已变化，不能直接比较。")
        rows = by_id(prior["checks"])
        current["previous"] = {
            "version": prior["version"],
            "summary": metrics(prior["checks"]),
        }
        for c in current["checks"]:
            if c["type"] == "source" and prior.get(
                "source_reference_sha256"
            ) != current.get("source_reference_sha256"):
                continue
            old = rows.get(c["id"])
            if old and old["type"] == c["type"]:
                c["previous_status"] = old["status"]


def write_report(report, out):
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    (out / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    template = Path(__file__).parent / "templates/program_accuracy.html"
    safe = json.dumps(report, ensure_ascii=False).replace("<", "\\u003c")
    html = template.read_text(encoding="utf-8").replace("__REPORT__", safe)
    (out / "accuracy.html").write_text(html, encoding="utf-8")
    with (out / "checklist.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "文件序号",
                "版本",
                "类别",
                "独立清单编号",
                "参考位置",
                "核对点",
                "页码",
                "原文条目",
                "结论",
                "上一版结论",
                "问题类别",
                "说明",
                "验收范围",
                "原文还原",
                "条目拆分",
            ]
        )
        for doc in report["documents"]:
            for c in doc["checks"]:
                fields = [
                    doc["key"],
                    doc["version"],
                    c["type"],
                    c["id"],
                    c["section"],
                    c.get("review_point", ""),
                    c["page"],
                    " / ".join(c["source_ids"]),
                    c["status"],
                    c.get("previous_status", ""),
                    " / ".join(c["tags"]),
                    c["reason"],
                    doc["scope"],
                    *[
                        ("通过" if c[k] else "偏差") if c.get(k) is not None else ""
                        for k in ("restored", "segmented")
                    ],
                ]
                writer.writerow(
                    [
                        "'" + v
                        if isinstance(v, str)
                        and v.lstrip().startswith(("=", "+", "-", "@"))
                        else v
                        for v in fields
                    ]
                )


def main():
    os.umask(0o077)
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [
        str(root / "packages/engine/src"),
        str(root / "apps/server/src"),
        str(root / "prototype"),
    ]
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--suite",
        type=Path,
        required=True,
        help="Private suite with pinned sources, independent references and adjudications",
    )
    p.add_argument(
        "--snapshots",
        type=Path,
        help="Use previously extracted key.json files instead of extracting PDFs",
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--previous",
        type=Path,
        help="Optional prior report for exactly the same sources and frozen labels",
    )
    p.add_argument(
        "--require-target",
        action="store_true",
        help="Exit nonzero if any full-document gate is unmet or unverifiable",
    )
    args = p.parse_args()
    result = load_cases(args.suite, args.snapshots)
    if args.previous:
        compare_previous(result, json.loads(args.previous.read_bytes()))
    write_report(result, args.out)
    for doc in result["documents"]:
        print(doc["key"], doc["version"], doc["summary"])
    if any(not doc["checked"] for doc in result["documents"]):
        raise SystemExit("拆解依据有变化，过期分数已撤回。请重新核对。")
    full = [d for d in result["documents"] if d["scope"] != "structure"]
    if args.require_target and (
        not full or any(d["summary"]["gate"] != "met" for d in full)
    ):
        raise SystemExit("尚未验证每份整文的原文还原和条目拆分均达到 95%。")


if __name__ == "__main__":
    main()
