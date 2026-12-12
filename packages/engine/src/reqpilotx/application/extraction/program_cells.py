"""Recover engineering symbols from the native glyphs inside each source cell."""

import re
from collections import Counter
from decimal import Decimal

import pymupdf

from .program_cell_boundaries import restore_ruled_cells


def _flat(s):
    return "".join(s.split())


def _native_rows(lines):
    """Keep horizontally separated symbols and their values on the same baseline."""
    parts = []
    for line in lines:
        ink = [
            (s["size"], c["origin"][1])
            for s in line["spans"]
            for c in s["chars"]
            if not c["c"].isspace()
        ]
        if ink:
            _, baseline = max(ink, key=lambda pair: pair[0])
            parts.append((baseline, line))
    row = []
    top = None
    for y, line in sorted(parts, key=lambda p: p[0]):
        if top is not None and y - top > 0.7:
            yield sorted(row, key=lambda s: s["bbox"][0])
            row = []
        if not row:
            top = y
        row.extend(line["spans"])
    if row:
        yield sorted(row, key=lambda s: s["bbox"][0])


def _shallow_index(source, spans, i, base, size, mark):
    """A small baseline drop alone cannot distinguish an index from small caps."""
    if i + 1 >= len(spans) or not re.fullmatch(r"[A-Za-zΑ-ω]", mark["c"]):
        return False
    body, _, tail = source.rpartition("\n")
    if tail.strip() != mark["c"] or not re.search(
        r"(?<!\w)" + re.escape(base["c"]) + r"\s*=\s*[+−-]?\d", body
    ):
        return False
    right = [c for c in spans[i + 1]["chars"] if not c["c"].isspace()]
    return (
        bool(right)
        and right[0]["c"] == "="
        and abs(right[0]["origin"][1] - base["origin"][1]) <= 0.03 * size
        and abs(mark["origin"][0] - base["bbox"][2]) <= 0.05 * size
        and -0.05 * size <= right[0]["origin"][0] - mark["bbox"][2] <= 0.5 * size
    )


def _line_scripts(source, spans):
    """Accept physical order or the same suffixes deferred to the end of this line."""
    ordinary = ""
    native = ""
    scripts = []
    previous = None
    for i, span in enumerate(spans):
        ink = [c for c in span["chars"] if not c["c"].isspace()]
        if not ink:
            continue
        text = "".join(c["c"] for c in ink)
        if previous and re.fullmatch(r"[a-zA-ZΑ-ωµ0-9]{1,15}", text):
            base, size = previous
            dy = ink[0]["origin"][1] - base["origin"][1]
            min_shift = 0.04 if span["size"] <= 0.6 * size else 0.08
            if (
                0.04 * size <= dy < min_shift * size
                and span["size"] <= 0.7 * size
                and len(ink) == 1
                and base["c"].isalpha()
                and _shallow_index(source, spans, i, base, size, ink[0])
            ):
                min_shift = 0.04
            if (
                base["c"].isalnum()
                and 0.4 * size <= span["size"] <= 0.87 * size
                and min_shift * size <= abs(dy) <= 0.55 * size
                and abs(ink[0]["origin"][0] - base["bbox"][2]) <= 0.2 * size
            ):
                kind = "subscript" if dy > 0 else "superscript"
                scripts.append((len(ordinary), len(native), text, kind))
                native += text
                previous = None
                continue
        previous = ink[-1], span["size"]
        ordinary += text
        native += text
    flat = _flat(source)
    deferred = flat != native
    if deferred and flat != ordinary + "".join(s[2] for s in scripts):
        return None
    if not scripts:
        return source, []
    # Move only the proven suffixes. Preserve the first reading's spaces
    # between independent words, quantities and operators.
    ends = [m.end() for m in re.finditer(r"\S", source)]
    cursor = 0
    out = ""
    positions = []
    for plain, full, suffix, kind in scripts:
        left = ends[(plain if deferred else full) - 1]
        out += source[cursor:left]
        positions.append(dict(kind=kind, start=len(out), end=len(out) + len(suffix)))
        out += suffix
        cursor = left if deferred else ends[full + len(suffix) - 1]
    stop = ends[len(ordinary) - 1] if deferred else len(source)
    return out + source[cursor:stop], positions


def _restore_scripts(cell, lines):
    source = cell["text"]
    pieces = source.split("\n")
    cursor = 0
    revised = ""
    scripts = []
    for spans in _native_rows(lines):
        length = sum(not c["c"].isspace() for span in spans for c in span["chars"])
        start = cursor
        while cursor < len(pieces) and length > 0:
            length -= len(_flat(pieces[cursor]))
            cursor += 1
        if length:
            return
        result = _line_scripts("\n".join(pieces[start:cursor]), spans)
        if result is None:
            return
        text, positions = result
        if revised:
            revised += "\n"
        scripts.extend(
            dict(
                kind=s["kind"],
                start=s["start"] + len(revised),
                end=s["end"] + len(revised),
            )
            for s in positions
        )
        revised += text
    if not scripts or cursor != len(pieces):
        return
    if revised != source:
        cell.setdefault("source_text", source)
        cell.update(text=revised, order_basis="native_script_positions")
    cell["script"] = scripts[0]
    if len(scripts) > 1:
        cell["scripts"] = scripts


def _minus_stroke(page, glyph):
    """Confirm the Symbol-font private glyph against the printed mark."""
    if glyph["c"] != "\uf02d" or not glyph["font"].lower().startswith("symbol"):
        return False
    rect = pymupdf.Rect(glyph["bbox"])
    if rect.is_empty or max(rect.width, rect.height) > 60:
        return False
    pix = page.get_pixmap(
        clip=rect, matrix=pymupdf.Matrix(6, 6), colorspace=pymupdf.csGRAY, alpha=False
    )
    ink = [i for i, v in enumerate(pix.samples) if v < 140]
    if not ink:
        return False
    x = {i % pix.width for i in ink}
    y = {i // pix.width for i in ink}
    return (
        len(x) == max(x) - min(x) + 1
        and len(y) == max(y) - min(y) + 1
        and len(x) >= max(pix.width * 0.55, 3 * len(y))
        and len(y) <= pix.height * 0.2
    )


_NUMBER = re.compile(r"[+\-−]?\d+(?:\.\d+)?")
_UNIT = re.compile(r"[a-zA-ZμµΩ°℃%]")


def _stacked_value(page, cell, lines):
    """Read only a nominal, two overlapping signed limits and a baseline unit."""
    glyphs = sorted(
        (
            dict(c, font=s["font"], size=s["size"])
            for line in lines
            for s in line["spans"]
            for c in s["chars"]
            if not c["c"].isspace()
        ),
        key=lambda c: c["origin"][0],
    )
    if len(glyphs) < 5 or not _UNIT.fullmatch(glyphs[-1]["c"]):
        return False
    units = []
    while glyphs and _UNIT.fullmatch(glyphs[-1]["c"]):
        units.insert(0, glyphs.pop())
    if not glyphs or any(c["c"] not in "0123456789.-+−\uf02d" for c in glyphs):
        return False
    base = glyphs[0]["origin"][1]
    size = glyphs[0]["size"]
    nominal = []
    while glyphs and abs(glyphs[0]["origin"][1] - base) < 0.1 * size:
        nominal.append(glyphs.pop(0))
    upper = [c for c in glyphs if c["origin"][1] < base]
    lower = [c for c in glyphs if c["origin"][1] > base]
    if not upper or not lower:
        return False

    def bounds(chars):
        rect = pymupdf.Rect()
        for c in chars:
            rect |= c["bbox"]
        return list(rect)

    parts = {"nominal": nominal, "upper": upper, "lower": lower, "unit": units}
    boxes = {name: bounds(chars) for name, chars in parts.items()}
    if boxes["upper"][0] >= boxes["lower"][2] or boxes["lower"][0] >= boxes["upper"][2]:
        return False

    # A plausible vertical stack must not fall back to a misleading
    # concatenation when the positions, digits or signs disagree.
    def uncertain():
        cell["review_reason"] = "原格上下偏差或符号未确认，请核对标称值与上下偏差。"
        return True

    raw = "".join(c["c"] for c in nominal + glyphs + units)
    if (
        Counter(raw) != Counter(_flat(cell["text"]))
        or len(upper) + len(lower) != len(glyphs)
        or any(not 0.12 * size <= abs(c["origin"][1] - base) <= size for c in glyphs)
        or any(abs(c["origin"][1] - base) > 0.27 * size for c in units)
        or not -0.15 * size
        <= min(boxes["upper"][0], boxes["lower"][0]) - boxes["nominal"][2]
        <= size
        or not -0.15 * size
        <= boxes["unit"][0] - max(boxes["upper"][2], boxes["lower"][2])
        <= size
    ):
        return uncertain()
    values = {}
    for name, chars in parts.items():
        value = "".join(c["c"] for c in chars)
        if value.startswith("\uf02d") and _minus_stroke(page, chars[0]):
            value = "-" + value[1:]
        if name != "unit":
            if not _NUMBER.fullmatch(value):
                return uncertain()
            if name != "nominal" and value[0].isdigit() and Decimal(value) != 0:
                return uncertain()
        values[name] = value
    if Decimal(values["upper"].replace("−", "-")) < Decimal(
        values["lower"].replace("−", "-")
    ):
        return uncertain()
    cell.setdefault("source_text", cell["text"])
    cell.update(
        text=(
            f"{values['nominal']} {values['unit']}（上偏差 {values['upper']}，"
            f"下偏差 {values['lower']}）"
        ),
        deviation=dict(values, boxes=boxes),
        order_basis="native_stacked_deviations",
    )
    return True


def restore_cell_scripts(page, grid, drawings=None):
    """Use physical positions, never a symbol dictionary, to repair table text."""
    if page.rotation:
        return
    restore_ruled_cells(page, grid, drawings)
    for cell in grid["cells"]:
        source = cell["text"]
        flat = _flat(source)
        if (
            not cell.get("box")
            or not 2 <= len(flat) <= 320
            or cell.get("deviation")
            or cell.get("script")
            or cell.get("review_reason")
        ):
            continue
        candidate = bool(
            re.search(r"[+\-−\uf02d]", flat) and re.search(r"\d.*\d", flat)
        )
        if not candidate and not re.search(r"[a-zA-ZΑ-ωµ]", flat):
            continue
        payload = page.get_text(
            "rawdict", clip=cell["box"], flags=pymupdf.TEXTFLAGS_TEXT
        )
        lines = [
            line
            for block in payload["blocks"]
            for line in block.get("lines", [])
            if line["dir"][0] > 0.999 and line["spans"]
        ]
        if candidate and _stacked_value(page, cell, lines):
            continue
        if any(len(line["spans"]) > 1 for line in lines):
            _restore_scripts(cell, lines)


def restore_grid_edges(grid, drawings, tables):
    """Undo page-wide snapping only when two disjoint tables prove separate edges."""
    if len(tables) < 2 or not drawings or "source_box" in grid:
        return
    box = grid["box"]
    peers = [
        t.get("source_box", t["box"])
        for t in tables
        if t is not grid and (t["box"][3] < box[1] or t["box"][1] > box[3])
    ]
    if not peers:
        return
    rules = [
        d["rect"]
        for d in drawings
        if d.get("type") == "s" and d["rect"].width < 0.05 and d["rect"].height > 8
    ]

    def edge(bounds, side):
        # Use the stroke centre, not the endpoints of intersecting horizontal rules.
        choices = {
            r.x0
            for r in rules
            if abs(r.x0 - bounds[side]) <= 3
            and abs(r.y0 - bounds[1]) <= 1.5
            and abs(r.y1 - bounds[3]) <= 1.5
        }
        return next(iter(choices)) if len(choices) == 1 else None

    for side in (0, 2):
        shared = box[side]
        current = edge(box, side)
        if current is None or abs(current - shared) < 0.25:
            continue
        # The shared first reading must lie between two separately drawn
        # lines. One local rule by itself might be an interior separator.
        if not any(
            abs(other[side] - shared) < 0.1
            and (x := edge(other, side)) is not None
            and (x - shared) * (current - shared) < 0
            for other in peers
        ):
            continue
        touched = [
            c
            for c in grid["cells"]
            if c.get("box") and abs(c["box"][side] - shared) < 0.1
        ]
        if not touched or any(
            (current >= c["box"][2] if side == 0 else current <= c["box"][0])
            for c in touched
        ):
            continue
        for obj in [grid, *touched]:
            obj.setdefault("source_box", list(obj["box"]))
            revised = list(obj["box"])
            revised[side] = current
            obj.update(box=revised, box_basis="native_vertical_rules")
