"""Bidirectional navigation between a literal variable and its source parameter row."""

import re
from collections import defaultdict


_SYMBOL = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z][A-Za-z0-9_]{1,63}(?![A-Za-z0-9_-])")


def _section(item):
    return tuple(item.get("section_path", ())) or item.get("section")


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


def _link(source, target, kind, key, span):
    link = dict(
        kind=kind,
        label=f"{'参数' if kind == '表' else '正文'} {key}",
        id=target.get("id", ""),
        page=target.get("page"),
        parameter=key,
        span=span,
    )
    refs = source.setdefault("references", [])
    if link not in refs:
        refs.append(link)


def bind_clause_links(items, tables):
    """Do not merge text or transfer a row's note to the surrounding paragraph."""
    candidates = defaultdict(list)
    owners = {}
    for item in items:
        if item["kind"] == "表":
            owners[item["id"], item["page"]] = (
                item.get("logical_table") or item["table"]
            )
        if _section(item) and (key := _parameter(item, tables)):
            candidates[_section(item), key].append(item)
    for source in items:
        if source["kind"] != "正文" or not _section(source):
            continue
        # An explicit table citation takes precedence over page proximity.
        named = {
            owners.get((ref["id"], ref["page"]))
            for ref in source.get("references", [])
            if ref["kind"] == "表" and not ref.get("parameter")
        }
        seen = set()
        for match in _SYMBOL.finditer(source["text"]):
            key = match.group()
            rows = candidates.get((_section(source), key))
            if not rows or key in seen:
                continue
            seen.add(key)
            if named:
                rows = [r for r in rows if owners[r["id"], r["page"]] in named]
                if not rows:
                    _link(source, {}, "表", key, list(match.span()))
                    continue
            distance = min(abs(r["page"] - source["page"]) for r in rows)
            nearest = [r for r in rows if abs(r["page"] - source["page"]) == distance]
            # Two rows on the same page remain ambiguous even if one is first.
            target = nearest[0] if len(nearest) == 1 else {}
            span = list(match.span())
            _link(source, target, "表", key, span)
            if target:
                _link(target, source, "正文", key, span)
