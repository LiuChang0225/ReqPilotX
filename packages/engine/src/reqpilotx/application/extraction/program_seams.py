"""Conservative resolution of cross-page row fragments after all source IDs exist."""

import re
from collections import defaultdict


def record_open_edges(grid, drawings):
    """A short rule across detail columns alone can prove a still-open subject."""
    if (
        not drawings
        or grid["cols"] < 4
        or grid.get("schema", {}).get("mode") != "index"
    ):
        return
    left, _, right, _ = grid["box"]
    lines = []
    for d in drawings:
        r = d["rect"]
        color = d.get("color") or d.get("fill")
        if (
            color
            and max(color) < 0.85
            and r.height < 1.6
            and r.width > 3
            and d.get("type") in ("s", "f", "fs")
        ):
            lines.append(((r.y0 + r.y1) * 0.5, r.x0, r.x1))

    def reaches(y, x, open_side):
        candidates = [(a, b) for mid, a, b in lines if abs(y - mid) < 1.25]
        if open_side and any(a < x - 1.5 and b > left + 1.5 for a, b in candidates):
            return False
        return any(abs(x - a) < 1.5 and abs(right - b) < 1.5 for a, b in candidates)

    for top in (True, False):
        edge = [
            c
            for c in grid["cells"]
            if c["col"] in (0, 1)
            and (c["row"] == 0 if top else c["row"] + c["rs"] == grid["rows"])
        ]
        edge.sort(key=lambda c: c["col"])
        if (
            len(edge) != 2
            or [c["col"] for c in edge] != [0, 1]
            or any(not c.get("box") or c["cs"] != 1 for c in edge)
            or edge[0]["rs"] != edge[1]["rs"]
        ):
            continue
        a, b = edge
        if abs(a["box"][2] - b["box"][0]) > 1.25:
            continue
        y0, y1 = a["box"][1::2]
        if top:
            y0, y1 = y1, y0
        if (
            abs(grid["box"][1 if top else 3] - y1) > 1.25
            or not reaches(y1, b["box"][2], True)
            or not reaches(y0, left, False)
        ):
            continue
        values = [bool(c["text"].strip()) for c in edge]
        if values[0] != values[1]:
            continue
        grid.setdefault("open_edges", {})["top" if top else "bottom"] = {
            "blank": not values[0],
            "rows": [a["row"] + 1, a["row"] + a["rs"]],
            "edges": [left, a["box"][2], b["box"][2], right],
        }


def _matching_edges(first, last, old, new):
    bottom = old.get("open_edges", {}).get("bottom")
    top = new.get("open_edges", {}).get("top")
    if not (
        bottom
        and top
        and bottom["blank"] != top["blank"]
        and bottom["rows"] == first["rows"]
        and top["rows"] == last["rows"]
        and all(abs(a - b) < 1.5 for a, b in zip(bottom["edges"], top["edges"]))
    ):
        return False
    piece, main = (first, last) if bottom["blank"] else (last, first)
    return (
        piece.get("pending_binding")
        and not main.get("pending_binding")
        and main.get("row_key", "").strip().isdecimal()
        and not piece.get("row_key")
        and not piece.get("continuation_of")
        and not main.get("continuation_of")
        and bool(piece["text"].strip())
        and piece.get("header_from") == main.get("header_from")
    )


def _divided_word(first, last, old, new):
    """The trailing noun in the parameter and note must independently agree."""
    if (
        old.get("schema", {}).get("mode") != "parameter"
        or not last.get("pending_binding")
        or first.get("pending_binding")
        or not first.get("row_key")
        or last["rows"] != [1, 1]
        or first["rows"][1] != old["rows"]
        or first.get("header_from") != last.get("header_from")
        or old["cols"] < 4
        or new["cols"] != old["cols"]
    ):
        return False
    fields = {
        c["col"]: c["text"].strip() for c in new["cells"] if not c["row"] and c["text"]
    }
    if set(fields) != {0, new["cols"] - 1}:
        return False
    noun = fields[new["cols"] - 1].rstrip("。.")
    previous = next(
        (
            c["text"]
            for c in old["cells"]
            if c["row"] == old["rows"] - 1 and c["col"] == old["cols"] - 1
        ),
        "",
    )
    return bool(
        previous
        and not re.search(r"[。.、:：；;]$", previous)
        and re.fullmatch(r"[\u4e00-\u9fff]{2,6}", noun)
        and len(fields[0]) == len(noun) + 1
        and fields[0][1:] == noun
        and re.search(r"[\u4e00-\u9fff]$", first["row_key"])
    )


def bind_fragments(items, grids, warnings):
    """Keep both anchors and physical order, regardless of which page has the key."""
    members = defaultdict(list)
    for idx, r in enumerate(items):
        if r.get("table") in grids:
            members[r["table"]].append((idx, r))
    resolved = set()
    for key, g in grids.items():
        prev = g.get("previous_table")
        if not prev or not members[prev] or not members[key]:
            continue
        old = grids[prev]
        i, a = members[prev][-1]
        j, b = members[key][0]
        if (
            j != i + 1
            or old["page"] + 1 != g["page"]
            or old["ref"] != g.get("continues")
            or old.get("logical_table") != g.get("logical_table")
            or a.get("method") != "PDF"
            or b.get("method") != "PDF"
        ):
            continue
        if _matching_edges(a, b, old, g):
            basis = "open_subject_columns"
        elif _divided_word(a, b, old, g):
            basis = "split_label_and_note"
        else:
            continue
        piece, main = (a, b) if a.get("pending_binding") else (b, a)
        side = "before" if piece is a else "after"
        code = piece.pop("binding_issue", "")
        if code:
            resolved.add((piece["page"], piece["table"], code))
            piece["context"] = piece.get("context", "").removesuffix(code).rstrip()
        piece.pop("pending_binding", None)
        piece.update(
            continuation_of=main["id"], continuation_side=side, binding_basis=basis
        )
        piece["refs"] = list(
            dict.fromkeys([*piece["refs"], grids[main["table"]]["ref"]])
        )
    for p, key, reason in resolved:
        if not any(r.get("binding_issue") == reason for _, r in members[key]):
            warnings[:] = [w for w in warnings if w != [p, f"{key} · {reason}"]]


def propagate_cell_reviews(items, grids, warnings):
    """Block decisions on every item sharing an uncertain cell or inherited header."""
    problems = {}
    for key, grid in grids.items():
        for idx, child in enumerate(grid.get("children", []), 1):
            owner = child.get("owner")
            if not owner:
                lo, hi = 1, grid["rows"]
            else:
                lo, hi = owner[0] + 1, owner[0] + owner[2]
            merged = [
                f"第{c['row'] + 1}至{c['row'] + c['rs']}行第{c['col'] + 1}列共用"
                for c in child["cells"]
                if c["text"] and c["rs"] > 1
            ]
            reason = f"{key} 子表 {idx} · 请对照子表核实适用范围"
            if merged:
                reason += "（" + "，".join(merged[:4]) + "）"
            problems.setdefault(key, []).append((lo, hi, reason))
            warnings.append([grid["page"], reason])
        for c in grid["cells"]:
            if not c.get("review_reason"):
                continue
            a = c["row"] + 1
            reason = f"{key} 第{a}行第{c['col'] + 1}列 · {c['review_reason']}"
            problems.setdefault(key, []).append((a, a + c["rs"] - 1, reason))
            warnings.append([grid["page"], reason])
    if not problems:
        return
    for r in items:
        key = r.get("table")
        if key not in grids:
            continue
        refs = [(key, r.get("rows"))]
        if origin := r.get("header_from"):
            refs.append(
                (
                    origin,
                    r.get("header_rows") or grids.get(origin, {}).get("header_rows"),
                )
            )
        refs.extend((n["table"], n["rows"]) for n in r.get("shared_notes", []))
        reasons = [r.get("review_reason", "")]
        for k, region in refs:
            if region:
                reasons.extend(
                    msg
                    for a, b, msg in problems.get(k, ())
                    if region[0] <= b and region[1] >= a
                )
        if len(reasons) > 1:
            r["review_reason"] = "\n".join(dict.fromkeys(filter(None, reasons)))
