"""CPU OCR for untrusted PDF text layers. Observations never replace SourceIR."""

import itertools
import unicodedata
from functools import lru_cache


@lru_cache(maxsize=1)
def _reader():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR(
        intra_op_num_threads=2, inter_op_num_threads=1, det_limit_side_len=1100
    )


def render_annotations(page):
    """Hide floating sticky-note icons only. Preserve markup, forms and redactions."""
    if not page.first_annot or page.first_widget:
        return True
    return any(annot.type[1] != "Text" for annot in page.annots())


def read_page(page):
    import numpy as np
    import pymupdf

    # Limit image dimensions for oversized pages.
    scale = min(2.4, 2200 / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(
        annots=render_annotations(page),
        matrix=pymupdf.Matrix(scale, scale),
        alpha=False,
        colorspace=pymupdf.csRGB,
    )
    pixels = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
        (pix.height, pix.width, 3)
    )
    lines, _ = _reader()(pixels[:, :, ::-1].copy(), use_cls=False)
    observations = []
    for points, text, score in lines or ():
        xs, ys = zip(*points)
        rect = pymupdf.Rect(
            min(xs) / scale, min(ys) / scale, max(xs) / scale, max(ys) / scale
        )
        observations.append(
            {
                "text": text,
                "box": list(rect * page.derotation_matrix),
                "score": round(float(score), 4),
            }
        )
    return observations


def ocr_grids(page, lines):
    """Recover ruled cells from local visual evidence. Keep OCR confidence for review."""
    import cv2
    import numpy as np
    import pymupdf

    from .program_layout import grid, inside

    if page.rotation:
        return []
    scale = min(2, 2000 / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(
        annots=render_annotations(page),
        matrix=pymupdf.Matrix(scale, scale),
        colorspace=pymupdf.csGRAY,
    )
    gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    ink = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 11
    )
    horiz = cv2.morphologyEx(
        ink, cv2.MORPH_OPEN, np.ones((1, max(25, pix.width // 35)), np.uint8)
    )
    vert = cv2.morphologyEx(
        ink, cv2.MORPH_OPEN, np.ones((max(25, pix.height // 55), 1), np.uint8)
    )

    def axes(mask):
        peaks = np.where(mask)[0]
        return [
            int(np.mean(a))
            for a in np.split(peaks, np.where(np.diff(peaks) > 5)[0] + 1)
            if len(a)
        ]

    out = []
    for contour in cv2.findContours(
        cv2.dilate(horiz | vert, np.ones((3, 3), np.uint8)),
        cv2.RETR_EXTERNAL,
        cv2.CHAIN_APPROX_SIMPLE,
    )[0]:
        x, y, w, h = cv2.boundingRect(contour)
        if w < 100 or h < 40:
            continue
        xs = axes((vert[y : y + h, x : x + w] > 0).sum(0) > h * 0.27)
        ys = axes((horiz[y : y + h, x : x + w] > 0).sum(1) > w * 0.24)
        if len(xs) < 3 or len(ys) < 3 or len(xs) * len(ys) > 5000:
            continue
        cells = []
        for r, (top, bot) in enumerate(itertools.pairwise(ys)):
            for c, (left, right) in enumerate(itertools.pairwise(xs)):
                b = [
                    (x + left) / scale,
                    (y + top) / scale,
                    (x + right) / scale,
                    (y + bot) / scale,
                ]
                text = "\n".join(
                    line["text"] for line in lines if inside(b, line["box"])
                )
                cells.append(
                    {"row": r, "col": c, "box": b, "text": text, "rs": 1, "cs": 1}
                )
        if sum(bool(c["text"]) for c in cells) < 3:
            continue
        cells = resolve_cells(page, cells, horiz, vert, scale)
        out.append(
            grid(
                [
                    (x + xs[0]) / scale,
                    (y + ys[0]) / scale,
                    (x + xs[-1]) / scale,
                    (y + ys[-1]) / scale,
                ],
                cells,
                f"ocr-{page.number + 1}-{x}-{y}",
                len(ys) - 1,
                len(xs) - 1,
            )
        )
    return out


def reread_crop(page, box, scale):
    """Recognize a bounded line without another text detection pass."""
    import numpy as np
    import pymupdf

    rect = pymupdf.Rect(box) & page.rect
    if rect.is_empty or rect.width * scale > 3500 or rect.height * scale > 600:
        return "", 0
    px = page.get_pixmap(
        annots=render_annotations(page),
        clip=rect,
        matrix=pymupdf.Matrix(scale, scale),
        alpha=False,
        colorspace=pymupdf.csRGB,
    )
    arr = np.frombuffer(px.samples, dtype=np.uint8).reshape((px.height, px.width, 3))
    found, _ = _reader()(arr[:, :, ::-1].copy(), use_det=False, use_cls=False)
    if not found:
        return "", 0
    text, score = found[0]
    return text, float(score)


def verify_homoglyphs(page, line):
    """Treat suspicious terms as triggers only. Never replace from a dictionary."""
    import re

    text = line["text"]
    proposed = re.sub(r"(?<=[插输投进加注引接])人(?=[力速度口量设备端电])", "入", text)
    proposed = re.sub("情性(?=[物材气介])", "惰性", proposed)
    if proposed == text:
        return
    x, y, right, bottom = line["box"]
    readings = [
        reread_crop(page, [x - d, y - d, right + d, bottom + d], s)
        for s, d in ((4, 2), (3, 1), (3, 0), (4, 0))
    ]
    # The rest of the line, including every digit, unit and sign, must agree.
    if (
        sum(
            "".join(v.split()) == "".join(proposed.split()) and score >= 0.96
            for v, score in readings
        )
        >= 3
    ):
        line.update(text=proposed, first_read=text)
    else:
        line["ambiguous_glyph"] = True


def corroborate_degree(page, line):
    """Remove a double degree only when the local value and its context agree."""
    import re

    t = line["text"]
    if t.count("°℃") != 1:
        return
    left, right = t.split("°℃")
    if not re.search(r"\d[)）]?$", left):
        return

    # Substring agreement would accept "12℃" inside "-12℃" or "112℃".
    # Only whitespace and equivalent Unicode forms may vary across readings.
    def normalized(value):
        return unicodedata.normalize("NFKC", "".join(value.split()))

    expected = normalized(left + "℃" + right)
    x, y, r, b = line["box"]
    votes = 0
    for scale in (3.6, 4, 4.5, 5, 3.8, 3.4):
        result, confidence = reread_crop(page, [x, y, r, b], scale)
        if confidence >= 0.95 and expected == normalized(result):
            votes += 1
            if votes >= 3:
                break
    if votes >= 3:
        line.setdefault("first_read", t)
        line["text"] = left + "℃" + right
    else:
        line["ambiguous_glyph"] = True


def refine_lines(page, lines):
    """Resolve overlapping list labels and unit ambiguities against a second crop."""
    import re

    if page.rotation:
        return
    for line in lines:
        verify_homoglyphs(page, line)
        t = line["text"]
        x, y, right, bottom = line["box"]
        candidate = None
        if re.search(r"°℃|(?<=\d)C(?![a-zA-Z])|IS0(?=\d)", t):
            # Require both crop readings to support the same change. Never
            # replace a measured value or introduce a unit from context alone.
            def compact(v):
                return re.sub(r"\s+", "", v).replace("～", "~").replace("，", ",")

            variants = [
                reread_crop(page, [x - d, y - d, right + d, bottom + d], s)
                for s, d in [(4, 2), (3, 1), (3, 2), (3, 0), (4, 0)]
            ]
            for raw, correct in [
                (r"°℃", "℃"),
                (r"(?<=\d)C(?![a-zA-Z])", "℃"),
                (r"IS0(?=\d)", "ISO"),
            ]:
                altered = re.sub(raw, correct, t)
                if altered == t:
                    continue
                if (
                    sum(
                        compact(z) == compact(altered) and score >= 0.91
                        for z, score in variants
                    )
                    >= 2
                ):
                    candidate = altered
                    break
        if re.fullmatch(r"[A-Za-z0-9][.．、)].", t) and line.get("score", 1) < 0.93:
            # An OCR box reaching into its neighbour can read the first
            # strokes of the text twice. Crop off only the overlapping area.
            following = next(
                (
                    line
                    for line in lines
                    if x < line["box"][0] < right
                    and line["box"][2] > right
                    and abs(line["box"][1] - y) < 3
                ),
                None,
            )
            if following:
                end = following["box"][0] - min(4, (bottom - y) * 0.32)
                if end - x > 5:
                    tag, score = reread_crop(page, [x, y, end, bottom], 4)
                    if score >= 0.95 and tag == t[:2]:
                        candidate = tag
                        line["box"] = [x, y, end, bottom]
        if candidate:
            line.setdefault("first_read", t)
            line["text"] = candidate
        corroborate_degree(page, line)


def resolve_cells(page, cells, horiz, vert, scale):
    """Group OCR cells only across missing internal rules in a rectangular region."""
    import re
    import unicodedata

    mapping = {(c["row"], c["col"]): c for c in cells}

    def missing(a, vertical):
        x, y, r, b = (round(v * scale) for v in a["box"])
        if r - x < 10 or b - y < 10:
            return False
        mask = (
            vert[y + 3 : b - 3, max(0, r - 3) : r + 4]
            if vertical
            else horiz[max(0, b - 3) : b + 4, x + 3 : r - 3]
        )
        return mask.size > 0 and mask.any(axis=1 if vertical else 0).mean() < 0.12

    used = set()
    merged = []
    for (i, j), c in mapping.items():
        if (i, j) in used:
            continue
        last = j
        while (
            (i, last + 1) in mapping
            and (i, last + 1) not in used
            and missing(mapping[i, last], True)
        ):
            last += 1
        end = i
        while (
            (end + 1, j) in mapping
            and all(
                (end + 1, k) not in used and missing(mapping[end, k], False)
                for k in range(j, last + 1)
            )
            and all(missing(mapping[end + 1, k], True) for k in range(j, last))
        ):
            end += 1
        region = [(a, k) for a in range(i, end + 1) for k in range(j, last + 1)]
        used.update(region)
        piece = dict(
            c,
            rs=end - i + 1,
            cs=last - j + 1,
            box=c["box"][:2] + mapping[end, last]["box"][2:],
            text="\n".join(
                mapping[pos]["text"] for pos in region if mapping[pos]["text"]
            ),
        )
        merged.append(piece)
    # Read densely lettered headings as a line as well as individual cells.
    # Two matching views and agreement with every confident letter are required.
    for head in merged:
        if head["row"] > 2 or head["cs"] < 5 or not head["text"]:
            continue
        row = [
            c
            for c in merged
            if c["row"] == head["row"] + head["rs"]
            and head["col"] <= c["col"] < head["col"] + head["cs"]
        ]
        if len(row) != head["cs"] or any(len(c["text"]) > 1 for c in row):
            continue
        known = {
            idx: c["text"]
            for idx, c in enumerate(row)
            if re.fullmatch("[A-Z]", c["text"])
        }
        if len(known) < len(row) * 0.6 or len(known) == len(row):
            continue
        x, _y, r, b = head["box"]
        bottom = row[0]["box"][3]
        if bottom - b < 12:
            continue
        readings = []
        for scale2, pad in [(3, 3), (4, 4)]:
            value, score = reread_crop(
                page, [x + pad, b + pad, r - pad, bottom - pad], scale2
            )
            values = re.sub("[丨·| ]", "", unicodedata.normalize("NFKC", value))
            if (
                score >= 0.55
                and len(values) == len(row)
                and re.fullmatch("[A-Z]+", values)
                and all(values[k] == v for k, v in known.items())
            ):
                readings.append(values)
        if len(readings) == 2 and readings[0] == readings[1]:
            for idx, c in enumerate(row):
                if idx not in known:
                    c.update(first_read=c["text"], text=readings[0][idx])
    return merged
