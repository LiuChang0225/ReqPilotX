"""Bidirectional navigation between a literal variable and its source parameter row."""

import re
from collections import defaultdict

from .program_layout import MEDIA_REF
from .program_list_context import _CONDITION_LABEL, _reference, _section
from .program_text import MEASUREMENT


_SYMBOL = re.compile(
    r"(?<![A-Za-z0-9_-])(?<![A-Za-z0-9_]\.)[A-Za-z][A-Za-z0-9_]{1,63}"
    r"(?![A-Za-z0-9_-]|\.[A-Za-z0-9_])"
)
_CLAUSE = re.compile(r"(?:\bFig\.|[^；;。！？!?.]|\.(?!\s|$))+", re.I)
_CONDITION = re.compile(
    rf"^\s*(?:[a-z0-9]{{1,3}}[)）]\s*)?(?:(?:注|note)\s*[：:]\s*)?"
    rf"(?:{_CONDITION_LABEL}\s*[：:=]\s*(?P<field>.+)|"
    r"(?:仅[在当]|只在|当|在)\s*(?P<temporal>.+?)(?:时|的情况下|下)$|"
    r"(?:若|如果|仅限(?:于)?|(?:only\s+(?:if|when)|if|when)\b)\s*(?P<guard>.+)|"
    r"(?P<exception>(?:除非|unless\b).+)|(?P<bare>[\w /+-]{2,80})(?<!小)时)$",
    re.I,
)
_CONDITION_COLUMN = re.compile(_CONDITION_LABEL, re.I)
_CONDITION_REVIEW = "适用条件表述不同，请核对正文、图示或原表各自的适用范围。"


def _conditions(text):
    """Collect printed guards and explicitly labelled conditions."""
    return {
        " ".join(value.split())
        for part in re.split(r"[；;。！？!?\n|，,]", text)
        if (match := _CONDITION.fullmatch(part.strip().rstrip(".:：")))
        for value in match.groups()
        if value and value.strip()
    }


def _single_condition(conditions):
    return next(iter(conditions)) if len(conditions) == 1 else None


def _row_conditions(row, tables, by_id):
    """Read the physical row and any note that explicitly points back to it."""
    conditions = _conditions(row["text"])
    for link in row.get("shared_notes", ()):
        note = by_id.get(link.get("id"))
        if (
            note
            and note["kind"] == "表注"
            and row["id"] in note.get("shared_with", ())
            and _owner(note) == _owner(row)
            and not (note.get("pending_binding") or note.get("review_reason"))
            and all(
                note.get(k) == link.get(k) for k in ("text", "table", "page", "rows")
            )
        ):
            conditions.update(_conditions(note["text"]))
    grid = tables.get(row.get("table"), {})
    heading = tables.get(row.get("header_from"), grid)
    header_rows = row.get("header_rows") or heading.get("header_rows")
    rows = row.get("rows")
    if not header_rows or not rows or heading.get("cols") != grid.get("cols"):
        return conditions
    columns = {
        cell["col"]
        for cell in heading.get("cells", ())
        if header_rows[0] <= cell["row"] + 1 <= header_rows[-1]
        and cell.get("cs", 1) == 1
        and _CONDITION_COLUMN.fullmatch(cell["text"].strip())
    }
    for cell in grid.get("cells", ()):
        text = cell["text"].strip()
        if (
            cell["col"] in columns
            and cell.get("cs", 1) == 1
            and cell["row"] + 1 <= rows[-1]
            and cell["row"] + cell.get("rs", 1) >= rows[0]
            and not cell.get("review_reason")
            and text
        ):
            conditions.update(_conditions(text) or {" ".join(text.split())})
    return conditions


def _review(source, message):
    reason = source.get("review_reason") or ""
    if message not in reason.splitlines():
        source["review_reason"] = "\n".join(filter(None, (reason, message)))


def _parameter(item, tables):
    key = item.get("row_key", "")
    if (
        item["kind"] != "表"
        or not key
        or not item.get("rows")
        or item.get("continuation_of")
        or not _SYMBOL.fullmatch(key)
        or not (
            re.search(r"[0-9_]", key)
            or (len(key) >= 3 and not key.isupper() and not key.islower())
        )
    ):
        return None
    grid = tables.get(item["table"], {})
    schema = grid.get("schema", {})
    if schema.get("mode") != "parameter":
        return None
    row = item["rows"][0] - 1
    matches = [
        cell
        for cell in grid.get("cells", ())
        if cell["row"] == row and cell["col"] == schema.get("col", 0)
    ]
    if len(matches) == 1 and matches[0]["text"].strip() == key:
        return key
    return None


def _link(source, target, kind, key, span, *, navigation_only=False):
    link = dict(
        kind=kind,
        id=target.get("id", ""),
        page=target.get("page"),
        parameter=key,
    )
    refs = source.setdefault("references", [])
    ref = next(
        (ref for ref in refs if all(ref.get(k) == v for k, v in link.items())), None
    )
    if ref is None:
        ref = dict(link, label=f"{'参数' if kind == '表' else '正文'} {key}")
        refs.append(ref)
    ref["span"] = span
    if navigation_only:
        ref["navigation_only"] = True


def _owner(row):
    return row.get("logical_table") or row.get("table")


def _target(rows, named):
    # A page number is a locator, not evidence of which definition applies.
    candidates = [row for row in rows if not named or _owner(row) in named]
    return candidates[0] if len(candidates) == 1 else None


def _anchor(ref, items_by_id):
    target = items_by_id.get(ref.get("id"))
    if (
        target
        and target["kind"] == ref.get("kind")
        and target["page"] == ref.get("page")
    ):
        return target
    return None


def _row_family(row, fragments):
    yield row
    for part in fragments.get(row["id"], ()):
        side = part.get("continuation_side", "after")
        if (
            side in ("before", "after")
            and not part.get("pending_binding")
            and _owner(part) == _owner(row)
            and part["page"] == row["page"] + (-1 if side == "before" else 1)
        ):
            yield part


def _bound_span(source, target, key, spans):
    for origin, destination in ((source, target), (target, source)):
        for ref in origin.get("references", ()):
            if (
                ref.get("id") == destination["id"]
                and ref.get("page") == destination["page"]
                and ref.get("kind") == destination["kind"]
                and ref.get("parameter") == key
                and ref.get("span") in spans
            ):
                return ref["span"]
    return spans[0]


def _inherited_conditions(source, by_id):
    """Only follow a verified forward edge to the actual list introduction."""
    guards = set()
    for ref in source.get("references", ()):
        if (
            ref.get("kind") != "正文"
            or ref.get("navigation_only")
            or ref.get("label") not in ("清单引文", "所属状态", "同组前文")
        ):
            continue
        parent = _anchor(ref, by_id)
        if parent and _section(parent) == _section(source):
            guards.update(_conditions(parent["text"]))
    return guards


def _cited_media(clause, media):
    """Use the same printed label as bind_media_references, including Fig. N."""
    for match in MEDIA_REF.finditer(clause):
        kind = "图" if match[1][0].lower() in ("图", "f") else "表"
        label = kind + match[2]
        if label in media:
            yield kind, media[label]


def _compare_media(source, targets, guards):
    printed = {condition for _, condition in targets}
    for target, condition in targets:
        # Without a body guard, two contradictory sources in the same
        # clause both require review. Do not compare neighbouring sentences.
        if (guards and guards != {condition}) or (not guards and len(printed) > 1):
            _review(source, _CONDITION_REVIEW)
            _reference(target, source, "适用条件待核正文", navigation_only=True)


def bind_clause_links(items, tables):
    """Do not merge text or transfer a row's note to the surrounding paragraph."""
    candidates = defaultdict(list)
    by_id = {item["id"]: item for item in items}
    fragments = defaultdict(list)
    table_rows = defaultdict(list)
    for item in items:
        if item["kind"] == "表":
            if parent := item.get("continuation_of"):
                fragments[parent].append(item)
            elif item.get("table_role") not in ("header", "section", "section_figure"):
                table_rows[_owner(item)].append(item)
            if (section := _section(item)) and (key := _parameter(item, tables)):
                candidates[section, key].append(item)

    condition_by_row = {}

    def row_condition(row):
        rid = row["id"]
        if rid not in condition_by_row:
            condition_by_row[rid] = _single_condition(
                {
                    value
                    for part in _row_family(row, fragments)
                    for value in _row_conditions(part, tables, by_id)
                }
            )
        return condition_by_row[rid]

    for source in items:
        if source["kind"] != "正文":
            continue
        section = _section(source)
        inherited = _inherited_conditions(source, by_id)
        media = {
            ref["label"].replace(" ", ""): _anchor(ref, by_id)
            for ref in source.get("references", ())
            if ref.get("kind") in ("表", "图")
            and ref.get("label")
            and not ref.get("parameter")
        }
        matches = defaultdict(list)
        for clause in _CLAUSE.finditer(source["text"]):
            guards = _conditions(clause[0]) | inherited
            media_conditions = []
            named = set()
            for kind, cited in _cited_media(clause[0], media):
                if kind == "表":
                    named.add(_owner(cited or {}))
                if not cited:
                    continue
                if kind == "图":
                    condition = _single_condition(_conditions(cited["text"]))
                else:
                    # A caption reference alone cannot select a row in a matrix.
                    rows = table_rows[_owner(cited)]
                    condition = row_condition(rows[0]) if len(rows) == 1 else None
                if condition:
                    media_conditions.append((cited, condition))
            _compare_media(source, media_conditions, guards)
            for match in _SYMBOL.finditer(clause[0]):
                rows = candidates.get((section, match[0]))
                if rows:
                    span = [clause.start() + offset for offset in match.span()]
                    matches[match[0]].append((span, guards, _target(rows, named)))
        for key, occurrences in matches.items():
            target = occurrences[0][2]
            if not target or any(row is not target for _, _, row in occurrences):
                # Offer the original rows for inspection, outside evidence links.
                source.setdefault("parameter_candidates", {})[key] = [
                    row["id"] for row in candidates[section, key]
                ]
                _link(source, {}, "表", key, occurrences[0][0])
                _review(source, f"参数 {key} 的原表行归属待核对。")
                continue
            condition = row_condition(target)
            disputed_parameter = condition and any(
                guards and guards != {condition} for _, guards, _ in occurrences
            )
            span = _bound_span(
                source, target, key, [value for value, _, _ in occurrences]
            )
            _link(source, target, "表", key, span, navigation_only=disputed_parameter)
            _link(target, source, "正文", key, span, navigation_only=True)
            if disputed_parameter:
                _review(source, _CONDITION_REVIEW)


_CLAUSE_CITATION = re.compile(
    r"(?:见|按(?:照)?|参照|依据|\b(?:see|clause|section)\s+)\s*"
    r"(?P<number>[1-9]\d{0,2}(?:[.．]\d{1,3})+)(?![.．]?\d|[A-Za-z])",
    re.I,
)
_ROW_CITATION = re.compile(
    r"\s*(?:中(?:的)?|内(?:的)?|[,，]?\s*\brow\b)\s*"
    r"(?P<key>[a-z][a-z0-9_-]*\d[a-z0-9_-]*)(?![a-z0-9_-]|[.．]\d)",
    re.I,
)


def _resolve_row_references(source, by_key, by_id):
    """Refine a caption link only within the uniquely identified logical table."""
    named = defaultdict(dict)
    for match in MEDIA_REF.finditer(source["text"]):
        if match[1][0].lower() in ("表", "t"):
            if cited := _ROW_CITATION.match(source["text"], match.end()):
                named["表" + match[2]][cited["key"]] = None
    if not named:
        return
    refs = []
    for ref in source["references"]:
        label = ref["label"]
        if label not in named or not (grid := _anchor(ref, by_id)):
            refs.append(ref)
            continue
        for key in named[label]:
            rows = [r for r in by_key[key] if _owner(r) == _owner(grid)]
            # An unknown or ambiguous key must not lead to the first row.
            target = rows[0] if len(rows) == 1 else {}
            refs.append(
                dict(
                    ref,
                    id=target.get("id", ""),
                    page=target.get("page"),
                    label=f"{label} · {key}",
                    row_key=key,
                )
            )
    source["references"] = refs


def bind_clause_navigation(items):
    """Resolve printed cross-references without transferring neighbouring limits."""
    by_number = defaultdict(list)
    by_key = defaultdict(list)
    by_id = {r["id"]: r for r in items}
    for i, item in enumerate(items):
        if item["kind"] in ("正文", "章节") and item.get("label"):
            by_number[item["label"].replace("．", ".")].append(item)
        if (
            item["kind"] == "表"
            and item.get("row_key")
            and not item.get("continuation_of")
        ):
            by_key[item["row_key"]].append(item)
        # The printed number belongs to the first fragment only. The source
        # path and links keep independently reviewable fragments together.
        split = item.get("split")
        if split and 1 < split["index"] <= i + 1:
            head = items[i + 1 - split["index"]]
            if (
                head.get("label")
                and head.get("split") == {"index": 1, "count": split["count"]}
                and head["page"] == item["page"]
                and _section(head) == _section(item)
            ):
                label = head["label"]
                _reference(item, head, f"条款 {label} 首段", navigation_only=True)
                _reference(
                    head,
                    item,
                    f"条款 {label} 第 {split['index']} 段",
                    navigation_only=True,
                )

    for source in items:
        if source["kind"] == "正文" and source.get("references"):
            _resolve_row_references(source, by_key, by_id)

    # A named state row and the bilingual state heading can be cross-checked
    # only when both are unique in the same section. Never import an exception.
    states = defaultdict(list)
    for entry in items:
        if entry["kind"] == "正文" and (name := re.fullmatch(
            r"[a-zA-Z][)）]\s*([A-Za-z][A-Za-z0-9 -]{0,55} (?:Mode|State))\s+[\u3400-\u9fff]+(?:模式|状态)",
            entry["text"],
        )):
            states[name[1], _section(entry)].append(entry)
    for (name, section), headings in states.items():
        targets = [r for r in by_key.get(name, ()) if _section(r) == section]
        if section and len(headings) == len(targets) == 1:
            _reference(headings[0], targets[0], f"原表行 {name}", navigation_only=True)
            _reference(targets[0], headings[0], f"状态条款 {name}", navigation_only=True)

    # Require an exact citation in the grid AND its exact row key in
    # the original clause. A nearby decimal or similar key is not a link.
    for key, rows in by_key.items():
        if len(rows) != 1 or not _SYMBOL.fullmatch(key):
            continue
        row = rows[0]
        for match in _CLAUSE_CITATION.finditer(row["text"]):
            number = match["number"].replace("．", ".")
            clauses = by_number[number]
            if len(clauses) != 1 or MEASUREMENT.match(
                row["text"][match.start("number") :].replace("．", ".")
            ):
                continue
            clause = clauses[0]
            if clause["kind"] != "正文" or key not in _SYMBOL.findall(clause["text"]):
                continue
            _reference(row, clause, f"条款 {number}", navigation_only=True)
            _reference(clause, row, f"原表行 {key}", navigation_only=True)
