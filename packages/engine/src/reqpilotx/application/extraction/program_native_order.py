"""Repair table order only when native positions reproduce the first reading."""

import re
from typing import NamedTuple

import pymupdf


_DETACHED = re.compile(r"(?m)^[ \t]*_(?:[ \t]*_)*[ \t]*$")
_NOTE = re.compile(r"(?im)^\s*(?:注|note)\s*([1-9]\d?)\s*[:：.、]")


def _flat(text):
    return "".join(text.split())


class _Line(NamedTuple):
    text: str
    y: float
    size: float
    ink: list


def _lines(page, box):
    """Require horizontal monotone runs. Leave mixed vertical offsets to scripts."""
    data = page.get_text("rawdict", clip=box, flags=pymupdf.TEXTFLAGS_TEXT)
    rows = []
    for block in data["blocks"]:
        for line in block.get("lines", []):
            if line["dir"][0] < 0.999 or line.get("wmode"):
                return []
            chars = [c for s in line["spans"] for c in s["chars"]]
            ink = [c for c in chars if not c["c"].isspace()]
            if not ink:
                continue
            main = max(line["spans"], key=lambda s: s["size"])
            size, y = main["size"], main["origin"][1]
            if size <= 0:
                return []
            text = "".join(c["c"] for c in chars).strip()
            if rows and abs(rows[-1].y - y) < size * 0.06:
                prev = rows.pop()
                gap = ink[0]["origin"][0] - prev.ink[-1]["bbox"][2]
                if gap < -0.15 * size:
                    return []
                text = prev.text + (" " if gap > 0.15 * size else "") + text
                ink = prev.ink + ink
            if any(a["origin"][0] >= b["origin"][0] for a, b in zip(ink, ink[1:])):
                return []
            rows.append(_Line(text, y, size, ink))
    for row in rows:
        for i, ch in enumerate(row.ink):
            lift = (row.y - ch["origin"][1]) / row.size
            if abs(lift) <= 0.06:
                continue
            # An asterisk between the base and its underscore can be raised.
            if not (
                ch["c"] == "*"
                and 0.25 < lift < 0.8
                and 0 < i < len(row.ink) - 1
                and row.ink[i - 1]["c"].isalnum()
                and row.ink[i + 1]["c"] == "_"
                and all(
                    abs(row.ink[j]["bbox"][2] - row.ink[j + 1]["origin"][0])
                    < row.size * 0.2
                    for j in (i - 1, i)
                )
            ):
                return []
    return rows


def _underscores(source, native):
    """A detached run must belong to the immediately preceding physical line."""
    pieces = []
    for part in source.splitlines():
        if _DETACHED.fullmatch(part) and pieces:
            pieces[-1] += "\n" + part
        elif part.strip():
            pieces.append(part)
    if len(pieces) != len(native):
        return None
    result = []
    for part, printed in zip(pieces, native):
        a, b = _flat(part), _flat(printed)
        if a == b:
            result.append(part)
        elif (
            "\n" in part
            and re.search(r"[^\W_]\*?_+[^\W_]", b)
            and a == b.replace("_", "") + "_" * b.count("_")
        ):
            result.append(printed)
        else:
            return None
    return "\n".join(result)


def _interleaved(source, rows):
    """Prove the erroneous x-sort of two adjacent rows, keeping all other rows."""
    if len(rows) < 2 or source.count(" ") - sum(r.text.count(" ") for r in rows) < 3:
        return None
    remaining = _flat(source)
    i = 0
    while i < len(rows):
        first = rows[i]
        if remaining.startswith(_flat(first.text)):
            remaining = remaining[len(first.ink) :]
            i += 1
            continue
        if i + 1 == len(rows):
            return None
        second = rows[i + 1]
        if (
            second.y - first.y > 1.8 * first.size
            or min(len(first.ink), len(second.ink)) < 3
        ):
            return None
        order = sorted(first.ink + second.ink, key=lambda c: c["origin"][0])
        if not remaining.startswith("".join(c["c"] for c in order)):
            return None
        remaining = remaining[len(order) :]
        i += 2
    result = "\n".join(r.text for r in rows)
    if not remaining and _flat(result) != _flat(source):
        return result
    return None


def _raised_digit(source, rows):
    """A PDF may paint a reference as its own tiny line after a numeric value."""
    if len(rows) != 2:
        return None
    base, mark = sorted(rows, key=lambda r: r.size, reverse=True)
    if not (
        re.fullmatch(r"[1-9]\d?", mark.text)
        and 0.35 <= mark.size / base.size <= 0.75
        and 0.25 <= (base.y - mark.y) / base.size <= 0.8
        and abs(mark.ink[0]["origin"][0] - base.ink[-1]["bbox"][2]) <= base.size * 0.2
        and _underscores(source, [base.text + mark.text]) is not None
    ):
        return None
    return base.text, mark.text


def _restore_references(notes, marks):
    # Require numbered notes and a consecutive vertical run in the same column.
    # A continuation page can contain the final notes. Do not supply their text.
    for (row, col), (_, _, number) in marks.items():
        if (row - 1, col) in marks or number not in notes:
            continue
        run = []
        while (row, col) in marks:
            cell, label, digit = marks[row, col]
            if int(digit) != int(number) + len(run):
                break
            run.append((cell, label, digit))
            row += 1
        if sum(digit in notes for _, _, digit in run) < 2:
            continue
        for cell, label, digit in run:
            text = label + " " + digit
            cell.setdefault("source_text", cell["text"])
            cell.update(
                text=text,
                order_basis="native_raised_reference",
                script=dict(kind="superscript", start=len(label) + 1, end=len(text)),
            )


def restore_dense_cells(page, grid):
    """Extend baseline and single-token repair without guessing missing symbols."""
    if page.rotation:
        return
    notes = {n for c in grid["cells"] for n in _NOTE.findall(c["text"])}
    marks = {}
    for cell in grid["cells"]:
        source = cell["text"]
        if not cell.get("box") or any(
            cell.get(k) for k in ("script", "deviation", "review_reason")
        ):
            continue
        detached = _DETACHED.search(source)
        reference = (
            len(notes) >= 2
            and "row" in cell
            and "col" in cell
            and re.search(r"\d[\s_]*$", source)
        )
        if not (
            detached
            or reference
            or source.count(" ") >= 3
            and not cell.get("order_basis")
        ):
            continue
        rows = _lines(page, cell["box"])
        if not rows:
            continue
        if reference and (pair := _raised_digit(source, rows)):
            marks[cell["row"], cell["col"]] = (cell, *pair)
            continue
        if any(b.y - a.y < max(a.size, b.size) for a, b in zip(rows, rows[1:])):
            continue
        if detached:
            text = _underscores(source, [r.text for r in rows])
            basis = "native_inline_underscores"
        else:
            text = _interleaved(source, rows)
            basis = "native_interleaved_rows"
        if text and text != source:
            cell.setdefault("source_text", source)
            cell.update(text=text, order_basis=basis)
            if detached and "*" in text:
                positions = [m.start() for m in re.finditer(r"\S", text)]
                raised = [
                    c["origin"][1] < row.y - row.size * 0.25
                    for row in rows
                    for c in row.ink
                ]
                scripts = [
                    dict(kind="superscript", start=i, end=i + 1)
                    for i, high in zip(positions, raised)
                    if high
                ]
                if scripts:
                    cell["script"] = scripts[0]
                    if len(scripts) > 1:
                        cell["scripts"] = scripts
    _restore_references(notes, marks)
