"""Deterministic layout reconciliation. All coordinates in unrotated PDF points."""

import re
from collections import Counter
from statistics import median

from pymupdf import Rect

# Sentence subjects such as "Figure 2 shows ..." are references, not captions.
MEDIA_NUMBER = r"(?:[A-Z][.．-]?)?\d+(?:[.．-]\d+)*(?![\dA-Za-z]|[.．-]\d)"
PROSE = (
    r"(?!\s*(?:[中内](?:的|所|有|列)|所(?:示|列|要求|规定)|是|给出|"
    r"(?:规定|定义|描述|说明|包含)了|适用于|显示|列出|"
    r"应(?!用|力|变|急|答)|必须|不得|"
    r"(?:shows|illustrates|specifies|gives|defines|lists|shall|must|is|are)\b))"
)
FIGURE = re.compile(r"^(?:图|Fig(?:ure)?\.?)\s*(" + MEDIA_NUMBER + ")" + PROSE, re.I)
TABLE = re.compile(r"^(?:表|Table)\s*(" + MEDIA_NUMBER + ")" + PROSE, re.I)
MEDIA_REF = re.compile(
    r"(图|表|(?<![A-Za-z])(?:Fig(?:ure)?\.?|Table))\s*(" + MEDIA_NUMBER + ")", re.I
)
NUMBER = re.compile(r"^(\d{1,3}(?:[.．]\d{1,3})*)[.．]?\s+([^\d\s].*)")
MARKER = re.compile(r"^(?:[（(]?[a-zA-Z0-9]{1,3}[)）、]|[•●○◆▪■▶]|——)")
NOTE = re.compile(r"^(?:注|图注|图例|说明|Notes?|Key|Legend)\s*[:：]?$", re.I)
LOCAL_NUMBER = re.compile(r"^(\d{1,3})\s*[、.．)）]\s*([^\d\s].*)")
SYMBOL = re.compile(r"(?<!\w)([a-zA-Z]|\d{1,3})\s*[:：]")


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


def _has_table_caption(box, lines):
    return any(
        TABLE.match(line["text"]) and 0 <= box.y0 - line["box"][3] < 40
        for line in lines
    )


def _is_prose_callout(g, lines, drawings):
    """A painted background with a narrow accent stripe can look like two cells."""
    if g["rows"] != 1 or g["cols"] != 2 or len(g["cells"]) != 2:
        return False
    stripe, content = sorted(g["cells"], key=lambda c: bool(c["text"]))
    box = Rect(g["box"])
    if (
        stripe["text"]
        or not content["text"]
        or not stripe["box"]
        or Rect(stripe["box"]).width > box.width * 0.06
        or _has_table_caption(box, lines)
    ):
        return False
    # Require both independent fill shapes. A stroked grid, a wide empty
    # column or a blank cell by itself is insufficient evidence of decoration.
    fills = [d["rect"] for d in drawings if d["type"] == "f" and d.get("fill")]
    for region in (box, Rect(stripe["box"])):
        if not any(max(abs(a - b) for a, b in zip(r, region)) < 1 for r in fills):
            return False
    physical = [line for line in lines if inside(box, line["box"])]
    native = "".join("".join(line["text"].split()) for line in physical)
    if not native or native != "".join(content["text"].split()):
        return False
    for line in physical:
        line.setdefault("overlay_refs", []).append(g["ref"])
    return True


def _is_prose_background(g, lines, drawings):
    """White word highlights may resemble cells. Demand independent native prose."""
    if g["cols"] < 5:
        return False
    box = Rect(g["box"])
    paint = 0
    for d in drawings:
        r = d["rect"]
        fill = d.get("fill")
        if d.get("type") == "f" and fill and min(fill) > 0.98:
            paint += inside(box, r)
        elif (
            box.x0 + 3 < r.x0 < box.x1 - 3
            and r.width < 3
            and min(r.y1, box.y1) - max(r.y0, box.y0) > 5
        ):
            return False
    if paint < 5 or _has_table_caption(box, lines):
        return False
    physical = []
    crossing = 0
    for line in lines:
        a, t = line["box"], line["text"]
        y = (a[1] + a[3]) / 2
        if not box.y0 <= y <= box.y1 or min(a[2], box.x1) - max(a[0], box.x0) < 2:
            continue
        physical.append(line)
        if len(t) < 16 or re.search(r"\s{3,}", t):
            continue
        # A real borderless table can have no rules, but its text clusters
        # still respect column boundaries. Empty cells are not prose evidence.
        cuts = {
            round(c["box"][0])
            for c in g["cells"]
            if c.get("box")
            and box.x0 + 2 < c["box"][0]
            and a[0] + 2 < c["box"][0] < a[2] - 2
            and c["box"][1] <= y <= c["box"][3]
        }
        if len(cuts) >= 3 and (
            re.search(r"[，。；,;]", t) or a[0] < box.x0 - 8 or a[2] > box.x1 + 8
        ):
            crossing += 1
    if not crossing or g["rows"] > 2 and crossing < g["rows"] * 0.35:
        return False
    text = Counter("".join("".join(r["text"].split()) for r in physical))
    cells = Counter("".join("".join(c["text"].split()) for c in g["cells"]))
    if not cells or cells - text:
        return False
    for line in physical:
        line.setdefault("overlay_refs", []).append(g["ref"])
    return True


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
    ruled = set()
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
            # Even a sparsely populated ruled table is a real grid. It can
            # veto a decorative fallback without replacing the native grid.
            ruled.add(owner["ref"])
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
        if (
            g["ref"] not in ruled
            and not page.rotation
            and drawings
            and (
                _is_prose_callout(g, lines, drawings)
                or _is_prose_background(g, lines, drawings)
            )
        ):
            continue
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
            and g["ref"] not in ruled
            and not _has_table_caption(Rect(box), lines)
        ):
            if any((Rect(s["box"]) & Rect(box)).get_area() > 0 for s in strict):
                continue
            if re.match(r"^(?:备注|注[：:]|\d+[.、]\s*)", txt[0]) and any(
                len(v) > 20 for v in txt
            ):
                continue
        result.extend(split_grid(g))
    return sorted(result, key=lambda g: g["box"][1])


def _parallel_keys(rows):
    """Dense keys can put an entire series of symbol definitions on one line."""
    if (
        len(rows) < 2
        or len(rows) % 2
        or not re.match(r"^(注|图例)\s*[:：]", rows[0]["text"])
    ):
        return False
    mid = len(rows) // 2
    if not re.match(r"^(?:Notes?|Key|Legend)\s*[:：]", rows[mid]["text"], re.I):
        return False
    for zh, en in zip(rows[:mid], rows[mid:]):
        keys = SYMBOL.findall(zh["text"])
        if (
            len(keys) < 2
            or keys != SYMBOL.findall(en["text"])
            or abs(zh["box"][0] - en["box"][0]) > 12
            or re.search(
                r"[。！？]|必须|不得|\b(?:must|shall)\b", zh["text"] + en["text"], re.I
            )
        ):
            return False
    return True


def _image_legend(y, width, lines, grids, images):
    """Accept a numbered bilingual key only when every intervening line is accounted for."""
    image = max(
        (
            b
            for b in images
            if b[3] < y and b[2] - b[0] >= width * 0.18 and b[3] - b[1] > 40
        ),
        key=lambda b: b[3],
        default=None,
    )
    if not image or any(g["box"][1] < y and g["box"][3] > image[1] for g in grids):
        return None
    rows = [a for a in lines if image[3] - 1 <= a["box"][1] and a["box"][3] < y]
    if not rows or rows[0]["box"][1] - image[3] > 25 or y - rows[-1]["box"][3] > 35:
        return None
    if _parallel_keys(rows):
        return image[1], {}
    if not NOTE.fullmatch(rows[0]["text"]):
        return None
    pairs = {}
    for line in rows:
        t, box = line["text"], line["box"]
        if not pairs and NOTE.fullmatch(t):
            continue
        if len(t) > 80 or re.search(
            r"[。！？;；]|应当|必须|不得|\b(?:must|shall)\b", t, re.I
        ):
            return None
        if m := LOCAL_NUMBER.match(t):
            pairs.setdefault(m[1], []).append(line)
        elif not any(
            0 < b[2] - b[0] < 40
            and 0 < b[3] - b[1] < 40
            and -3 <= box[0] - b[2] < 12
            and box[1] < b[3]
            and box[3] > b[1]
            for b in images
        ):
            return None
    if len(pairs) < 2:
        return None
    for rows in pairs.values():
        if len(rows) != 2:
            return None
        a, b = rows
        if not (
            abs(a["box"][0] - b["box"][0]) < 12
            and -2 <= b["box"][1] - a["box"][3] < 14
            and re.search(r"[\u3400-\u9fff]", a["text"])
            and re.match(r"[a-z]", LOCAL_NUMBER.match(b["text"])[2], re.I)
        ):
            return None
    return image[1], pairs


def figure_regions(page, lines, grids, images, drawings, *, frame=None):
    # One caption may bind multiple image occurrences or many vector primitives.
    frame = frame or page.cropbox
    width = frame.width
    caps = [
        line
        for line in lines
        if FIGURE.match(line["text"])
        and len(line["text"]) < 125
        and abs((line["box"][0] + line["box"][2]) / 2 - width / 2) < width * 0.23
    ]
    result = []
    for cap in caps:
        y = cap["box"][1]
        if (
            result
            and y - result[-1]["box"][3] < 20
            and y >= result[-1]["box"][1]
            and re.match(r"Fig", cap["text"], re.IGNORECASE)
            and FIGURE.match(cap["text"])[1] == FIGURE.match(result[-1]["caption"])[1]
        ):
            result[-1]["box"][3] = cap["box"][3]
            result[-1]["caption"] += "\n" + cap["text"]
            continue
        upper = max(
            [0]
            + [
                line["box"][3]
                for line in lines
                if line["box"][3] < y - 2
                and (
                    (
                        len(line["text"]) > 32
                        and line["box"][2] - line["box"][0] > width * 0.65
                        and not MARKER.match(line["text"])
                    )
                    or NUMBER.match(line["text"])
                    or FIGURE.match(line["text"])
                    or TABLE.match(line["text"])
                )
                and not any(inside(g["box"], line["box"]) for g in grids)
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
                        TABLE.match(line["text"])
                        and 0 <= g["box"][1] - line["box"][3] < 50
                        for line in lines
                    )
                )
            ]
        )
        if cap["ref"].startswith("ocr-"):
            # An OCR grid inside an engineering drawing may only be a set of dimension lines.
            upper = max(
                [0]
                + [
                    line["box"][3]
                    for line in lines
                    if line["box"][3] < y - 2
                    and (
                        FIGURE.match(line["text"])
                        or line["box"][3] < frame.height * 0.098
                        or len(line["text"]) > 25
                        or re.search("[。；]$", line["text"])
                    )
                    and not any(inside(g["box"], line["box"]) for g in grids)
                ]
            )
            upper = max(
                [upper]
                + [
                    g["box"][3]
                    for g in grids
                    if g["box"][3] < y
                    and any(
                        TABLE.match(line["text"])
                        and 0 <= g["box"][1] - line["box"][3] < 45
                        for line in lines
                    )
                ]
            )
        # A local legend number has no authority to start a new chapter.
        key = _image_legend(y, width, lines, grids, images)
        if key:
            upper, pairs = key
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
                TABLE.match(line["text"]) and 0 <= g["box"][1] - line["box"][3] < 50
                for line in lines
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
        if key:
            result[-1]["pairs"] = pairs
        grids[:] = [g for g in grids if not contains(box, g["box"])]
    return result


def figure_record(fig, lines, page_nodes):
    """Anchor the illustration and each legend entry, preserving both languages once."""
    rows = [line for line in lines if inside(fig["box"], line["box"])]
    refs = [fig["ref"], *(line["ref"] for line in rows)]
    refs.extend(
        n["source_node_id"]
        for n in page_nodes
        if n["kind"] in ("image", "figure")
        and n["native_locator"]["bbox"] in fig["parts"]
    )
    record = dict(
        kind="图",
        box=fig["box"],
        refs=list(dict.fromkeys(refs)),
        caption=fig["caption"],
        parts=fig["parts"],
    )
    if match := FIGURE.match(fig["caption"]):
        record["caption_number"] = match[1]
    combined, consumed = {}, set()
    for number, (a, b) in fig.get("pairs", {}).items():
        combined[id(a)] = a["text"] + "\n" + b["text"]
        consumed.add(id(b))
        record.setdefault("legend", []).append(
            dict(
                label=number,
                text=combined[id(a)],
                box=union([a["box"], b["box"]]),
                refs=list(dict.fromkeys([a["ref"], b["ref"]])),
            )
        )
    parts = fig["caption"].splitlines()
    titles = set(parts)
    if parts and FIGURE.fullmatch(parts[0]):
        # A separately painted name on the same baseline still belongs to the caption.
        for marker, title in zip(rows, rows[1:]):
            a, b = marker["box"], title["box"]
            if (
                marker["text"] == parts[0]
                and marker["ref"] == title["ref"]
                and abs(a[1] - b[1]) < 3
                and 0 <= b[0] - a[2] < 24
                and not MEDIA_REF.match(title["text"])
            ):
                parts[0] += " " + title["text"]
                record["caption"] = "\n".join(parts)
                titles.add(title["text"])
                break
    labels = [
        combined.get(id(line), line["text"])
        for line in rows
        if id(line) not in consumed and line["text"] not in titles
    ]
    record["text"] = "\n".join([record["caption"], *labels]).strip()
    return record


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
