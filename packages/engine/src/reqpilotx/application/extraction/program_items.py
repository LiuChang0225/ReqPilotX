"""Build source-bound, ordered review drafts without any generative model."""

import hashlib
import itertools
import json
import math
import re
from collections import defaultdict
from pathlib import Path

import pymupdf

from .program_clause_links import bind_clause_links, bind_clause_navigation
from .program_cell_bounds import restore_clipped_cells
from .program_cells import restore_cell_scripts, restore_grid_edges
from .program_geometry import display_is_upright, unrotate_nodes, unrotate_result
from .program_layout import (
    FIGURE,
    bind_media,
    figure_record,
    figure_regions,
    inside,
    reconcile,
    union,
)
from .program_parallel import bind_parallel_lists
from .program_obligations import split_obligations
from .program_ocr import render_annotations
from .program_rows import bind_table_context, table_records
from .program_seams import record_open_edges
from .program_native_order import restore_dense_cells
from .program_sections import Outline, PageMargins, glossary_heading
from .program_text import bind_media_references, paragraphs

VERSION = "program-items/10"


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
    ordered = sorted(lines, key=lambda x: (round(x["box"][1] / 3), x["box"][0]))
    # A bilingual contents heading and a run of leaders are local page evidence.
    # Stop before the first non-index row, even when the body begins on this page.
    for index, line in enumerate(ordered[:5]):
        if re.fullmatch(r"(?:目\s*[次录]|(?:table of )?contents)", line["text"], re.I):
            end = index + 1
            if end < len(ordered) and re.fullmatch(
                r"(?:目\s*[次录]|(?:table of )?contents)", ordered[end]["text"], re.I
            ):
                end += 1
            start = end
            while end < len(ordered) and re.search(
                r"(?:[.．·]{4,}|…{2,})\s*(?:\d{1,4}|[IVXLCDM]{1,6})$",
                ordered[end]["text"], re.I,
            ):
                end += 1
            if end - start >= 2:
                for entry in ordered[index:end]:
                    entry.update(toc=True, label=None)
                break
    return ordered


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


def extract_formulae(page, lines, *, display_layout=False):
    """Preserve a numbered stacked fraction as page evidence, never a guessed linear equation."""
    results = []
    frame = page.rect if display_layout else page.rect * page.derotation_matrix
    for caption in list(lines):
        if not re.search(r"公式\s*[（(]\s*\d+\s*[）)]\s*$", caption["text"]):
            continue
        middle = (caption["box"][1] + caption["box"][3]) / 2
        rects = (
            d["rect"] * page.rotation_matrix if display_layout else d["rect"]
            for d in page.get_drawings()
        )
        bars = [
            r
            for r in rects
            if r.height < 1
            and 6 < r.width < frame.width * 0.5
            and abs(r.y0 - middle) < 5
        ]
        for bar in bars:
            group = [
                line
                for line in lines
                if abs((line["box"][1] + line["box"][3]) / 2 - bar.y0) < 12
                and line["box"][0] < caption["box"][2] + 1
            ]
            if caption not in group or not any(
                "=" in line["text"] or "＝" in line["text"] for line in group
            ):
                continue
            glyphs = [
                line
                for line in group
                if line["box"][0] < bar.x1 and line["box"][2] > bar.x0
            ]
            if not any(line["box"][3] <= bar.y0 + 1 for line in glyphs) or not any(
                line["box"][3] > bar.y0 + 3 for line in glyphs
            ):
                continue
            box = list(
                (pymupdf.Rect(union(line["box"] for line in group)) + (-2, -3, 2, 3))
                & frame
            )
            results.append(
                {
                    "kind": "公式",
                    "box": box,
                    "text": "\n".join(line["text"] for line in group),
                    "refs": list(dict.fromkeys(line["ref"] for line in group)),
                    "context": "公式的行序仅供定位，须按原图核对上下位置和公式编号。",
                    "parts": [line["box"] for line in group],
                }
            )
            for line in group:
                lines.remove(line)
            break
    return results


def _valid_observations(observations):
    return isinstance(observations, list) and all(
        isinstance(line, dict)
        and isinstance(line.get("text"), str)
        and line["text"].strip()
        and isinstance(line.get("box"), list)
        and len(line["box"]) == 4
        and all(isinstance(x, (int, float)) and math.isfinite(x) for x in line["box"])
        and line["box"][0] < line["box"][2]
        and line["box"][1] < line["box"][3]
        for line in observations
    )


def _visual_page(root, page, p, enabled, is_toc, warnings):
    """Isolate optional OCR stages and keep the first read if refinement fails."""
    from .program_ocr import ocr_grids, read_page, refine_lines

    cache = root / (
        f"ocr-{p}.json" if render_annotations(page) else f"ocr-clean-{p}.json"
    )
    obs = []
    if cache.exists():
        try:
            obs = read(cache)
            if not _valid_observations(obs):
                raise ValueError("invalid observations")
        except (OSError, ValueError):
            obs = []
            warnings.append([p, "OCR 缓存不完整，已忽略"])
    if enabled and not obs:
        # OCR backends may raise provider-specific exceptions. Keep this
        # boundary local to the optional call and never expose provider text.
        try:
            obs = read_page(page)
        except Exception:
            return [], [], "OCR 不可用，请核对原页"
        if obs and _valid_observations(obs):
            temp = cache.with_suffix(".tmp")
            try:
                temp.write_text(json.dumps(obs, ensure_ascii=False), encoding="utf-8")
                temp.replace(cache)
            except OSError:
                warnings.append([p, "OCR 缓存写入失败，保留本次识别内容"])
    if not obs or not _valid_observations(obs):
        return [], [], "缺少可信文字，请核对原页"

    lines = [dict(line, ref=f"ocr-{p}-{i}") for i, line in enumerate(obs)]
    if enabled:
        refined = [line.copy() for line in lines]
        try:
            refine_lines(page, refined)
        except Exception:
            return lines, [], "OCR 复读失败，保留首读文字，请核对原页"
        lines = refined
    if is_toc:
        for line in lines:
            line["toc"] = True
        return lines, [], ""
    try:
        tables = ocr_grids(page, lines)
    except Exception:
        return lines, [], "OCR 网格识别失败，文字的行列归属待核对"
    return lines, tables, ""


def _page_records(page_items, outline, page, *, display_layout):
    caption_refs = set()
    ordered = sorted(
        page_items,
        key=lambda x: (
            round(x.get("display_box", x["box"])[1] / 3),
            x.get("display_box", x["box"])[0],
        ),
    )
    for i, row in enumerate(ordered):
        # Number, name and definition retain their independent text and boxes.
        title = glossary_heading(ordered, i, outline)
        if title:
            row.update(label=row["text"].strip(), kind="章节")
        outline.assign(
            row,
            follows_caption=bool(caption_refs.intersection(row.get("refs", ()))),
            heading_title=title,
        )
        caption_refs = (
            set(row.get("refs", ()))
            if row["kind"] in ("图题", "表题") or row["kind"] == "图" and row.get("caption")
            else set()
        )
        yield from split_obligations(page, row, display_layout=display_layout)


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
    margins = PageMargins(nodes)
    outline = Outline()
    anchors = []
    decorations = []
    heights = {}
    with pymupdf.open(root / "source.pdf") as pdf:
        for p, page in enumerate(pdf, 1):
            if progress:
                progress(p, len(pdf))
            page_nodes = nodes[p]
            # The rawdict adapter projects native glyph/image rectangles to page.rect.
            # OCR observations have already been derotated by read_page().
            projected = bool(
                page.rotation and ir.get("adapter_id") == "native-pdf-rawdict"
            )
            display_layout = projected and p not in visual and display_is_upright(page)
            if projected and not display_layout:
                page_nodes = unrotate_nodes(page, page_nodes)
            frame = page.rect if display_layout else page.cropbox
            width, height = frame.width, frame.height
            heights[p] = height
            full = [0, 0, width, height]
            review_reason = ""
            ambiguous = []
            if p in visual:
                lines, tables, review_reason = _visual_page(
                    root, page, p, ocr, p in degraded_toc, warnings
                )
                warnings.append([p, review_reason or "OCR 文字和网格待核对"])
                ambiguous = [line for line in lines if line.get("ambiguous_glyph")]
                for line in ambiguous:
                    warnings.append(
                        [p, "OCR 字形或单位未确认，请核对原图 · " + line["text"][:100]]
                    )
            else:
                lines = native_lines(page_nodes, sections, toc)
                tables = None
            lines, printed = margins.strip(p, height, lines, decorations)
            drawings = (
                page.get_drawings()
                if tables is None
                and any(x["table_payload"] for x in page_nodes)
                or any(FIGURE.match(line["text"]) for line in lines)
                else []
            )
            if display_layout:
                drawings = [
                    dict(d, rect=d["rect"] * page.rotation_matrix) for d in drawings
                ]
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
            figs = figure_regions(page, lines, tables, images, drawings, frame=frame)
            bind_media(tables, images, drawings)
            for b in images:
                # A watermark or page background must not own normal paragraphs.
                if (
                    sum(
                        1
                        for line in lines
                        if inside(b, line["box"]) and len(line["text"]) >= 24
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
                line["text"].startswith("图")
                and FIGURE.match(line["text"])
                and not any(inside(f["box"], line["box"]) for f in figs)
                for line in lines
            ):
                warnings.append([p, "图题与图形归属待核对"])
            if len([g for g in tables if g["box"][3] - g["box"][1] < 25]) > 2:
                warnings.append([p, "多个小型表格需核对边界"])
            page_items.extend(figure_record(fig, lines, page_nodes) for fig in figs)
            for g in sorted(tables, key=lambda g: (g["box"][1], g["box"][0])):
                key = f"T{len(grids) + 1:04d}"
                g.update(page=p, continues=links.get(g["ref"]))
                if p not in visual:
                    if not page.rotation:
                        restore_grid_edges(g, drawings, tables)
                        restore_clipped_cells(page, g, drawings)
                    restore_cell_lines(page, g)
                    align_identifiers(page, g)
                    restore_dense_cells(page, g)
                    restore_cell_scripts(page, g, drawings)
                records = table_records(
                    g, key, grids, warnings, page=page if p not in visual else None
                )
                if p not in visual and not page.rotation:
                    record_open_edges(g, drawings)
                page_items.extend(records)
                grids[key] = g
            outside = [
                line
                for line in lines
                if not any(inside(t["box"], line["box"]) for t in figs + tables)
            ]
            formulas = extract_formulae(page, outside, display_layout=display_layout)
            if formulas:
                page_items.extend(formulas)
                warnings.append([p, "分式已按原图保留，请核对分子、分母及编号"])
            text_items = paragraphs(outside, width, with_source_lines=True)
            outline.begin_page(p, printed, text_items, bool(tables))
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
            if review_reason and not lines:
                page_items.append(
                    {"kind": "原页", "box": full, "text": "", "refs": [f"page-{p}"]}
                )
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
            if display_layout:
                unrotate_result(
                    page,
                    [*tables, *page_items, *(d for d in decorations if d["page"] == p)],
                )
            elif page.rotation and not projected:
                for key, grid in grids.items():
                    if grid["page"] == p:
                        native_grid_coordinates(
                            page, grid, [r for r in page_items if r.get("table") == key]
                        )
            for r in _page_records(
                page_items,
                outline,
                page if p not in visual else None,
                display_layout=display_layout,
            ):
                r.update(
                    page=p,
                    id=f"SRC-{len(items) + 1:05d}",
                    method="原页"
                    if r["kind"] == "原页"
                    else "OCR"
                    if p in visual
                    else "PDF",
                )
                if review_reason:
                    r["review_reason"] = review_reason
                elif any(
                    line["ref"] in r["refs"]
                    or inside(r["box"], line["box"])
                    or line["text"] in r.get("context", "")
                    for line in ambiguous
                ):
                    r["review_reason"] = "OCR 字形或单位未确认，请核对原图"
                r["box"] = [round(x, 2) for x in r["box"]]
                if r.get("row_key"):
                    grids[r["table"]]["last_record"] = r["id"]
                items.append(r)
    bind_table_context(items, grids, warnings)
    bind_media_references(items)
    mark_running_headers(items, heights)
    bind_parallel_lists(items)
    bind_clause_links(items, grids)
    bind_clause_navigation(items)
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
