"""Resolve native line wraps, parallel captions and evidence-bound media references."""

import re
from collections import defaultdict

from .program_layout import (
    FIGURE,
    LOCAL_NUMBER,
    MARKER,
    MEDIA_REF,
    NUMBER,
    TABLE,
    union,
)
from .structure_boundary_rules import explicit_section_label_from_text

MEASUREMENT = re.compile(
    r"^\d+\.\d+\s*(?:[fpnuμµmkMG]?(?:V|A|W|Ω|Hz|Pa|N|F|s|m|g|J|H|K)|"
    r"min|rpm|bar|dB|ppm|°[CF]|℃|%\s*(?:RH)?|毫秒|秒|毫米|±|[+−~～-]\s*\d)(?![A-Za-z])"
)
HAN = re.compile(r"[\u3400-\u9fff]")
OBLIGATION = re.compile(
    r"(?<![供响对适反])应(?!用|力|变|急|答)|不得|必须|严禁|禁止|须|不允许|"
    r"\b(?:must|shall|required|may not|should)\b",
    re.I,
)
LATIN = re.compile(r"[A-Za-z]{3,}")
LIST_LABEL = re.compile(r"^(?:[a-zA-Z0-9]{1,3}[.)）、．]|[•●○◆▪■▶])$")
STANDARD = re.compile(r"^[A-Z]{2,}(?:/[A-Z]+)?\s+\d{2,}(?:[-./:]\d+)*\b")
ENDS = re.compile(r"[。！？；;!?.]$")
NUMERIC = re.compile(r"\d+(?:\.\d+)*")
CONTINUED = re.compile(r"^\s*[（(]?\s*(?:续(?:表)?|continued\b)",re.I)


def _same_caption(left, right):
    # Only adjacent translations can establish that "A1" and "A.1"
    # are printed forms of the same appendix label.
    return left == right or bool(
        left and right and re.fullmatch(r"[A-Z][.．]?\d+",left)
        and re.sub(r"[.．]","",left)==re.sub(r"[.．]","",right)
        and re.fullmatch(r"[A-Z][.．]?\d+",right)
    )


def join_markers(lines):
    """Rejoin a separately painted list or caption label on the same baseline."""
    ordered = sorted(lines, key=lambda row: row["box"][1])
    # A parent number followed by at least two matching children in one
    # restored block is distinct from an isolated decimal value in a table.
    children = defaultdict(set)
    for line in ordered:
        if line.get("overlay_refs") and re.fullmatch(r"\d+\.\d+", line["text"]):
            children[line["ref"], line["text"].split(".")[0]].add(line["text"])
    parents = set()
    for line in ordered:
        if m := re.match(r"^(\d+)、\s*[^\d\s]", line["text"]):
            if len(children[line["ref"], m[1]]) >= 2:
                parents.add((line["ref"], m[1]))
    result = []
    start = 0
    while start < len(ordered):
        end = start + 1
        while (
            end < len(ordered) and ordered[end]["box"][1] - ordered[start]["box"][1] < 3
        ):
            end += 1
        for line in sorted(ordered[start:end], key=lambda row: row["box"][0]):
            prev = result[-1] if result else None
            if prev and abs(line["box"][1] - prev["box"][1]) < 4:
                gap = line["box"][0] - prev["box"][2]
                marker = LIST_LABEL.fullmatch(prev["text"])
                attached = (
                    prev["ref"] == line["ref"]
                    and NUMERIC.fullmatch(prev["text"])
                    and (prev.get("toc") or prev.get("label"))
                )
                caption = FIGURE.fullmatch(prev["text"]) or TABLE.fullmatch(
                    prev["text"]
                )
                if ((marker or attached) and -1 <= gap < 40) or (
                    caption and 0 <= gap < 24 and not MEDIA_REF.match(line["text"])
                ):
                    prev.update(
                        text=prev["text"] + " " + line["text"],
                        content_box=line["box"],
                        box=union([prev["box"], line["box"]]),
                        extra_ref=line["ref"],
                    )
                    continue
            row = line.copy()
            if (m := re.match(r"^(\d+)(?:\.\d+)?(?=、|$)", row["text"])) and (
                row["ref"],
                m[1],
            ) in parents:
                row["label"] = m[0]
            result.append(row)
        start = end
    return result


def _record(line):
    t = line["text"]
    label = line.get("label")
    section = NUMBER.match(t)
    # The source tree suppresses section labels inside candidate grids. Once
    # native text and the painted background agree, rerun the same grammar on
    # the restored paragraph. Measurements and contents entries still veto it.
    normalized = t.replace("．", ".")
    if not label and line.get("overlay_refs") and (
        section or re.match(r"^\d+(?:\.\d+)+[\u3400-\u9fff]", normalized)
    ):
        candidate = explicit_section_label_from_text(normalized, native_heading=False)
        if candidate and "." in candidate:
            label = candidate
    if (
        section
        and not label
        and len(t) < 80
        and re.match(r"^(?:\d+(?:\.\d+)*\.\s|\d+\.\d+\.\d+\s)", t)
    ):
        label = section[1]
    if line["ref"].startswith("ocr-"):
        serial = re.match(r"^(\d+(?:\.\d+){1,6})(?=[\u3400-\u9fffA-Za-z ])", t)
        if serial and len(t) < 45 and not re.search(r"[。；，]", t):
            label = serial[1]
    if MEASUREMENT.match(normalized):
        label = None
    record = dict(
        kind="正文",
        box=line["box"],
        text=t,
        label=label,
        refs=list(
            dict.fromkeys(
                [
                    line["ref"],
                    line.get("extra_ref", line["ref"]),
                    *line.get("overlay_refs", []),
                ]
            )
        ),
    )
    if line.get("toc"):
        record.update(kind="目录", label=None)
    elif re.fullmatch(r"前\s*言|Foreword", t, re.I):
        record["kind"] = "前言"
    elif label:
        # An original clause number still carries its own body and can be reviewed.
        if not (
            re.search(r"[。！？；;!?]$|[a-zA-Z0-9]\.$", t)
            or OBLIGATION.search(t)
            or line.get("overlay_refs") and re.search(r"[，。；]", t)
        ):
            record["kind"] = "章节"
    elif match := FIGURE.match(t) or TABLE.match(t):
        record.update(
            kind="图题" if FIGURE.match(t) else "表题", caption_number=match[1]
        )
    return record


def _append(prev, row):
    prev["text"] += "\n" + row["text"]
    prev["box"] = union([prev["box"], row["box"]])
    prev["refs"] = list(dict.fromkeys(prev["refs"] + row["refs"]))
    if "_source_lines" in prev:
        prev["_source_lines"].extend(row["_source_lines"])


def _wrap(prev, line, width, *, numeric_fragment=False):
    """Compare against the last physical line, never a union of earlier, longer lines."""
    before, t = prev["text"], line["text"]
    a, b = prev.get("content_box", prev["box"]), line["box"]
    h = b[3] - b[1]
    native = not line["ref"].startswith("ocr-")
    same = line["ref"] == prev["ref"]
    if not -3 <= b[1] - a[3] <= max(10 if native else 12, h):
        return False
    if not numeric_fragment and (
        (MARKER.match(t) and not re.match(r"^\([A-Z]{2,}\)", t))
        or re.match(r"^(?:[A-Za-z][.．]\s*[\u3400-\u9fff]|\[\w+)", t)
        or NUMBER.match(t)
        or STANDARD.match(t)
    ):
        return False
    wide = a[2] > 0.73 * width and a[0] < 0.55 * width
    if not (same or wide or len(before) < 5 and MARKER.match(before)):
        return False
    # A wrapped list can change source nodes. Its next line starts at the
    # hanging indent, beyond the marker, often with only one or two glyphs.
    hanging = (
        native
        and MARKER.match(before)
        and not ENDS.search(before)
        and a[2] > 0.82 * width
        and h < b[0] - a[0] < 2.65 * h
        and b[1] - a[3] < h * 0.8
        and bool(HAN.search(before)) == bool(HAN.search(t))
    )
    if (
        native
        and not same
        and not hanging
        and b[0] - a[0] > h
        and not (
            b[0] + b[2] > width * 0.9 and abs(b[0] + b[2] - a[0] - a[2]) < width * 0.06
        )
    ):
        return False
    # A full, indented first line may end exactly on a punctuation mark.
    if ENDS.search(before) and not re.search(r"(?:\b[A-Za-z]\.){2,}$", before):
        return (
            same
            and wide
            and a[0] - b[0] > h
            and bool(HAN.search(t))
            and bool(HAN.search(before))
        )
    if HAN.search(t) and not HAN.search(before) and LATIN.search(before):
        return False
    if HAN.search(before) and not HAN.search(t) and re.match(r"^[A-Z][a-z]{2,}\b", t):
        return False
    return True


def _continues_sentence(prev, line, width):
    """Avoid treating a wrapped value or a cross-reference as an outline boundary."""
    if (
        prev["ref"] != line["ref"]
        or line.get("label")
        or line.get("toc")
        or prev["box"][2] < width * 0.73
        or ENDS.search(prev["text"])
    ):
        return False
    before, t = prev["text"], line["text"]
    fragment = (
        re.match(r"^\d+\.\d+\.\s", t)
        and re.search("[，。；]", t)
        or re.search(r"(?:表|图|Table|Fig(?:ure)?\.?)\s*$", before, re.I)
        and re.match(r"^\d+[)）]", t)
        or re.search(r"(?:\b(?:and|or|in|see)|和|或|见)\s*$", before, re.I)
        and MEDIA_REF.fullmatch(t.rstrip(".。"))
    )
    return bool(fragment and _wrap(prev, line, width, numeric_fragment=True))


def _paired_enumeration(zh, en):
    """Chinese list punctuation and its aligned translation are local numbering."""
    if zh["kind"] != "正文" or en["kind"] not in ("正文", "章节"):
        return False
    a, b = zh["box"], en["box"]
    quoted = re.match(r'^[a-zA-Z][)）]\s*[“"]([A-Z0-9_-]{2,12})[”"]\s*[：:]', zh["text"])
    if quoted:
        return (
            bool(re.match(r'[“"]' + re.escape(quoted[1]) + r'[”"]\s*[:：]\s*[a-zA-Z]', en["text"]))
            and bool(HAN.search(zh["text"])) and not HAN.search(en["text"])
            and abs(a[0] - b[0]) < 25 and -2 <= b[1] - a[3] < 12
        )
    first = re.match(r"^(\d{1,3})[、）]", zh["text"])
    second = LOCAL_NUMBER.match(en["text"])
    return (
        first
        and second
        and first[1] == second[1]
        and HAN.search(zh["text"])
        and re.match("[A-Za-z]", second[2])
        and not HAN.search(en["text"])
        and abs(a[0] - b[0]) < 25
        and -2 <= b[1] - a[3] < 12
    )


def _parallel(zh, en):
    if zh["kind"] != "正文" or en["kind"] != "正文" or en.get("label"):
        return False
    a, b = zh["box"], en["box"]
    left, right = zh["text"], en["text"]
    if not (
        HAN.search(left)
        and not HAN.search(right)
        and LATIN.search(right)
        and re.match(r"^[A-Z]", right)
        and not STANDARD.match(right)
    ):
        return False
    if abs(a[0] - b[0]) > 32 or not -2 <= b[1] - a[3] <= 9:
        return False
    numbers = set(NUMERIC.findall(left))
    numbers.discard(zh.get("label"))
    other = set(NUMERIC.findall(right))
    return not (numbers and other and numbers.isdisjoint(other))


def paragraphs(lines, width, *, with_source_lines=False):
    """Preserve distinct numbered items and pair only adjacent bilingual evidence."""
    blocks = []
    previous = None
    for line in join_markers(lines):
        row = _record(line)
        if with_source_lines:
            row["_source_lines"] = [
                {key: row[key] for key in ("text", "box", "refs")}
            ]
        prev = blocks[-1] if blocks else None
        if (
            prev
            and row.get("caption_number")
            and row["kind"] == prev["kind"]
            and _same_caption(row["caption_number"],prev.get("caption_number"))
            and -2 <= row["box"][1] - prev["box"][3] < 14
            and bool(HAN.match(prev["text"])) != bool(HAN.match(row["text"]))
        ):
            _append(prev, row)
        elif prev and _paired_enumeration(prev, row):
            _append(prev, row)
            if with_source_lines:
                prev["_paired"] = True
        elif (
            prev
            and prev["kind"] == "正文"
            and _continues_sentence(previous, line, width)
        ):
            _append(prev, row)
        elif (
            prev
            and row["kind"] == prev["kind"] == "正文"
            and not row["label"]
            and _wrap(previous, line, width)
        ):
            _append(prev, row)
        else:
            blocks.append(row)
        previous = line
    # Across native source blocks require a recurring parallel layout on this
    # page. A solitary change of language is not evidence of an equivalent unit.
    pairs = {i for i in range(1, len(blocks)) if _parallel(blocks[i - 1], blocks[i])}
    result = []
    for i, row in enumerate(blocks):
        if i in pairs and (
            len(pairs) >= 2 or blocks[i - 1]["refs"][-1] == row["refs"][0]
        ):
            _append(result[-1], row)
            if with_source_lines:
                result[-1]["_paired"] = True
        else:
            result.append(row)
    return result


def bind_media_references(items):
    """Link only a unique figure or logical table, never a similarly numbered item."""
    targets = defaultdict(dict)
    primary = defaultdict(dict)
    for r in items:
        kind = r["kind"]
        if kind == "图":
            caption = r.get("caption", "")
            key = r["id"]
        elif kind == "表":
            caption = r.get("table_caption", "")
            key = r.get("logical_table") or r["table"]
        else:
            continue
        if match := MEDIA_REF.match(caption):
            numbers={match[2]}
            if kind=="表":
                for title in caption.splitlines()[1:]:
                    other=TABLE.match(title)
                    if (other and bool(HAN.match(caption)) != bool(HAN.match(title))
                        and _same_caption(match[2],other[1])):
                        numbers.add(other[1])
            for number in numbers:
                targets[kind, number].setdefault(key,r)
                if kind=="表" and not CONTINUED.match(caption[match.end():]):
                    primary[kind,number].setdefault(key,r)
    for i, r in enumerate(items):
        # A translated caption across a page break needs its own page anchor.
        if r["kind"] == "图题" and i:
            prior = items[i - 1]
            if (
                prior["kind"] == "图"
                and r["page"] == prior["page"] + 1
                and r.get("caption_number")
                and prior.get("caption_number") == r["caption_number"]
                and HAN.match(prior["caption"])
                and re.match("Fig", r["text"], re.I)
                and len(targets["图", r["caption_number"]]) == 1
            ):
                r["references"] = [
                    dict(
                        kind="图",
                        label="图" + r["caption_number"],
                        id=prior["id"],
                        page=prior["page"],
                    )
                ]
        if r["kind"] not in ("正文", "章节"):
            continue
        refs = {}
        for match in MEDIA_REF.finditer(r["text"]):
            kind = "图" if match[1][0].lower() in ("图", "f") else "表"
            number = match[2]
            label = kind + number
            # A single original caption is a valid citation destination even
            # if row continuity into later "(continued)" grids is unresolved.
            candidates = primary[kind,number] or targets[kind, number]
            target = next(iter(candidates.values())) if len(candidates) == 1 else {}
            refs[label] = dict(
                kind=kind, label=label, id=target.get("id", ""), page=target.get("page")
            )
        if refs:
            r["references"] = list(refs.values())
