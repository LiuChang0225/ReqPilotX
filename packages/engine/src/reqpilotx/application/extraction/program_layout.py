"""Deterministic layout reconciliation. All coordinates in unrotated PDF points."""

import re
from statistics import median

from pymupdf import Rect

FIGURE = re.compile(r"^(?:图\s*[A-Z]?[.．]?\s*\d+|Fig(?:ure)?\.?\s*\d+)", re.IGNORECASE)
TABLE = re.compile(r"^(?:表\s*[A-Z]?[.．]?\s*\d+|Table\s*\d+)", re.IGNORECASE)
NUMBER = re.compile(r"^(\d{1,3}(?:[.．]\d{1,3})*)[.．]?\s+([^\d\s].*)")
MARKER = re.compile(r"^(?:[（(]?[a-zA-Z0-9]{1,3}[)）、]|[•●○◆▪■▶]|——)")
UNIT = re.compile(
    r"^(?:序号|编号|试验编号|项目|No\.?|ID|序|测试项目|参数|试验项目|测试编号|Item|试验名称|Test\s*(?:no\.?|item))$",
    re.IGNORECASE,
)


def contains(box, other):
    return (
        Rect(other).get_area() > 0
        and (Rect(box) & Rect(other)).get_area() >= 0.94 * Rect(other).get_area()
    )


def inside(box, other):
    return (
        (other[0] + other[2]) / 2 >= box[0]
        and (other[0] + other[2]) / 2 <= box[2]
        and box[1] <= (other[1] + other[3]) / 2 <= box[3]
    )


def union(boxes):
    r = Rect()
    for b in boxes:
        r |= Rect(b)
    return list(r)


def grid(box, cells, ref, rows, cols):
    return {
        "box": list(box),
        "cells": cells,
        "ref": ref,
        "rows": rows,
        "cols": cols,
        "embedded": [],
        "children": [],
    }


def native_grid(node):
    t = node["table_payload"]
    cells = [
        {
            "row": c["row"],
            "col": c["column"],
            "box": c["native_locator"]["bbox"],
            "text": c["raw_text"].strip(),
            "rs": c["row_span"],
            "cs": c["column_span"],
        }
        for c in t["cells"]
    ]
    return grid(
        node["native_locator"]["bbox"],
        cells,
        node["source_node_id"],
        t["row_count"],
        t["column_count"],
    )


def strict_grid(t, ref):
    cells = []
    y = [row.bbox[1] for row in t.rows]
    x = sorted({b[0] for b in t.cells if b})
    for i, (row, values) in enumerate(zip(t.rows, t.extract())):
        for j, (box, v) in enumerate(zip(row.cells, values)):
            if not box:
                continue
            cells.append(
                {
                    "row": i,
                    "col": j,
                    "box": list(box),
                    "text": (v or "").strip(),
                    "rs": 1 + sum(box[1] + 1 < a < box[3] - 1 for a in y),
                    "cs": 1 + sum(box[0] + 1 < a < box[2] - 1 for a in x),
                }
            )
    return grid(t.bbox, cells, ref, t.row_count, t.col_count)


def split_grid(g):
    # Vertical page borders can connect two unrelated grids across paragraphs.
    populated = [c for c in g["cells"] if c["box"] and c["text"]]
    if len(populated) < 8:
        return [g]
    h = median(c["box"][3] - c["box"][1] for c in populated)
    for c in populated:
        if (
            g["cols"] < 4
            or c["cs"] < g["cols"]
            or c["box"][3] - c["box"][1] < max(80, h * 4)
        ):
            continue
        if len(c["text"].splitlines()) < 4 or c["row"] < 2 or c["row"] >= g["rows"] - 2:
            continue
        parts = []
        for cells in (
            [a for a in g["cells"] if a["row"] < c["row"]],
            [a for a in g["cells"] if a["row"] > c["row"]],
        ):
            first = min(a["row"] for a in cells)
            parts.append(
                grid(
                    union(a["box"] for a in cells if a["box"]),
                    [dict(a, row=a["row"] - first) for a in cells],
                    g["ref"],
                    max(a["row"] for a in cells) - first + 1,
                    g["cols"],
                )
            )
        return parts
    return [g]


def reconcile(page, nodes, lines, drawings):
    """Use ruled lines to separate merged grids and reject overlapping header shards."""
    original = [
        native_grid(x)
        for x in nodes
        if x.get("table_payload") and x["native_locator"]["bbox"]
    ]
    if not original:
        return []
    strict = []
    if not page.rotation and drawings:
        finder = page.find_tables(strategy="lines_strict", paths=drawings)
        for t in finder.tables:
            if t.col_count < 2:
                continue
            hits = [
                g
                for g in original
                if contains(g["box"], t.bbox)
                or contains(t.bbox, g["box"])
                or (Rect(t.bbox) & Rect(g["box"])).get_area()
                > 0.6 * Rect(t.bbox).get_area()
            ]
            if not hits:
                continue
            owner = max(
                hits,
                key=lambda g: (
                    (Rect(t.bbox) & Rect(g["box"])).get_area()
                    / max((Rect(t.bbox) | Rect(g["box"])).get_area(), 1)
                ),
            )
            g = strict_grid(t, owner["ref"])
            if sum(bool(c["text"]) for c in g["cells"]) >= 2:
                strict.append(g)
    candidates = []
    for g in original:
        same = [
            s
            for s in strict
            if s["ref"] == g["ref"]
            and (Rect(s["box"]) & Rect(g["box"])).get_area()
            > 0.18 * Rect(g["box"]).get_area()
        ]
        coverage = sum(
            (Rect(s["box"]) & Rect(g["box"])).get_area() for s in same
        ) / max(1, Rect(g["box"]).get_area())
        # Do not replace a full grid by a decorative subset.
        if (
            same
            and coverage > 0.76
            and all(s["cols"] >= 2 for s in same)
            and (
                len(same) > 1
                or same[0]["rows"] != g["rows"]
                or same[0]["cols"] != g["cols"]
            )
        ):
            candidates.extend(same)
            continue
        candidates.append(g)
    result = []
    for g in sorted(candidates, key=lambda x: -Rect(x["box"]).get_area()):
        box = g["box"]
        txt = [c["text"] for c in g["cells"] if c["text"]]
        parent = next((p for p in result if contains(p["box"], box)), None)
        if parent:
            if g["rows"] > 1 and len(txt) >= 4:
                parent["children"].append(g)
            elif not txt or g["rows"] > 1:
                parent["embedded"].append({"box": box, "kind": "图形"})
            continue
        if not txt:
            continue
        if any(
            (Rect(p["box"]) & Rect(box)).get_area() > 0.65 * Rect(box).get_area()
            for p in result
        ):
            continue
        if (
            strict
            and g in original
            and g["rows"] <= 2
            and len(txt) <= 4
            and not any(g["ref"] == s["ref"] for s in same)
        ):
            if any((Rect(s["box"]) & Rect(box)).get_area() > 0 for s in strict):
                continue
            if re.match(r"^(?:备注|注[：:]|\d+[.、]\s*)", txt[0]) and any(
                len(v) > 20 for v in txt
            ):
                continue
        result.extend(split_grid(g))
    return sorted(result, key=lambda g: g["box"][1])


def figure_regions(page, lines, grids, images, drawings):
    # One caption may bind multiple image occurrences or many vector primitives.
    width = page.cropbox.width
    caps = [
        l
        for l in lines
        if FIGURE.match(l["text"])
        and len(l["text"]) < 125
        and abs((l["box"][0] + l["box"][2]) / 2 - width / 2) < width * 0.23
    ]
    result = []
    for cap in caps:
        y = cap["box"][1]
        if (
            result
            and y - result[-1]["box"][3] < 20
            and y >= result[-1]["box"][1]
            and re.match(r"Fig", cap["text"], re.IGNORECASE)
        ):
            result[-1]["box"][3] = cap["box"][3]
            result[-1]["caption"] += "\n" + cap["text"]
            continue
        upper = max(
            [0]
            + [
                l["box"][3]
                for l in lines
                if l["box"][3] < y - 2
                and (
                    (
                        len(l["text"]) > 32
                        and l["box"][2] - l["box"][0] > width * 0.65
                        and not MARKER.match(l["text"])
                    )
                    or NUMBER.match(l["text"])
                    or FIGURE.match(l["text"])
                    or TABLE.match(l["text"])
                )
                and not any(inside(g["box"], l["box"]) for g in grids)
            ]
        )
        # A preceding independent table must survive even with an illustration below it.
        upper = max(
            [upper]
            + [
                g["box"][3]
                for g in grids
                if g["box"][3] <= y
                and (
                    y - g["box"][3] > 100
                    and g["rows"] > 2
                    or any(
                        TABLE.match(l["text"]) and 0 <= g["box"][1] - l["box"][3] < 50
                        for l in lines
                    )
                )
            ]
        )
        if cap["ref"].startswith("ocr-"):
            # An OCR grid inside an engineering drawing may only be a set of dimension lines.
            upper = max(
                [0]
                + [
                    l["box"][3]
                    for l in lines
                    if l["box"][3] < y - 2
                    and (
                        FIGURE.match(l["text"])
                        or l["box"][3] < page.cropbox.height * 0.098
                        or len(l["text"]) > 25
                        or re.search("[。；]$", l["text"])
                    )
                    and not any(inside(g["box"], l["box"]) for g in grids)
                ]
            )
            upper = max(
                [upper]
                + [
                    g["box"][3]
                    for g in grids
                    if g["box"][3] < y
                    and any(
                        TABLE.match(l["text"]) and 0 <= g["box"][1] - l["box"][3] < 45
                        for l in lines
                    )
                ]
            )
        shapes = [b for b in images if upper - 2 <= b[1] and b[3] <= y + 5]
        marks = [
            list(p["rect"])
            for p in drawings
            if upper - 3 <= p["rect"].y0
            and p["rect"].y1 <= y + 6
            and p["rect"].width < width * 0.94
            and max(p["rect"].width, p["rect"].height) > 3
        ]
        spans = [
            g for g in grids if upper - 4 <= g["box"][1] and 0 <= y - g["box"][3] < 85
        ]
        protected = [
            g
            for g in spans
            if any(
                TABLE.match(l["text"]) and 0 <= g["box"][1] - l["box"][3] < 50
                for l in lines
            )
        ]
        if protected:
            continue
        if y - upper < 26:
            continue
        if not (shapes or marks or spans):
            if not re.match(r"图", cap["text"]) or y - upper < 55:
                continue
            marks = [[0, upper + 1, width, y]]
        top = min(b[1] for b in shapes + marks + [g["box"] for g in spans])
        if y - top < 15:
            continue
        box = [
            max(0, width * 0.035),
            max(upper, top - 13),
            width * 0.965,
            cap["box"][3],
        ]
        if cap["ref"].startswith("ocr-"):
            box[1] = upper
        if any(inside(g["box"], cap["box"]) for g in grids):
            continue
        result.append(
            {"box": box, "caption": cap["text"], "parts": shapes, "ref": cap["ref"]}
        )
        grids[:] = [g for g in grids if not contains(box, g["box"])]
    return result


def bind_media(grids, images, drawings):
    for g in grids:
        for b in images:
            if contains(g["box"], b) and Rect(b).get_area() > 350:
                g["embedded"].append({"box": b, "kind": "图片"})
        for child in g["children"] + g["embedded"]:
            owners = [
                c for c in g["cells"] if c["box"] and inside(c["box"], child["box"])
            ]
            if child.get("kind") == "图片":
                touched = [
                    a
                    for a in g["cells"]
                    if a["box"]
                    and (Rect(a["box"]) & Rect(child["box"])).get_area()
                    > 0.15 * Rect(child["box"]).get_area()
                ]
                if len(touched) > 1 and len({a["col"] for a in touched}) == 1:
                    child["owner"] = [
                        min(a["row"] for a in touched),
                        touched[0]["col"],
                        len(touched),
                        touched[0]["cs"],
                    ]
                    continue
            if owners:
                c = min(owners, key=lambda c: Rect(c["box"]).get_area())
                child["owner"] = [c["row"], c["col"], c["rs"], c["cs"]]
        for c in g["cells"]:
            b = c["box"]
            if not b or b[3] - b[1] < 60 or b[2] - b[0] < 80:
                continue
            marks = [
                d["rect"]
                for d in drawings
                if contains(b, d["rect"])
                and d["rect"].get_area() > 2
                and d["rect"].get_area() < Rect(b).get_area() * 0.8
            ]
            if len(marks) >= 5 and not any(
                a.get("owner", [])[:2] == [c["row"], c["col"]] for a in g["embedded"]
            ):
                g["embedded"].append(
                    {
                        "box": union(marks),
                        "kind": "图形",
                        "owner": [c["row"], c["col"], c["rs"], c["cs"]],
                    }
                )


def table_units(g):
    """Split numbered data by primary key. Keep shared headers, BOM and multi-line test steps intact."""
    rows = [[] for _ in range(g["rows"])]
    for c in sorted(g["cells"], key=lambda c: (c["row"], c["col"])):
        rows[c["row"]].append(c)
    strings = [
        " | ".join(c["text"].replace("\n", " ") for c in row if c["text"])
        for row in rows
    ]
    head = next(
        (
            i
            for i, row in enumerate(rows[:6])
            if any(UNIT.fullmatch(re.sub(r"\s+", "", c["text"])) for c in row[:2])
        ),
        None,
    )
    keys = []
    if head is not None and not re.search(
        "零部件号|零件号|件号|物料清单|BOM|Part Number",
        " ".join(strings[: head + 1]),
        re.IGNORECASE,
    ):
        for i, row in enumerate(rows[head + 1 :], head + 1):
            if (
                row
                and row[0]["col"] == 0
                and re.fullmatch(
                    r"[A-Za-z]?\d+(?:[.\\-]\d+)*[.、]?", row[0]["text"].strip()
                )
            ):
                keys.append(i)
    if len(keys) < 2:
        keys = [0]
    for start, end in zip(keys, keys[1:] + [len(rows)]):
        body = "\n".join(x for x in strings[start:end] if x)
        if not body:
            continue
        yield (
            start,
            end,
            body,
            "\n".join(strings[: keys[0]]),
            union(c["box"] for row in rows[start:end] for c in row if c["box"])
            or g["box"],
        )
