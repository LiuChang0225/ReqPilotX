"""Recover rows lost to page-wide grid snapping from local printed rules."""

import pymupdf

from .program_layout import strict_grid


def _crosses_cell(rule, cell, y, *, local=False):
    left, _, right, _ = cell["box"]
    r = rule["rect"]
    if r.height > 2.0 or abs((r.y0 + r.y1) / 2 - y) > 0.9:
        return False
    ink = rule.get("fill") if rule.get("type") == "f" else rule.get("color")
    if not ink or min(ink) > 0.8:
        return False
    # The initial border may have snapped to another table. On the local
    # read, allow only the stroke joints at each end of the separator.
    margin = min(1.5 if local else 4, (right - left) * 0.2)
    return r.x0 <= left + margin and r.x1 >= right - margin


def _key(cell):
    return cell["row"], cell["col"]


def _same_text(a, b):
    return "".join(a.split()) == "".join(b.split())


def restore_ruled_cells(page, grid, drawings):
    """Require both visible separators and agreement of every cell in a local read."""
    candidates = [
        c
        for c in grid["cells"]
        if c.get("box")
        and c.get("rs", 1) > 1
        and c["cs"] == 1
        and len(c["text"].splitlines()) >= c["rs"]
    ]
    if not candidates or grid.get("children"):
        return
    if drawings is None:
        drawings = page.get_drawings()
    # Use independent row starts from neighbouring columns. A short underline
    # or a decorated multi-line heading cannot establish a row break.
    starts = {c["row"]: c["box"][1] for c in grid["cells"] if c.get("box")}
    split = {
        _key(c)
        for c in candidates
        if all(
            i in starts and any(_crosses_cell(d, c, starts[i]) for d in drawings)
            for i in range(c["row"] + 1, c["row"] + c["rs"])
        )
    }
    if not split:
        return
    clip = (pymupdf.Rect(grid["box"]) + (-4, -4, 4, 4)) & page.rect
    local = page.find_tables(strategy="lines_strict", clip=clip, paths=drawings)
    matches = [
        t
        for t in local.tables
        if t.row_count == grid["rows"]
        and t.col_count == grid["cols"]
        and all(abs(a - b) <= 4 for a, b in zip(t.bbox, grid["box"]))
    ]
    if len(matches) == 1 and not grid.get("embedded"):
        revised = strict_grid(matches[0], grid["ref"])
        if _reconcile_cells(grid, revised, split, drawings):
            return
    elif len(local.tables) == 1 and _inner_frame(page, grid, local.tables[0], drawings):
        return
    for c in candidates:
        if _key(c) in split:
            c.setdefault(
                "review_reason", "原格跨行范围与印刷分隔线不一致，请按原页核对各行。"
            )


def _inner_frame(page, grid, table, drawings):
    """A page rule may make empty margins look like full-height side columns."""
    if (
        table.row_count != grid["rows"]
        or table.col_count != grid["cols"] - 2
        or table.col_count < 2
        or len(table.cells) != table.row_count * table.col_count
        or any(
            c["cs"] != 1 or not c["box"] or c.get("review_reason")
            for c in grid["cells"]
        )
    ):
        return
    margins = sorted(
        [c for c in grid["cells"] if c["col"] in (0, grid["cols"] - 1)], key=_key
    )
    if len(margins) != 2 or any(c["text"] or c["rs"] != grid["rows"] for c in margins):
        return
    # A real side border or ink in either margin makes the trim unsafe.
    for margin in margins:
        box = pymupdf.Rect(margin["box"]) + (-1, 2, 1, -2)
        edge = box.x0 + 1 if margin["col"] == 0 else box.x1 - 1
        if any(
            abs(r.x0 - edge) <= 1.5
            and r.y1 > box.y0
            and r.y0 < box.y1
            and r.height > 2
            or (r & (box + (2, 0, -2, 0))).get_area() > 0
            for r in (d["rect"] for d in drawings)
        ):
            return
    revised = strict_grid(table, grid["ref"])
    remaining = {_key(c): c for c in revised["cells"]}
    for old in grid["cells"]:
        if old in margins:
            continue
        r, j = _key(old)
        parts = [remaining.pop((i, j - 1), None) for i in range(r, r + old["rs"])]
        if not all(parts) or not _same_text(
            old["text"], "".join(c["text"] for c in parts)
        ):
            return
        bounds = parts[0]["box"][:2] + parts[-1]["box"][2:]
        if any(abs(u - v) > 4 for u, v in zip(bounds, old["box"])):
            return
        for c in parts:
            if c["row"] and not any(
                _crosses_cell(d, c, c["box"][1], local=True) for d in drawings
            ):
                return
            c.update(split_from=[r, j], box_basis="local_printed_rules")
    if remaining or not _rebind_symbols(page, grid, revised, drawings):
        return
    source = {name: grid[name] for name in ("box", "rows", "cols", "cells", "embedded")}
    grid.update(
        **{k: revised[k] for k in source},
        source_grid=source,
        box_basis="local_printed_rules",
    )
    return True


def _rebind_symbols(page, grid, revised, drawings):
    """Keep image boxes intact. Rebuild vector groups from marks inside one cell."""
    embedded = revised["embedded"]
    for obj in grid["embedded"]:
        if obj["kind"] == "图形" and obj.get("owner") and obj["owner"][2] > 1:
            # bind_media inferred this group from the original merged rectangle.
            continue
        owners = [
            c for c in revised["cells"] if pymupdf.Rect(c["box"]).contains(obj["box"])
        ]
        if len(owners) != 1:
            return
        embedded.append(dict(obj, owner=[*_key(owners[0]), 1, 1]))
    for cell in revised["cells"]:
        owner = [*_key(cell), 1, 1]
        if any(obj["owner"] == owner for obj in embedded):
            continue
        interior = pymupdf.Rect(cell["box"]) + (1, 1, -1, -1)
        marks = pymupdf.Rect()
        for d in drawings:
            r = d["rect"]
            if max(r.width, r.height) > 2 and interior.contains(r):
                # A horizontal or vertical stroke can have a zero-area box.
                marks |= r + (-0.5, -0.5, 0.5, 0.5)
        if not marks.is_empty:
            if not cell["text"]:
                pix = page.get_pixmap(
                    clip=marks, colorspace=pymupdf.csGRAY, alpha=False
                )
                if not any(v < 200 for v in pix.samples):
                    return
            embedded.append(dict(kind="图形", owner=owner, box=list(marks)))
        elif not cell["text"]:
            return
    return True


def _reconcile_cells(grid, revised, split, drawings):
    by_pos = {_key(c): c for c in revised["cells"]}
    originals = []
    cells = []
    for old in grid["cells"]:
        r, j = _key(old)
        if (r, j) in split:
            parts = [by_pos.pop((i, j), None) for i in range(r, r + old["rs"])]
            if not all(c and c["rs"] == c["cs"] == 1 and c["text"] for c in parts):
                return
            if not all(
                any(_crosses_cell(d, c, c["box"][1], local=True) for d in drawings)
                for c in parts[1:]
            ):
                return
            if not _same_text(old["text"], "".join(c["text"] for c in parts)):
                return
            originals.append(old)
            cells.extend(
                dict(c, split_from=[r, j], box_basis="local_printed_rules")
                for c in parts
            )
        else:
            same = by_pos.pop((r, j), None)
            if not same or (same["rs"], same["cs"]) != (old["rs"], old["cs"]):
                return
            if not _same_text(same["text"], old.get("source_text", old["text"])):
                return
            cell = dict(old)
            if old.get("box") != same["box"]:
                cell.setdefault("source_box", old.get("box"))
                cell.update(box=same["box"], box_basis="local_printed_rules")
            cells.append(cell)
    if by_pos:
        return
    # Mutate only after the complete local grid passes the comparison.
    grid.setdefault("source_box", grid["box"])
    grid.update(
        box=revised["box"],
        box_basis="local_printed_rules",
        source_merged_cells=originals,
        cells=sorted(cells, key=_key),
    )
    return True
