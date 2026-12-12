"""Physical sections inside ruled, mixed-content forms. No model or page-specific data."""

import re

from .program_layout import union

_SECTION = re.compile(r"^\s*\d+(?:[.．]\d+)*[)）、]\s*\S")
_SUBTITLE = re.compile(r"^\s*\d+(?:[.．]\d+)+\s+[^\W\d_]")
_PROSE = re.compile(
    r"(?<!响)应(?!用|答)|必须|须|不得|需满足|[≥≤><=]|[。；：:，,]|[0-9]\s*(?:[A-Za-z%℃]|年|次)"
)
_NOTE = re.compile(
    r"^(?:注[：:0-9]|备注[:：]|注note|note[:：]|上述|以上|sum\s+of)", re.I
)


def section_rows(grid, rows, heads):
    """Return only proven full-width bands bounded by a real index header or page end."""
    if grid["cols"] < 3 or any(role != ("index", 0) for _, role in heads):
        return set()

    def full(row):
        return (
            len(row) == 1
            and row[0]["col"] == 0
            and row[0]["cs"] == grid["cols"]
            and row[0]["rs"] == 1
            and not _NOTE.match(row[0]["text"].strip())
        )

    width = set()
    ends = [*(i for i, _ in heads), len(rows)]
    if not heads and rows and full(rows[0]):
        prefix = next((i for i, row in enumerate(rows) if not full(row)), len(rows))
        if 2 <= prefix < len(rows):
            ends.append(prefix)
    for end in ends:
        a = end
        while a and full(rows[a - 1]):
            a -= 1
        band = rows[a:end]
        if not band:
            continue
        words = "\n".join(c["text"] for row in band for c in row)
        numbered = any(
            _SECTION.match(t) or _SUBTITLE.match(t) for t in words.splitlines()
        )
        if numbered or (heads and len(words) > 72 and _PROSE.search(words)):
            width.update(range(a, end))
    return width


def previous_index(grid, grids, rows, first_break):
    """Match visible column edges even where other rows introduce extra grid tracks."""
    if not grids or first_break < 2 or grid.get("continues"):
        return None
    key = next(reversed(grids))
    prev = grids[key]
    prior = prev.get("schema", {})
    if (
        prior.get("mode") != "index"
        or prior.get("col") != 0
        or prior.get("open_tail")
        or prev["page"] + 1 != grid["page"]
        or grid["box"][1] > 95
        or prev["box"][3] < 660
        or prev.get("display_box")
    ):
        return None
    last = prior.get("last", "").strip()
    if last and not last.isdecimal():
        return None
    if not last and (prev.get("header_rows") or [0, 0])[-1] != prev["rows"]:
        return None
    end_row = [c for c in prev["cells"] if c["row"] + c["rs"] == prev["rows"]]
    if len(end_row) < 3:
        return None
    edges = sorted(c["box"][0] for c in end_row if c.get("box"))
    if len(edges) != len(end_row) or abs(grid["box"][2] - prev["box"][2]) > 1.0:
        return None
    for i in range(first_break):
        r = rows[i]
        if (
            not r
            or r[0]["col"] != 0
            or r[0]["text"].strip() != str(int(last or 0) + 1 + i)
        ):
            return None
        visible = sorted(
            c["box"][0]
            for row in rows[: i + 1]
            for c in row
            if c.get("box") and c["row"] + c["rs"] > i
        )
        if len(visible) != len(edges) or any(
            abs(a - b) > 1.0 for a, b in zip(visible, edges)
        ):
            return None
    return key, prev


def _source_lines(cell, page):
    """Only split on lines when native text proves the same order and line ownership."""
    raw = cell["text"]
    if page is None or page.rotation or not cell.get("box") or "\n" not in raw:
        return []
    native = page.get_text("dict", clip=cell["box"], flags=0)
    lines = []
    for block in native["blocks"]:
        for line in block.get("lines", ()):
            if line["dir"][0] < 0.999:
                continue
            text = "".join(s["text"] for s in line["spans"]).strip()
            if text:
                lines.append((text, list(line["bbox"])))
    lines.sort(key=lambda p: (p[1][1], p[1][0]))
    # Line breaks in the source cell may differ from a second native reading.
    # Recover the original substrings by matching only non-space characters.
    offsets = [m.start() for m in re.finditer(r"\S", raw)]
    if not offsets or "".join(raw.split()) != "".join(
        "".join(t.split()) for t, _ in lines
    ):
        return []
    result = []
    pos = 0
    for text, box in lines:
        plen = len("".join(text.split()))
        result.append((raw[offsets[pos] : offsets[pos + plen - 1] + 1], box))
        pos += plen
    return result


def band_records(g, key, cell, page, title):
    row = cell["row"] + 1
    base = dict(kind="表", table=key, rows=[row, row], refs=[g["ref"]])
    if not cell["text"].strip():
        media = [
            e["box"]
            for e in (*g.get("embedded", ()), *g.get("children", ()))
            if e.get("owner") and e["owner"][0] == row - 1 and e.get("box")
        ]
        if not media:
            return [], title
        return [
            dict(
                base,
                box=cell["box"],
                text="",
                context=title,
                table_role="section_figure",
                parts=media,
            )
        ], title
    lines = _source_lines(cell, page)
    if not lines:
        lines = [(cell["text"], cell.get("box") or g["box"])]
        # Do not move a line into a neighbour without a second geometric witness.
        if any(_SECTION.match(s) for s in cell["text"].splitlines()[1:]):
            cell.setdefault("review_reason", "同格包含段落分界，需核对相邻行的文字归属")
    cuts = [0] + [
        i
        for i, (s, _) in enumerate(lines)
        if i and (_SECTION.match(s) or _SUBTITLE.match(s))
    ]
    result = []
    for a, b in zip(cuts, cuts[1:] + [len(lines)]):
        text = "\n".join(s for s, _ in lines[a:b])
        top = text.splitlines()[0].strip()
        heading = (
            bool(_SECTION.match(top) or _SUBTITLE.match(top))
            and len(top) <= 56
            and not _PROSE.search(top)
        )
        if heading:
            title = top
        elif _SECTION.match(top) or _SUBTITLE.match(top):
            title = ""
        role = "section" if heading and top == text.strip() else "section_content"
        box = (
            union(box for _, box in lines[a:b])
            if len(cuts) > 1
            else cell.get("box") or g["box"]
        )
        result.append(
            dict(
                base,
                box=box,
                text=text,
                table_role=role,
                context="" if heading else title,
            )
        )
    return result, title


def split_form(g, key, grids, warnings, rows, bands, page, parse):
    """Delegate non-band ranges to the normal keyed-table parser with local row numbers."""
    records = []
    title = ""
    starts = sorted({0, g["rows"], *bands, *(i + 1 for i in bands)})
    for first, end in zip(starts, starts[1:]):
        if first in bands:
            new, title = band_records(g, key, rows[first][0], page, title)
            records.extend(new)
            g.pop("schema", None)
            continue
        cells = [dict(c, row=c["row"] - first) for row in rows[first:end] for c in row]
        part = dict(
            page=g["page"],
            ref=g["ref"],
            box=g["box"],
            cols=g["cols"],
            continues=g.get("continues") if first == 0 else None,
            rows=end - first,
            cells=cells,
        )
        inferred = previous_index(g, grids, rows, end) if first == 0 else None
        if inferred and not title:
            title = inferred[1]["schema"].get("section_title", "")
        current = parse(
            part,
            key,
            grids if first == 0 else {},
            warnings,
            carry=inferred,
            offset=first,
        )
        if (
            not part.get("schema")
            and first == 0
            and not part.get("header_rows")
            and current
        ):
            # The leading rows have no confirmed heading. Never borrow a later one.
            for record in current:
                if not record.get("pending_binding"):
                    reason = "表前行缺少已验证的列定义，保留原格待核对"
                    record.update(pending_binding=True, context=reason)
                    warnings.append([g["page"], f"{key} · {reason}"])
        local = part.get("header_rows")
        if local:
            local = [a + first for a in local]
            g.setdefault("header_bands", []).append(local)
            g["header_rows"] = local
        if "schema" in part:
            g["schema"] = part["schema"]
            if title:
                g["schema"]["section_title"] = title
        for r in current:
            r["rows"] = [a + first for a in r["rows"]]
            if local and r["rows"] == local and not r.get("row_key"):
                r["table_role"] = "header"
            if r.get("header_from") or r.get("table_role") == "header":
                h = local or grids.get(r.get("header_from"), {}).get("header_rows")
                if h:
                    r["header_rows"] = h
            if title and title not in r["context"]:
                r["context"] = "\n".join(filter(None, [title, r["context"]]))
            if inferred:
                r["binding_basis"] = "index_and_visible_edges"
            records.append(r)
    return records
