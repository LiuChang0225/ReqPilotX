"""Bridge SourceIR display rectangles to the workbench's unrotated PDF anchors."""

from copy import deepcopy

import pymupdf


def text_line_boxes(item):
    """Only grouped text uses parts for separate line anchors (figures use shapes)."""
    return (item.get("parts") or ()) if item["kind"] in ("正文", "对照原文") else ()


def display_area(page, box):
    """Return x/y/width/height percentages on the rotated, cropped page image."""
    bounds = page.rect
    rect = (pymupdf.Rect(box) * page.rotation_matrix) & bounds
    if rect.is_empty:
        return None
    return [
        round(100 * value / span, 6)
        for value, span in zip(
            (rect.x0 - bounds.x0, rect.y0 - bounds.y0, rect.width, rect.height),
            (bounds.width, bounds.height) * 2,
        )
    ]


def display_regions(pdf, items):
    """Keep hit areas out of immutable records and reuse them between selections."""
    regions = {}
    page = None
    for item in items:
        if page is None or page.number + 1 != item["page"]:
            page = pdf[item["page"] - 1]
        boxes = text_line_boxes(item) or (item["box"],)
        parts = [area for box in boxes if (area := display_area(page, box))]
        if parts:
            regions[item["id"]] = parts
    return regions


def display_is_upright(page):
    """A rotated scan and a rotated text layout do not imply the same line order."""
    evidence = page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)
    native = visible = 0
    m = page.rotation_matrix
    for block in evidence["blocks"]:
        for line in block.get("lines", []):
            dx, dy = line["dir"]
            if dx > 0.99:
                native += 1
            elif m.a * dx + m.c * dy > 0.99:
                visible += 1
    return visible >= native


def _turn_grid(payload, angle):
    """Rotate the physical cell intervals, including merged rows and columns."""
    rows, cols = payload["row_count"], payload["column_count"]
    for cell in payload["cells"]:
        y, x, h, w = (cell[k] for k in ("row", "column", "row_span", "column_span"))
        if angle == 90:
            y, x, h, w = cols - x - w, y, w, h
        elif angle == 180:
            y, x = rows - y - h, cols - x - w
        elif angle == 270:
            y, x, h, w = x, rows - y - h, w, h
        cell.update(row=y, column=x, row_span=h, column_span=w)
    payload["cells"].sort(key=lambda cell: (cell["row"], cell["column"]))
    if angle in (90, 270):
        payload.update(row_count=cols, column_count=rows)


def unrotate_nodes(page, nodes):
    """Use a private view for native, horizontally typeset text. Do not modify SourceIR."""
    result = deepcopy(nodes)
    m = page.derotation_matrix
    for n in result:
        locations = [n["native_locator"], *(n.get("pdf_text_lines") or [])]
        if grid := n.get("table_payload"):
            _turn_grid(grid, page.rotation)
            locations.extend(c["native_locator"] for c in grid["cells"])
        for loc in locations:
            if loc.get("bbox"):
                loc["bbox"] = list(pymupdf.Rect(loc["bbox"]) * m)
    return result


def unrotate_result(page, entries):
    """Display-upright pages keep visual reading order until their final projection."""
    m = page.derotation_matrix

    def transform(entry):
        if entry.get("box") and "display_box" not in entry:
            entry["display_box"] = entry["box"]
            entry["box"] = list(pymupdf.Rect(entry["box"]) * m)
        if entry.get("parts"):
            entry["parts"] = [list(pymupdf.Rect(part) * m) for part in entry["parts"]]
        for key in ("cells", "children", "embedded", "legend"):
            for child in entry.get(key, []):
                transform(child)

    for entry in entries:
        transform(entry)
