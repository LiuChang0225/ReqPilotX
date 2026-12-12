"""Build source-bound, ordered review drafts without any generative model."""

import hashlib
import itertools
import json
import re
from collections import defaultdict
from pathlib import Path

import pymupdf

from .program_layout import (
    FIGURE,
    MARKER,
    NUMBER,
    TABLE,
    bind_media,
    figure_regions,
    inside,
    reconcile,
    union,
)
from .program_ocr import render_annotations
from .program_rows import table_records

VERSION = "program-items/2"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def native_lines(nodes, sections, toc):
    lines = []
    for n in nodes:
        ref = n["source_node_id"]
        if n["kind"] in ("watermark", "footer", "header", "table", "image", "figure"):
            continue
        bounds = n["native_locator"]["bbox"]
        if not bounds or not n["raw_text"].strip():
            continue
        for i, part in enumerate(
            n.get("pdf_text_lines")
            or [{"bbox": bounds, "start_offset": 0, "end_offset": len(n["raw_text"])}]
        ):
            text = n["raw_text"][part["start_offset"] : part["end_offset"]].strip()
            if text:
                lines.append(
                    {
                        "text": text,
                        "box": part["bbox"] or bounds,
                        "ref": ref,
                        "toc": ref in toc,
                        "label": next(
                            (
                                label
                                for label in sections.get(ref, [])
                                if re.match(re.escape(label) + r"(?![.．]?\d)", text)
                            ),
                            None,
                        ),
                    }
                )
    return sorted(lines, key=lambda x: (round(x["box"][1] / 3), x["box"][0]))


def join_markers(lines):
    """Join separately painted list labels to same-line text, including OCR order jitter."""
    ordered = sorted(lines, key=lambda l: l["box"][1])
    result = []
    marker = re.compile(r"^(?:[a-zA-Z0-9]{1,3}[.)）、．]|[•●○◆▪■▶])$")
    while ordered:
        group = [ordered.pop(0)]
        y = group[0]["box"][1]
        while ordered and ordered[0]["box"][1] - y < 3:
            group.append(ordered.pop(0))
        for l in sorted(group, key=lambda l: l["box"][0]):
            prev = result[-1] if result else None
            if (
                prev
                and marker.match(prev["text"])
                and abs(l["box"][1] - prev["box"][1]) < 4
                and -1 <= l["box"][0] - prev["box"][2] < 40
            ):
                prev.update(
                    text=prev["text"] + " " + l["text"],
                    box=union([prev["box"], l["box"]]),
                    extra_ref=l["ref"],
                )
            else:
                result.append(l.copy())
    return result


def paragraphs(lines, width):
    result = []
    for l in join_markers(lines):
        b, t = l["box"], l["text"]
        section = NUMBER.match(t)
        label = l.get("label")
        if (
            section
            and not label
            and len(t) < 80
            and not re.search("[，。；;]", t)
            and re.match(r"^(?:\d+(?:\.\d+)*\.\s|\d+\.\d+\.\d+\s)", t)
        ):
            label = section.group(1)
        if l["ref"].startswith("ocr-"):
            serial = re.match(r"^(\d+(?:\.\d+){1,6})(?=[\u3400-\u9fffA-Za-z ])", t)
            if serial and len(t) < 45 and not re.search(r"[。；，]", t):
                label = serial.group(1)
        kind = (
            "目录"
            if l.get("toc")
            else "章节"
            if label
            else "图题"
            if FIGURE.match(t)
            else "表题"
            if TABLE.match(t)
            else "正文"
        )
        if re.fullmatch(r"前\s*言|Foreword", t, re.IGNORECASE):
            kind = "前言"
        prev = result[-1] if result else None
        if (
            prev
            and kind == prev["kind"] == "正文"
            and not MARKER.match(t)
            and not re.match(r"^[A-Za-z][.．]\s*[\u3400-\u9fff]", t)
            and not section
        ):
            before = prev["text"].rstrip()
            delta = b[1] - prev["box"][3]
            continuation = (
                l["ref"] == prev["refs"][-1]
                or (prev["box"][2] > 0.73 * width and prev["box"][0] < 0.55 * width)
                or (len(before) < 5 and MARKER.match(before))
            )
            if (
                continuation
                and -3
                <= delta
                <= max(12 if l["ref"].startswith("ocr-") else 10, b[3] - b[1])
                and not re.search(r"[。！？；;!?]$|[a-zA-Z]{2,}\.$", before)
                and not re.match(r"^\[\w+", t)
            ):
                prev["text"] += "\n" + t
                prev["box"] = union([b, prev["box"]])
                if l["ref"] not in prev["refs"]:
                    prev["refs"].append(l["ref"])
                continue
        result.append(
            {
                "kind": kind,
                "box": b,
                "text": t,
                "refs": list(dict.fromkeys([l["ref"], l.get("extra_ref", l["ref"])])),
                "label": label,
            }
        )
    return result


def mark_running_headers(items, heights):
    """Preserve repeated OCR header text outside body paragraphs."""
    pages = defaultdict(set)
    candidates = []
    for item in items:
        if item["method"] != "OCR" or item["kind"] not in ("图", "正文"):
            continue
        p = item["page"]
        bottom = item["box"][3]
        if bottom > heights[p] * 0.092:
            continue
        for part in item["text"].splitlines():
            key = re.sub(r"\s+", "", part).strip("★☆*")
            if len(key) >= 4:
                pages[key].add(p)
        if item["kind"] == "正文":
            candidates.append(item)
    repeated = {k for k, seen in pages.items() if len(seen) >= 3}
    for item in candidates:
        p = item["page"]
        text = re.sub(r"\s+", "", item["text"]).strip("★☆*")
        if (
            text in repeated
            or not text
            and item["text"].strip() in ("★", "☆")
            and any(
                other["page"] == p
                and abs(item["box"][1] - other["box"][1]) < 4
                and abs(item["box"][2] - other["box"][0]) < 10
                and re.sub(r"\s+", "", other["text"]).strip("★☆*") in repeated
                for other in candidates
            )
        ):
            item["kind"] = "页眉"


def restore_cell_lines(page, grid):
    """Undo interleaved lines in dense grids without adding/removing glyphs."""
    if page.rotation:
        return
    for cell in grid["cells"]:
        t = cell["text"]
        if (
            not cell.get("box")
            or t.count(" ") < 4
            or len(t) < 14
            or not re.search(r"[一-龥]", t)
        ):
            continue
        # The table reader sometimes orders adjacent baselines by x. Require
        # two or more native lines in physical order and a strong reduction
        # in artificial gaps, in addition to an exact glyph multiset match.
        payload = page.get_text("dict", clip=cell["box"], flags=pymupdf.TEXTFLAGS_TEXT)
        lines = [
            line
            for block in payload["blocks"]
            for line in block.get("lines", [])
            if line["spans"]
        ]
        if len(lines) < 2 or any(line["dir"][0] < 0.99 for line in lines):
            continue
        baselines = [line["spans"][0]["origin"][1] for line in lines]
        if any(b - a < 1 for a, b in itertools.pairwise(baselines)):
            continue
        native = "\n".join(
            "".join(span["text"] for span in line["spans"]).strip() for line in lines
        )
        original = "".join(t.split())
        revised = "".join(native.split())
        if (
            revised != original
            and sorted(original) == sorted(revised)
            and native.count(" ") <= t.count(" ") * 0.65
            and t.count(" ") - native.count(" ") >= 3
        ):
            cell.update(text=native, source_text=t, order_basis="native_baselines")


def align_identifiers(page, grid):
    """Restore displaced underscores only when a native token proves the exact order."""
    if page.rotation:
        return
    for cell in grid["cells"]:
        t = cell["text"]
        if (
            "_" not in t
            or not cell.get("box")
            or not re.fullmatch(r"[A-Za-z0-9_*\s]+", t)
        ):
            continue
        words = page.get_text("words", clip=cell["box"])
        if len(words) == 1:
            word = words[0][4]
        elif len(words) == 2 and re.search(r"(?m)^[_ ]+$", t):
            first, second = words
            wrapped = (
                "_" in first[4]
                and "_" not in second[4]
                and second[1] > first[1] + 3
                and (
                    abs(second[0] - first[0]) < 9
                    or abs(second[0] + second[2] - first[0] - first[2]) < 8
                )
                and cell["box"][2] - first[2] < 25
            )
            superscript = (
                second[4].startswith("*_")
                and abs(first[2] - second[0]) < 4
                and abs(first[1] - second[1]) < 8
            )
            if not (wrapped or superscript):
                continue
            word = first[4] + second[4]
        else:
            continue
        flat = "".join(t.split())
        if (
            re.fullmatch(r"[A-Za-z][A-Za-z0-9_*]*", word)
            and word.count("_") == flat.count("_")
            and word.replace("_", "") == flat.replace("_", "")
            and word != t
        ):
            cell.update(text=word, source_text=t)


def native_grid_coordinates(page, grid, items):
    """Reconcile a display-space grid only when native bounds contradict it."""
    if not page.rotation:
        return
    rect = pymupdf.Rect(grid["box"])
    native = page.rect * page.derotation_matrix
    if native.contains(rect) or not page.rect.contains(rect):
        return
    for entry in [grid, *grid["cells"], *items]:
        if entry.get("box"):
            entry["display_box"] = entry["box"]
            entry["box"] = list(pymupdf.Rect(entry["box"]) * page.derotation_matrix)


def extract_formulae(page, lines):
    """Preserve a numbered stacked fraction as page evidence, never a guessed linear equation."""
    results = []
    for caption in list(lines):
        if not re.search(r"公式\s*[（(]\s*\d+\s*[）)]\s*$", caption["text"]):
            continue
        middle = (caption["box"][1] + caption["box"][3]) / 2
        bars = [
            d["rect"]
            for d in page.get_drawings()
            if d["rect"].height < 1
            and 6 < d["rect"].width < page.rect.width * 0.5
            and abs(d["rect"].y0 - middle) < 5
        ]
        for bar in bars:
            group = [
                l
                for l in lines
                if abs((l["box"][1] + l["box"][3]) / 2 - bar.y0) < 12
                and l["box"][0] < caption["box"][2] + 1
            ]
            if caption not in group or not any(
                "=" in l["text"] or "＝" in l["text"] for l in group
            ):
                continue
            glyphs = [l for l in group if l["box"][0] < bar.x1 and l["box"][2] > bar.x0]
            if not any(l["box"][3] <= bar.y0 + 1 for l in glyphs) or not any(
                l["box"][3] > bar.y0 + 3 for l in glyphs
            ):
                continue
            box = list(
                (pymupdf.Rect(union(l["box"] for l in group)) + (-2, -3, 2, 3))
                & page.cropbox
            )
            results.append(
                {
                    "kind": "公式",
                    "box": box,
                    "text": "\n".join(l["text"] for l in group),
                    "refs": list(dict.fromkeys(l["ref"] for l in group)),
                    "context": "公式的行序仅供定位，须按原图核对上下位置和公式编号。",
                    "parts": [l["box"] for l in group],
                }
            )
            for l in group:
                lines.remove(l)
            break
    return results


def compile_program(bundle, progress=None, ocr=True):
    root = Path(bundle)
    data = read(root / "manifest.json")
    ir = read(root / "source_ir.json")
    tree = read(root / "structure.json")
    sha = ir["source_sha256"]
    if (
        sha != data["source"]["sha256"]
        or tree["source_ir_id"] != ir["source_ir_id"]
        or hashlib.sha256((root / "source.pdf").read_bytes()).hexdigest() != sha
    ):
        raise ValueError("Source binding mismatch")
    nodes = defaultdict(list)
    for n in ir["nodes"]:
        nodes[n["native_locator"]["page_number"]].append(n)
    toc = set()
    sections = defaultdict(list)
    source = {}
    for n in tree["nodes"]:
        refs = [r["source_id"] for r in n["source_refs"] if r["kind"] == "source_node"]
        if n["boundary_basis"] == "toc_block":
            toc.update(refs)
        if refs and n["kind"] == "section" and n["explicit_label"]:
            for ref in refs:
                sections[ref].append(n["explicit_label"])
        if refs and n["kind"] == "table":
            source[n["structure_node_id"]] = refs[0]
    links = {
        source[r["target_structure_node_id"]]: source[r["source_structure_node_id"]]
        for r in tree["relations"]
        if r["kind"] == "continues"
        and r["target_structure_node_id"] in source
        and r["source_structure_node_id"] in source
    }
    visual = {
        p
        for g in data["gaps"]
        if g["code"] != "pdf_page_without_locatable_content"
        for p in g["pages"]
    }
    # Repeated leaders with no heading text signal a degraded text layer even
    # where punctuation is selectable. Re-read rather than trusting the dots.
    degraded_toc = set()
    for page_number, blocks in nodes.items():
        raw = "".join(n["raw_text"] for n in blocks if n["kind"] == "paragraph")
        if (
            len(re.findall(r"[.·…]{6,}", raw)) >= 5
            and len(re.findall(r"[\u3400-\u9fffA-Za-z]", raw)) < 20
        ):
            visual.add(page_number)
            degraded_toc.add(page_number)
    items = []
    grids = {}
    warnings = []
    history = {}
    path = ""
    anchors = []
    decorations = []
    heights = {}
    with pymupdf.open(root / "source.pdf") as pdf:
        for p, page in enumerate(pdf, 1):
            if progress:
                progress(p, len(pdf))
            page_nodes = nodes[p]
            width, height = page.cropbox.width, page.cropbox.height
            heights[p] = height
            full = [0, 0, width, height]
            if p in visual:
                from .program_ocr import ocr_grids, read_page, refine_lines

                cache = root / (
                    f"ocr-{p}.json"
                    if render_annotations(page)
                    else f"ocr-clean-{p}.json"
                )
                if ocr and not cache.exists():
                    try:
                        observations = read_page(page)
                        cache.write_text(
                            json.dumps(observations, ensure_ascii=False),
                            encoding="utf-8",
                        )
                    except (ImportError, RuntimeError, ValueError, OSError):
                        warnings.append([p, "OCR 不可用，须核对原页"])
                obs = read(cache) if cache.exists() else []
                lines = [dict(l, ref=f"ocr-{p}-{i}") for i, l in enumerate(obs)]
                if obs and ocr:
                    refine_lines(page, lines)
                    for line in lines:
                        if line.get("ambiguous_glyph"):
                            warnings.append(
                                [
                                    p,
                                    "形近字未能确认，按原图检查 · "
                                    + line["text"][:100],
                                ]
                            )
                if p in degraded_toc:
                    for line in lines:
                        line["toc"] = True
                tables = ocr_grids(page, lines) if obs and p not in degraded_toc else []
                warnings.append(
                    [p, "OCR 文字和网格待核对" if obs else "缺少可信文字，请核对原页"]
                )
            else:
                lines = native_lines(page_nodes, sections, toc)
                tables = None
            drawings = (
                page.get_drawings()
                if tables is None
                and any(x["table_payload"] for x in page_nodes)
                or any(FIGURE.match(l["text"]) for l in lines)
                else []
            )
            images = [
                n["native_locator"]["bbox"]
                for n in page_nodes
                if n["kind"] in ("image", "figure")
                and n["native_locator"]["bbox"]
                and 12
                < pymupdf.Rect(n["native_locator"]["bbox"]).get_area()
                < width * height * 0.85
            ]
            if tables is None:
                tables = reconcile(page, page_nodes, lines, drawings)
            figs = figure_regions(page, lines, tables, images, drawings)
            bind_media(tables, images, drawings)
            for b in images:
                # A watermark or page background must not own normal paragraphs.
                if (
                    sum(
                        1 for l in lines if inside(b, l["box"]) and len(l["text"]) >= 24
                    )
                    > 2
                ):
                    warnings.append([p, "图像与正文重叠，请核对图形位置"])
                    continue
                rect = pymupdf.Rect(b)
                if (
                    rect.width < 25
                    or rect.height < 25
                    or rect.get_area() < 1200
                    or b[3] < 0.065 * height
                ):
                    continue
                if not any(inside(obj["box"], b) for obj in figs + tables):
                    figs.append(
                        {
                            "box": b,
                            "caption": "",
                            "parts": [b],
                            "ref": next(
                                n["source_node_id"]
                                for n in page_nodes
                                if n["native_locator"]["bbox"] == b
                            ),
                        }
                    )
            page_items = []
            if any(
                n["kind"] == "image" and not n["native_locator"]["bbox"]
                for n in page_nodes
            ):
                warnings.append([p, "部分图像片段没有独立位置，请对照原页"])
            if any(
                t["children"] and any(not a.get("owner") for a in t["children"])
                for t in tables
            ):
                warnings.append([p, "子表缺少父格定位"])
            if any(
                l["text"].startswith("图")
                and FIGURE.match(l["text"])
                and not any(inside(f["box"], l["box"]) for f in figs)
                for l in lines
            ):
                warnings.append([p, "图题与图形归属待核对"])
            if len([g for g in tables if g["box"][3] - g["box"][1] < 25]) > 2:
                warnings.append([p, "多个小型表格需核对边界"])
            for fig in figs:
                labels = [
                    l["text"]
                    for l in lines
                    if inside(fig["box"], l["box"]) and l["text"] not in fig["caption"]
                ]
                page_items.append(
                    {
                        "kind": "图",
                        "box": fig["box"],
                        "text": "\n".join([fig["caption"]] + labels).strip(),
                        "refs": [fig["ref"]],
                        "parts": fig["parts"],
                    }
                )
            for g in tables:
                key = f"T{len(grids) + 1:04d}"
                g.update(page=p, continues=links.get(g["ref"]))
                if p not in visual:
                    restore_cell_lines(page, g)
                    align_identifiers(page, g)
                records = table_records(g, key, grids, warnings)
                page_items.extend(records)
                grids[key] = g
            outside = [
                l
                for l in lines
                if not any(inside(t["box"], l["box"]) for t in figs + tables)
            ]
            formulas = extract_formulae(page, outside)
            if formulas:
                page_items.extend(formulas)
                warnings.append([p, "分式已按原图保留，请核对分子、分母及编号"])
            text_items = paragraphs(outside, width)
            if (
                p == 1
                and not tables
                and not any(r["kind"] == "章节" for r in text_items)
                and any(
                    re.search(r"发布|实施|代替|封面|发布日期", r["text"])
                    for r in text_items
                )
            ):
                for record in text_items:
                    if record["kind"] == "正文":
                        record["kind"] = "封面"
            for r in text_items:
                if m := re.match(r"^\[\s*([√✓xX]?)\s*\]", r["text"]):
                    r["option_state"] = "checked" if m.group(1) else "unchecked"
            page_items.extend(text_items)
            # An isolated end rule is not a statement. Retain its anchor in
            # the source snapshot, including the painted characters.
            if p == len(pdf) and len(page_items) > 1:
                last = max(page_items, key=lambda a: a["box"][3])
                if (
                    last["kind"] == "正文"
                    and re.fullmatch(r"[_—―－-]{5,}", last["text"])
                    and abs((last["box"][0] + last["box"][2]) / 2 - width / 2)
                    < 0.12 * width
                    and last["box"][1]
                    - max(a["box"][3] for a in page_items if a is not last)
                    > 8
                ):
                    decorations.append(dict(last, page=p, kind="结束线"))
                    page_items.remove(last)
            if not page_items:
                pix = page.get_pixmap(
                    matrix=pymupdf.Matrix(0.8, 0.8), colorspace=pymupdf.csGRAY
                )
                if min(pix.samples, default=255) < 245:
                    page_items.append(
                        {"kind": "原页", "box": full, "text": "", "refs": [f"page-{p}"]}
                    )
                    warnings.append([p, "可见内容缺少独立锚点"])
                else:
                    anchors.append([p, "空白页"])
            if page.rotation:
                for key, grid in grids.items():
                    if grid["page"] == p:
                        native_grid_coordinates(
                            page, grid, [r for r in page_items if r.get("table") == key]
                        )
            for r in sorted(
                page_items, key=lambda x: (round(x["box"][1] / 3), x["box"][0])
            ):
                if r["kind"] in ("前言", "目录", "封面"):
                    path = r["kind"]
                if r["kind"] == "章节":
                    label = str(r["label"]).replace("．", ".")
                    parent = label.rpartition(".")[0]
                    path = " / ".join(filter(None, [history.get(parent), r["text"]]))
                    history[label] = path
                    if label.endswith(".0") and label.count(".") == 1:
                        history[parent] = r["text"]
                        path = r["text"]
                        history[label] = path
                r.update(
                    page=p,
                    id=f"SRC-{len(items) + 1:05d}",
                    section=path,
                    method="OCR" if p in visual else "PDF",
                )
                r["box"] = [round(x, 2) for x in r["box"]]
                if r.get("row_key"):
                    grids[r["table"]]["last_record"] = r["id"]
                items.append(r)
    mark_running_headers(items, heights)
    return {
        "version": VERSION,
        "sha256": sha,
        "source_ir_id": ir["source_ir_id"],
        "pages": data["source"]["page_count"],
        "items": items,
        "tables": grids,
        "warnings": warnings,
        "excluded": anchors,
        "decorations": decorations,
    }
