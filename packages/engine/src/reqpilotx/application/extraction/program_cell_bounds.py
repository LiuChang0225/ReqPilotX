"""Repair incomplete native grids using the local printed rules and text only."""

import pymupdf


def _rules(drawings):
    horizontal, vertical = [], []
    for d in drawings:
        color = d.get("color") or d.get("fill")
        if not color or min(color) > 0.8 or len(d.get("items", ())) != 1:
            continue
        r = d["rect"]
        if d["items"][0][0] not in ("l", "re"):
            continue
        if r.height < 1.6 and r.width > 3:
            horizontal.append(((r.y0 + r.y1) / 2, r.x0, r.x1))
        if r.width < 1.6 and r.height > 3:
            vertical.append(((r.x0 + r.x1) / 2, r.y0, r.y1))
    return horizontal, vertical


def _flat(text):
    return "".join(text.split())


def _physical_lines(page, box):
    data = page.get_text("dict", clip=box, flags=pymupdf.TEXTFLAGS_TEXT)
    rows = []
    for block in data["blocks"]:
        for line in block.get("lines", []):
            if not line["spans"]:
                continue
            if line["dir"][0] < 0.999:
                return None
            text = "".join(s["text"] for s in line["spans"]).strip()
            if not text:
                continue
            y = line["spans"][0]["origin"][1]
            rect = pymupdf.Rect(line["bbox"])
            if rows and abs(y - rows[-1][0]) < 0.35:
                _, prev, label = rows.pop()
                if rect.x0 < prev.x1 - 0.5:
                    return None
                text = label + " " + text
                rect |= prev
            if rows and rows[-1][0] >= y:
                return None
            rows.append((y, rect, text))
    return rows


def _ink(page, rect):
    # Stay within the line, excluding the cell's border and adjacent baselines.
    band = pymupdf.Rect(rect)
    margin = 0.17 * band.height
    band.y0 += margin
    band.y1 -= margin
    if band.is_empty or band.get_area() > 12000:
        return None
    pix = page.get_pixmap(
        clip=band, matrix=pymupdf.Matrix(3, 3), colorspace=pymupdf.csGRAY, annots=False
    )
    return min(pix.samples, default=255) < 255


def _blank_fragment(page, cell):
    # A clipped previous row can leak a sequence of disconnected fragments.
    first, _, rest = cell["text"].partition("\n")
    if (
        not rest
        or first.count(" ") < 3
        or len(first) > 64
        or not cell.get("box")
        or cell.get("review_reason")
        or sum(len(t) <= 2 for t in first.split()) < 2
    ):
        return
    lines = _physical_lines(page, cell["box"])
    if (
        lines
        and len(lines) >= 2
        and _flat(first) == _flat(lines[0][2])
        and _flat(rest) == _flat("".join(r[2] for r in lines[1:]))
        and _ink(page, lines[0][1]) is False
        and _ink(page, lines[1][1])
    ):
        cell.setdefault("source_text", cell["text"])
        cell.update(
            text=rest,
            order_basis="native_clipped_fragment",
            review_box=list(lines[0][1]),
            review_reason="格首有文字层残片，原页对应位置空白。已隔离残片，请核对相邻两行。",
        )


def _edge_holes(page, grid, horizontal, vertical):
    """Only fill an unowned position across a ruled seam from an intact peer."""
    count = grid["rows"]
    cells = grid["cells"]
    added = []
    for row, adjacent in ((0, 1), (count - 1, count - 2)):
        edge = [c for c in cells if c["row"] <= row < c["row"] + c["rs"]]
        owned = {i for c in edge for i in range(c["col"], c["col"] + c["cs"])}
        if len(owned) == grid["cols"] or not edge:
            continue
        anchors = [c for c in edge if c["rs"] == 1 and c.get("box")]
        if not anchors:
            continue
        top, bottom = anchors[0]["box"][1::2]
        if any(
            abs(c["box"][1] - top) > 0.6 or abs(c["box"][3] - bottom) > 0.6
            for c in anchors
        ):
            continue
        seam = top if row else bottom
        for peer in cells:
            col = peer["col"]
            if (
                col in owned
                or peer["row"] != adjacent
                or peer["rs"] != 1
                or peer["cs"] != 1
                or not peer.get("box")
            ):
                continue
            left, right = peer["box"][::2]
            box = [left, top, right, bottom]
            rails = all(
                any(
                    abs(x - side) < 0.75 and a <= top + 1 and b >= bottom - 1
                    for x, a, b in vertical
                )
                for side in (left, right)
            )
            separator = any(
                abs(y - seam) < 0.75 and a <= left + 1 and b >= right - 1
                for y, a, b in horizontal
            )
            lines = _physical_lines(page, box)
            overlap = any(
                c.get("box")
                and c["box"][0] < right - 0.75
                and c["box"][2] > left + 0.75
                for c in edge
            )
            if not (rails and separator) or overlap:
                if lines != []:
                    anchor = min(anchors, key=lambda c: abs(c["col"] - col))
                    anchor.setdefault("review_box", box)
                    anchor.setdefault(
                        "review_reason",
                        f"相邻第{col + 1}列有文字，表格边界未确认，请核对原页。",
                    )
                continue
            text = "\n".join(r[2] for r in lines or ())
            new = dict(
                row=row,
                col=col,
                rs=1,
                cs=1,
                box=box,
                text=text,
                source_text="",
                box_basis="native_edge_rules",
                peer=[adjacent, col],
            )
            if lines is None or any(not _ink(page, r[1]) for r in lines):
                new.update(
                    text="",
                    review_box=box,
                    review_reason="边缘单元格行序或文字可见性未确认，请核对原格。",
                )
            added.append(new)
            owned.add(col)
    if added:
        cells.extend(added)
        cells.sort(key=lambda c: (c["row"], c["col"]))


def _extend_bottom(page, grid, horizontal, vertical):
    """The final row can end early in the capture, bisecting its last line."""
    left, _, right, stop = grid["box"]
    if any(
        abs(y - stop) < 1 and a < right - 1 and b > left + 1 for y, a, b in horizontal
    ):
        return
    below = {
        round(y, 1)
        for y, a, b in horizontal
        if 1 < y - stop <= 16 and a < right - 1 and b > left + 1
    }
    if not below:
        return
    end = min(below)
    last = [c for c in grid["cells"] if c.get("box") and abs(c["box"][3] - stop) < 0.75]
    if len(last) < 2:
        return
    sides = {x for c in last for x in c["box"][::2]}
    if not all(
        any(
            abs(x - side) < 0.8 and a < stop - 1 and abs(b - end) < 1.1
            for x, a, b in vertical
        )
        for side in sides
    ):
        return
    # Each cell needs its own bottom rule, or one continuous full-width rule.
    if not all(
        any(
            abs(y - end) < 0.75 and a <= c["box"][0] + 1.5 and b >= c["box"][2] - 1.5
            for y, a, b in horizontal
        )
        for c in last
    ):
        return
    for c in last:
        old = c["text"]
        new_box = [*c["box"][:3], end]
        lines = _physical_lines(page, new_box)
        if lines is None:
            c.setdefault(
                "review_reason", "表尾实体边框内的文字行序未确认，请核对原格。"
            )
            c.setdefault("review_box", new_box)
        extra = [r for r in lines or () if r[0] > stop]
        if extra and _flat(old) != _flat("".join(r[2] for r in lines)):
            prefix = "".join(r[2] for r in lines if r[0] <= stop)
            if _flat(prefix) == _flat(old) and all(_ink(page, r[1]) for r in extra):
                c.setdefault("source_text", old)
                c.update(
                    text="\n".join(filter(None, [old, *(r[2] for r in extra)])),
                    order_basis="native_bottom_rule",
                )
            else:
                c.setdefault(
                    "review_reason", "表尾实体边框内还有文字，原格行序待核对。"
                )
                c.setdefault("review_box", new_box)
        c.setdefault("source_box", list(c["box"]))
        c.update(box=new_box, box_basis="native_bottom_rule")
    grid.setdefault("source_box", list(grid["box"]))
    grid.update(box=[*grid["box"][:3], end], box_basis="native_bottom_rule")


def restore_clipped_cells(page, grid, drawings=None):
    """Use before native cell order and script repair, never on OCR tables."""
    if page.rotation or grid["rows"] < 2 or grid["cols"] < 2:
        return
    horizontal, vertical = _rules(page.get_drawings() if drawings is None else drawings)
    for cell in grid["cells"]:
        _blank_fragment(page, cell)
    if horizontal and vertical:
        _edge_holes(page, grid, horizontal, vertical)
        _extend_bottom(page, grid, horizontal, vertical)
