"""Local V3 draft export. The document snapshot is the source for every sheet."""

from __future__ import annotations

import hashlib
import math
import unicodedata
from collections import Counter, defaultdict
from io import BytesIO
from itertools import zip_longest
from typing import NamedTuple

import pymupdf
import xlsxwriter

from reqpilotx.application.extraction.program_geometry import text_line_boxes
from reqpilotx.services.program_engineering import (
    engineering_rows,
    requirement_category,
)


def _assessment(item, decision, has_knowledge):
    """Describe an exported main item without changing the stored model result."""
    category = decision.get("category") or "未分类"
    reason = item.get("review_reason") or decision.get("classification", "")
    if category == "未分类":
        return [category, reason, "未分析", "", "", ""]
    if category == "待判定":
        return [category, reason, "待复核", "请先核对原文与分类。", "", ""]
    if category == "非需求":
        return [category, reason, "不适用", "非需求条目未做符合性分析。", "", ""]
    status = decision.get("status")
    if not status:
        note = "尚无分析结果。" if has_knowledge else "本版未使用知识库，仅做分类。"
        return [category, reason, "未分析", note, "", ""]
    citation = decision.get("citation") or ""
    quote = decision.get("quote") or ""
    analysis = decision.get("analysis", "")
    if status != "证据不足" and not (
        has_knowledge and citation.strip() and len(quote.strip()) >= 4
    ):
        status = "证据不足"
        analysis = "缺少可核对的知识库版本、来源或引文，请复核依据。"
    return [category, reason, status, analysis, citation, quote]


def _height(value, width):
    return sum(
        max(
            1,
            math.ceil(
                sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in part)
                / max(width - 4, 1)
            ),
        )
        for part in str(value).splitlines()
    )


def _pieces(body):
    """Keep every character while fitting each matrix text cell on screen."""
    current = ""
    for part in (body or "见原页图像").splitlines(keepends=True):
        while len(part) > 520:
            if current:
                yield current
            current = ""
            yield part[:520]
            part = part[520:]
        if current and _height(current + part, 64) > 21:
            yield current
            current = ""
        current += part
    if current:
        yield current


def _response_parts(text, width):
    """Fit each column into Excel's maximum row height without losing content."""
    if not text:
        yield ""
        return
    for part in _pieces(text):
        while _height(part, width) > 20:
            cut = min(len(part) - 1, (width - 4) * 10)
            while cut > 1 and _height(part[:cut], width) > 20:
                cut //= 2
            yield part[:cut]
            part = part[cut:]
        if part:
            yield part


def _header_bands(grid):
    if grid.get("header_bands"):
        return grid["header_bands"]
    return [grid["header_rows"]] if grid.get("header_rows") else []


def _role(category):
    if requirement_category(category):
        return "需求"
    return category


class _Link(NamedTuple):
    text: str
    sheet: str
    row: int  # Excel's one-based row, even when the matrix body spans multiple lines.
    column: str = "A"


class _Navigation:
    """Index only relationships in this snapshot. Titles alone never resolve a target."""

    def __init__(self, items, grids):
        self.items = {r["id"]: r for r in items}
        self.pieces = {r["id"]: list(_pieces(r["text"])) for r in items}
        self.matrix = {}
        self.anchors = {}
        self.groups = defaultdict(list)
        self.captions = {}
        self.references = defaultdict(list)
        self.parameters = defaultdict(dict)
        self.incoming = defaultdict(dict)
        self.next_table = {}
        self.visual = {}
        self.detail_rows = {}
        self.raw = {}
        self.raw_start = {}
        self.parent_cells = {}
        self.children = defaultdict(list)
        self.first_on_page = {}
        self.issues = defaultdict(list)
        matrix_row = 5
        for i, r in enumerate(items, 5):
            rid = r["id"]
            self.anchors[rid] = i
            self.first_on_page.setdefault(r["page"], i)
            if r.get("table") and r.get("review_reason"):
                origin = (
                    r.get("logical_table")
                    or grids.get(r["table"], {}).get("logical_table")
                    or r["table"]
                )
                self.issues[(origin, r["review_reason"])].append(r)
            self.matrix[rid] = matrix_row
            matrix_row += len(self.pieces[rid])
            if r.get("table") or r["kind"] in ("图", "表", "原页", "公式"):
                self.groups[r.get("table") or rid].append(r)
        for key, group in self.groups.items():
            g = grids.get(key, {})
            for caption in g.get("caption_ids", []):
                self.captions[caption] = key
            previous = g.get("previous_table") or group[0].get("previous_table")
            if previous:
                self.next_table[previous] = key
        for r in items:
            for ref in r.get("references", []):
                dest = self._reference(r, ref, grids)
                self.references[r["id"]].append((ref["label"], dest))
        row = 5
        for key, group in self.groups.items():
            self.visual[key] = row
            for offset, member in enumerate(group):
                self.detail_rows[member["id"]] = row + offset
            row += max(
                len(group),
                len(self.incoming[key]),
                len(grids.get(key, {}).get("caption_ids", [])),
            )

        row = 5
        for key in self.groups:
            if key in grids:
                row = self._index_grid(key, grids[key], row)

    def _reference(self, source, ref, grids):
        """Resolve a typed edge, validating both ends before linking a parameter."""
        target = self.items.get(ref.get("id"))
        if (
            not target
            or target is source
            or target["kind"] != ref.get("kind")
            or target["page"] != ref.get("page")
            or target["kind"] not in ("图", "表", "正文", "对照原文")
            or (target["kind"] == "对照原文" and not ref.get("navigation_only"))
        ):
            return None
        label = f"{ref['label']} · P{target['page']}"
        if "parameter" in ref:
            text, row = (
                (target, source) if target["kind"] == "正文" else (source, target)
            )
            key = ref["parameter"]
            span = ref.get("span")
            if (
                text["kind"] != "正文"
                or row["kind"] != "表"
                or not key
                or row.get("row_key") != key
                or not row.get("rows")
                or not isinstance(span, (tuple, list))
                or len(span) != 2
                or not all(type(i) is int for i in span)
                or not 0 <= span[0] < span[1] <= len(text["text"])
                or text["text"][span[0] : span[1]] != key
            ):
                return None
            grid = grids.get(row.get("table"), {})
            col = grid.get("schema", {}).get("col", 0)
            if not any(
                c["row"] + 1 == row["rows"][0]
                and c["col"] == col
                and c["text"].strip() == key
                for c in grid.get("cells", ())
            ):
                return None
            if target is row:
                if not ref.get("navigation_only") and not row.get("review_reason"):
                    self.parameters[source["id"]][row["id"]] = row
                self.incoming[row["table"]][source["id"]] = source
                return self.source(row["id"], label)
            label += f" · 第{span[0] + 1}–{span[1]}字"
        if ref.get("row_key") and (
            target["kind"] != "表" or ref["row_key"] != target.get("row_key")
        ):
            return None
        if target["kind"] in ("正文", "对照原文") or (
            target["kind"] == "表"
            and target.get("row_key")
            and (ref.get("row_key") or ref.get("navigation_only"))
        ):
            return _Link(label, "原文定位", self.anchors[target["id"]])
        key = target.get("table") or target["id"]
        self.incoming[key][source["id"]] = source
        return key

    def _index_grid(self, key, grid, row):
        """Assign each physical cell exactly one ledger row, including nested grids."""
        if grid["cells"]:
            self.raw_start[key] = row
        children = grid.get("children", [])
        addresses = {}
        for cell in grid["cells"]:
            self.raw.setdefault((key, cell["row"] + 1), row)
            if children:
                addresses[(cell["row"], cell["col"], cell["rs"], cell["cs"])] = row
            row += 1
        for number, child in enumerate(children, 1):
            subkey = f"{key}.{number}"
            owner = tuple(child.get("owner") or ())
            # The anchor and both spans must identify an actual parent cell.
            if owner in addresses and child["cells"]:
                parent = addresses[owner]
                self.parent_cells[subkey] = _Link(
                    f"{key} · 第{owner[0] + 1}行第{owner[1] + 1}列", "原表数据", parent
                )
                self.children[parent].append(_Link(subkey, "原表数据", row))
            row = self._index_grid(subkey, child, row)
        return row

    def table_issues(self, warnings):
        """A disputed header can affect many main rows on several pages."""
        grouped = [group for group in self.issues.values() if len(group) > 1]
        duplicates = {
            (r["page"], msg)
            for group in grouped
            for r in group
            for msg in (r["review_reason"], f"{r['table']} · {r['review_reason']}")
        }
        review = [
            (p, "原文捕获", msg, "")
            for p, msg in warnings
            if (p, msg) not in duplicates
        ]
        issue_rows = {}
        for group in grouped:
            first = group[0]
            links = []
            for table in dict.fromkeys(r["table"] for r in group):
                links.append(self.image(table, table))
            for r in group:
                issue_rows[r["id"]] = len(review) + 5
            review.append(
                (
                    first["page"],
                    first["id"],
                    first["review_reason"] + f"（影响 {len(group)} 条）",
                    "",
                    links,
                )
            )
        return review, issue_rows

    def image(self, key, label):
        return (
            _Link(label, "图表原件", self.visual[key]) if key in self.visual else label
        )

    def source(self, rid, label):
        return (
            _Link(label, "原文台账", self.matrix[rid]) if rid in self.matrix else label
        )

    def cells(self, key, rows=None):
        if not key:
            return ""
        if not rows:
            return (
                _Link(key, "原表数据", self.raw_start[key])
                if key in self.raw_start
                else key
            )
        start, end = rows
        label = f"{key} · {start}–{end}"
        row = self.raw.get((key, start))
        return _Link(label, "原表数据", row) if row else label

    def header(self, item, grids):
        key = item.get("table")
        grid = grids.get(key, {})
        origin = item.get("header_from")
        if (
            not origin
            and not item.get("header_rows")
            and (
                item.get("pending_binding")
                or item.get("table_role")
                in ("section", "section_content", "section_figure")
            )
        ):
            return ""
        if not origin:
            origin = (
                key
                if item.get("header_rows") or _header_bands(grid)
                else grid.get("header_from")
            )
        if not origin:
            return ""
        source = grids.get(origin, {})
        rows = item.get("header_rows") or source.get("header_rows")
        bands = _header_bands(source)
        if not rows and len(bands) == 1:
            rows = bands[0]
        # Never silently pick the first of several possible column definitions.
        if not rows and len(bands) > 1:
            return f"{origin} · 表头待核对"
        return self.cells(origin, rows)


def write_matrix(
    destination, program, source, filename, decisions=None, meta=None, reviews=None
):
    """Produce an editable matrix and exact page crops without trusting user-supplied formulas."""
    decisions = decisions or {}
    meta = meta or {}
    reviews = reviews or {}
    if hashlib.sha256(source.read_bytes()).hexdigest() != program["sha256"]:
        raise ValueError("Original changed")
    records = program["items"]
    main_items = [r for r in records if not r.get("continuation_of")]
    if not (set(decisions) | set(reviews)).issubset(r["id"] for r in main_items):
        raise ValueError("Unbound decision")
    filled = sum(bool(entry.get("decision")) for entry in reviews.values())
    assessments = {
        r["id"]: _assessment(r, decisions.get(r["id"], {}), bool(meta.get("kb")))
        for r in main_items
    }
    grids = program["tables"]
    nav = _Navigation(records, grids)
    categories = Counter(a[0] for a in assessments.values())
    counts = Counter(a[2] for a in assessments.values())
    classified = len(main_items) - categories["未分类"]
    analyzed = sum(counts[s] for s in ("符合", "部分符合", "不符合", "证据不足"))
    responses = list(engineering_rows(records, assessments, classified, nav.parameters))
    if not classified:
        stage = "工程预审草稿 · 未分类"
    elif not meta.get("kb"):
        stage = "分类草稿 · 未使用知识库"
    else:
        stage = "分析草稿"
    stage += (
        " · 含工程师记录" if filled == len(main_items) and filled else " · 待工程师复核"
    )
    with (
        pymupdf.open(source) as pdf,
        xlsxwriter.Workbook(
            str(destination),
            {
                "strings_to_formulas": False,
                "strings_to_urls": False,
                "strings_to_numbers": False,
            },
        ) as wb,
    ):
        wb.set_properties(
            {
                "title": "ReqPilotX · 需求矩阵 · " + stage,
                "author": "ReqPilotX",
                "comments": program["sha256"],
            }
        )

        def fmt(**attrs):
            return wb.add_format(
                {
                    "font_name": "Microsoft YaHei",
                    "font_size": 10,
                    "font_color": "#20384D",
                    "valign": "vcenter",
                }
                | attrs
            )

        navy = "#19394A"
        green = "#087967"
        gold = "#A9670D"
        title = fmt(
            font_color="#FFFFFF", font_size=14, bg_color=navy, bold=True, indent=1
        )
        sub = fmt(font_color="#436474", bg_color="#EAF1F3", indent=1, text_wrap=True)
        header = fmt(
            bg_color=green,
            font_color="white",
            bold=True,
            align="center",
            text_wrap=True,
        )
        link = fmt(
            font_color="#086C70", bold=True, underline=1, text_wrap=True, align="center"
        )
        warn = fmt(
            bg_color="#FEF1D9",
            font_color=gold,
            bold=True,
            text_wrap=True,
            align="center",
        )
        soft = fmt(
            bg_color="#E3F5EF",
            font_color="#116859",
            bold=True,
            text_wrap=True,
            align="center",
        )
        editable = fmt(
            font_color="#1557A6",
            bg_color="#F1F6FF",
            text_wrap=True,
            bottom=1,
            bottom_color="#D4DEEA",
        )
        cells = [
            fmt(bg_color=c, text_wrap=True, bottom=1, bottom_color="#E2EBEF", indent=1)
            for c in ["#FFFFFF", "#F3F7F9"]
        ]

        column_widths = {}

        def sheet(name, subtitle, head, widths, freeze=1):
            sh = wb.add_worksheet(name)
            column_widths[sh] = widths
            sh.set_zoom(85 if len(widths) > 7 else 95)
            sh.hide_gridlines(2)
            sh.set_landscape()
            sh.fit_to_pages(1, 0)
            sh.set_paper(8)
            sh.set_tab_color(green if name in ("需求矩阵", "交付概览") else "#54788B")
            sh.set_margins(0.25, 0.25, 0.45, 0.45)
            sh.set_footer("&LReqPilotX   /   " + program["sha256"][:12] + "&R&P  /  &N")
            sh.set_row(0, 5)
            sh.merge_range(
                1,
                0,
                1,
                len(widths) - 1,
                "REQPILOTX    /    " + name + "     ·     " + stage,
                title,
            )
            sh.set_row(1, 35)
            sh.merge_range(2, 0, 2, len(widths) - 1, subtitle, sub)
            sh.set_row(2, 32)
            for j, w in enumerate(widths):
                sh.set_column(j, j, w)
            sh.set_row(3, 31)
            sh.write_row(3, 0, head, header)
            sh.freeze_panes(4, freeze)
            sh.repeat_rows(0, 3)
            return sh

        # Keep the engineering response compact. The full extraction ledger is
        # an immutable record of the exported revision, not a second input form.
        pending = categories["未分类"] + categories["待判定"]
        if classified:
            scope = f"已判为需求 {len(responses)} 项   ·   待判定或未分类 {pending} 项见原文台账"
        else:
            scope = f"程序初筛 {len(responses)} 项   ·   仅供预审，完整原文见台账"
        response = sheet(
            "需求矩阵",
            f"{filename}    /    {scope}    /    点条款查原文，蓝色列供填写。",
            [
                "条款",
                "客户要求" if classified else "待核条款",
                "适用条件与关联参数",
                *(["分析建议与依据" if analyzed else "需求类别"] if classified else []),
                "工程师决定",
                "回复与措施",
                "原页",
            ],
            [20, 52, 32, *([32 if analyzed else 14] if classified else []), 16, 31, 10],
        )
        response.activate()
        response.set_zoom(80 if classified else 85)
        response.set_paper(9)
        overview = sheet(
            "交付概览", filename, ("检查项", "当前结果", "核对说明"), [26, 33, 70]
        )
        reference_count = max(map(len, nav.references.values()), default=0)
        note_count = max((len(r.get("shared_notes", [])) for r in records), default=0)
        widths = [17, 10, 12, 32, 64, 15, 30, 15, 42, 29, 48, 20, 36, 22, 52, 22]
        widths += [14, 21, 21, 40]
        widths += [18] * reference_count + [38] * note_count
        matrix = sheet(
            "原文台账",
            "完整快照，按 Q 列筛选。点编号查坐标，点类型看原图或首个引用。L、M 列为导出时的复核记录。请在「需求矩阵」填写回复。",
            [
                "原文编号",
                "PDF 页",
                "类型",
                "章节路径",
                "原文条目",
                "分类",
                "分类理由",
                "分析建议",
                "分析说明",
                "知识库来源",
                "依据原文",
                "原复核决定",
                "原复核备注 / 措施",
                "原表行键",
                "表头与共同条件",
                "续行归属",
                "原文判定",
                "原表 / 行",
                "表头来源",
                "图题 / 表题",
                *(f"关联原文 / 图表 {i + 1}" for i in range(reference_count)),
                *(f"共享表注 {i + 1}" for i in range(note_count)),
            ],
            widths,
            2,
        )
        evidence = sheet(
            "图表原件",
            "每幅图表仅展示一次。点对应条目回台账，点原格查看独立单元格。引用正文、表题与续表按原件关联。",
            [
                "编号",
                "页码",
                "原文图表",
                "对应条目",
                "说明",
                "原格 / 行",
                "表头来源",
                "图题 / 表题",
                "引用正文",
                "首段",
                "上一段",
                "下一段",
            ],
            [16, 10, 100, 19, 28, 20, 20, 38, 20, 15, 15, 15],
        )
        child_count = max(map(len, nav.children.values()), default=0)
        nested_columns = (
            ["所属父格", *(f"子表 {i + 1}" for i in range(child_count))]
            if child_count
            else []
        )
        raw = sheet(
            "原表数据",
            "点表号看原图，点条目回台账。行列从 1 开始，合并格只记左上格和跨度。M 列查看同格多项。"
            + ("N 列回父格，O 列起进入子表。" if child_count else ""),
            [
                "表号",
                "页码",
                "行",
                "列",
                "跨行",
                "跨列",
                "单元格原文",
                "位置（左、上、右、下）",
                "对应条目",
                "首读文字",
                "所属表",
                "表头行范围",
                "同格多项",
                *nested_columns,
            ],
            [14, 10, 9, 9, 10, 10, 61, 34, 19, 42, 15, 16, 17]
            + [24] * len(nested_columns),
        )
        anchors = sheet(
            "原文定位",
            "PDF 物理页，坐标为未旋转原页点数。D 列为外接框，跨行拆分正文按 K 列逐行定位。OCR 内容需回原页核对。",
            [
                "编号",
                "页码",
                "识别方式",
                "原文框",
                "原表 / 行",
                "共享表头",
                "依据标识",
                "图表原件",
                "表头来源",
                "上一段",
                "逐行原文框",
            ],
            [17, 10, 15, 34, 20, 52, 43, 22, 22, 16, 43],
        )
        warnings = list(dict.fromkeys((p, msg) for p, msg in program["warnings"]))
        review, issue_rows = nav.table_issues(warnings)
        related_tables = max((len(row[4]) for row in review if len(row) > 4), default=0)
        risks = sheet(
            "复核清单",
            "提示只用于定位核查范围，未列出的内容也需工程师验收。",
            [
                "PDF 页",
                "来源",
                "复核项目",
                "工程师备注",
                *(f"关联原表 {i + 1}" for i in range(related_tables)),
            ],
            [12, 20, 72, 38] + [18] * related_tables,
        )

        def write_row(sh, row, values, height=25):
            h = height
            for j, v in enumerate(values):
                if isinstance(v, _Link):
                    if sh.write_url(
                        row, j, f"internal:'{v.sheet}'!{v.column}{v.row}", link, v.text
                    ):
                        raise ValueError("Excel hyperlink limit reached")
                    h = max(h, 16 * _height(v.text, column_widths[sh][j]) + 9)
                    continue
                if len(str(v)) > 32767:
                    raise ValueError("Excel cell exceeds limit")
                if isinstance(v, str) and v:
                    # Explicit text also prevents Excel array formulas of the form {=...}.
                    sh.write_string(row, j, v, cells[row % 2])
                else:
                    sh.write(row, j, v, cells[row % 2])
                h = max(h, 16 * _height(v, column_widths[sh][j]) + 9)
            sh.set_row(row, min(h, 400))

        tr = ar = mr = 4
        warning_texts = set(warnings)
        script_formats = {
            name: fmt(font_script=n)
            for name, n in (("superscript", 1), ("subscript", 2))
        }

        def script_text(row, cell):
            # Current snapshots may carry several disjoint runs. Older ones only
            # have script. Invalid ranges leave the verbatim plain text in place.
            text = cell["text"]
            fragments = []
            cursor = 0
            for run in cell.get("scripts") or [cell.get("script")]:
                if not isinstance(run, dict):
                    return
                style = script_formats.get(run.get("kind"))
                start, end = run.get("start"), run.get("end")
                if (
                    not style
                    or not isinstance(start, int)
                    or not isinstance(end, int)
                    or not cursor <= start < end <= len(text)
                ):
                    return
                if start > cursor:
                    fragments.append(text[cursor:start])
                fragments.extend([style, text[start:end]])
                cursor = end
            if cursor < len(text):
                fragments.append(text[cursor:])
            if len(fragments) == 2:
                raw.write_string(row, 6, text, fragments[0])
            else:
                raw.write_rich_string(row, 6, *fragments, cells[row % 2])

        def row_trace(r):
            return ", ".join(str(round(c, 1)) for c in r)

        def table_cells(key, g, owner_key, owners):
            nonlocal tr
            bands = _header_bands(g)
            for c in g["cells"]:
                physical = c["row"] + 1
                members = owners.get(physical, [])
                owner = nav.source(members[0], members[0]) if members else ""
                all_items = ""
                if len(members) > 1:
                    all_items = _Link(
                        f"查看 {len(members)} 条",
                        "图表原件",
                        nav.detail_rows[members[0]],
                        "D",
                    )
                band = next(
                    (
                        f"{start}–{end}"
                        for start, end in bands
                        if start <= physical <= end
                    ),
                    "",
                )
                if not members and band:
                    owner = nav.image(owner_key, "共享表头")
                first_key = g.get("logical_table") or owner_key
                write_row(
                    raw,
                    tr,
                    [
                        nav.image(owner_key, key),
                        g["page"],
                        physical,
                        c["col"] + 1,
                        c["rs"],
                        c["cs"],
                        c["text"],
                        row_trace(c.get("box") or []),
                        owner,
                        c.get("source_text", c.get("first_read", "")),
                        first_key,
                        band,
                        all_items,
                        *(
                            [
                                nav.parent_cells.get(key, ""),
                                *nav.children.get(tr + 1, []),
                            ]
                            if child_count
                            else []
                        ),
                    ],
                )
                if c.get("script") or c.get("scripts"):
                    script_text(tr, c)
                tr += 1
            for j, child in enumerate(g.get("children", []), 1):
                table_cells(
                    key + "." + str(j), dict(child, page=g["page"]), owner_key, {}
                )

        # Resolve all physical rows before emitting links to a header on another page.
        for key, group in nav.groups.items():
            if key in grids:
                owners = defaultdict(list)
                for record in group:
                    if record.get("rows"):
                        start, end = record["rows"]
                        for physical in range(start, end + 1):
                            owners[physical].append(record["id"])
                table_cells(key, grids[key], key, owners)

        for key, group in nav.groups.items():
            first = group[0]
            g = grids.get(key, {})
            pg = first["page"]
            page = pdf[pg - 1]
            rect = (
                pymupdf.Rect(g.get("box") or first["box"]) * page.rotation_matrix
            ) & page.rect
            if rect.is_empty:
                rect = page.rect
            resolution = min(1.65, 2400 / max(rect.width, rect.height))
            pix = page.get_pixmap(
                clip=rect, matrix=pymupdf.Matrix(resolution, resolution), alpha=False
            )
            scale = min(680 / pix.width, 490 / pix.height, 1)
            er = nav.visual[key] - 1
            evidence.insert_image(
                er,
                2,
                "source.png",
                {
                    "image_data": BytesIO(pix.tobytes("png")),
                    "x_scale": scale,
                    "y_scale": scale,
                    "x_offset": 8,
                    "y_offset": 7,
                    "object_position": 1,
                    "description": first["id"],
                },
            )
            captions = g.get("caption_ids", [])
            incoming = list(nav.incoming[key])
            lines = max(len(group), len(captions), len(incoming))
            height = max(27, (pix.height * scale * 0.75 + 18) / lines)
            origin = g.get("logical_table") or first.get("logical_table")
            previous = g.get("previous_table") or first.get("previous_table")
            following = nav.next_table.get(key)
            for idx in range(lines):
                member = group[idx] if idx < len(group) else {}
                rid = member.get("id")
                info = member.get("kind", "")
                if member.get("row_key"):
                    info += " · " + str(member["row_key"])
                if member.get("continuation_of"):
                    parent_page = nav.items[member["continuation_of"]]["page"]
                    info += f"\n主项在第{parent_page}页"
                if g and not idx:
                    info += f"\n{g['rows']} 行 × {g['cols']} 列\n表内图 {len(g.get('embedded', []))} / 子表 {len(g.get('children', []))}"
                caption = (
                    (
                        g.get("caption")
                        or first.get("caption")
                        or first.get("table_caption", "")
                    )
                    if not idx
                    else ""
                )
                if idx < len(captions):
                    source_id = captions[idx]
                    caption = nav.source(
                        source_id,
                        nav.items.get(source_id, {}).get("text")
                        or caption
                        or source_id,
                    )
                write_row(
                    evidence,
                    er + idx,
                    [
                        key if not idx else "",
                        pg if not idx else "",
                        "",
                        nav.source(rid, rid) if rid else "",
                        info,
                        nav.cells(member.get("table"), member.get("rows")),
                        nav.header(member, grids),
                        caption,
                        nav.source(incoming[idx], incoming[idx])
                        if idx < len(incoming)
                        else "",
                        nav.image(origin, origin)
                        if not idx and origin and origin != key
                        else "",
                        nav.image(previous, previous) if not idx and previous else "",
                        nav.image(following, following)
                        if not idx and following
                        else "",
                    ],
                    height,
                )

        for r in records:
            rid = r["id"]
            parent = r.get("continuation_of")
            assessment = assessments[parent or rid]
            pg = r["page"]
            detail = r.get("review_reason")
            if not detail and not parent and assessment[0] == "待判定":
                detail = assessment[1] or "分类待判定，请核对原文。"
            if detail and rid not in issue_rows and (pg, detail) not in warning_texts:
                review.append((pg, rid, detail, ""))
            if not parent:
                if assessment[2] == "证据不足":
                    review.append(
                        (pg, rid, "证据不足 · " + (assessment[3] or "请补充依据。"), "")
                    )
                engineering = reviews.get(rid, {})
                if engineering.get("decision") in ("需修订", "待澄清"):
                    review.append(
                        (
                            pg,
                            rid,
                            "工程师决定 · " + engineering["decision"],
                            engineering.get("note", ""),
                        )
                    )
            table = r.get("table")
            g = grids.get(table, {})
            rowid = table or nav.captions.get(rid) or rid
            ref_links = []
            for label, key in nav.references[rid]:
                if isinstance(key, _Link):
                    ref_links.append(key)
                elif key:
                    ref_links.append(
                        nav.image(key, f"{label} · P{nav.groups[key][0]['page']}")
                    )
                else:
                    ref_links.append(label + " · 待定位")
                    review.append((pg, rid, f"{label} 在本版未定位，请查原件。", ""))
            ref_links += [""] * (reference_count - len(ref_links))
            notes = []
            for note in r.get("shared_notes", []):
                label = note["text"]
                if label in r.get("context", "") and note.get("rows"):
                    label = f"第{note['page']}页 · 第{note['rows'][0]}行表注"
                notes.append(nav.source(note.get("id"), label))
            primary = nav.image(rowid, r["kind"])
            if rowid not in nav.visual:
                resolved = [ref for ref in ref_links if isinstance(ref, _Link)]
                if resolved:
                    first = next(
                        (ref for ref in resolved if ref.sheet != "原文定位"),
                        resolved[0],
                    )
                    primary = first._replace(text=r["kind"])
            title_text = (
                r.get("caption") or r.get("table_caption") or g.get("caption", "")
            )
            raw_link = nav.cells(table, r.get("rows"))
            header_link = nav.header(r, grids)
            previous = r.get("previous_table") or g.get("previous_table")
            write_row(
                anchors,
                ar,
                [
                    nav.source(rid, rid),
                    pg,
                    r["method"],
                    row_trace(r["box"]),
                    raw_link,
                    r.get("context", ""),
                    "\n".join(r["refs"]),
                    nav.image(rowid, rowid) if rowid in nav.visual else "",
                    header_link,
                    nav.image(previous, previous) if previous else "",
                    "\n".join(
                        ", ".join(str(round(x, 2)) for x in part)
                        for part in text_line_boxes(r)
                    ),
                ],
            )
            pieces = nav.pieces[rid]
            role = _role(assessment[0])
            if parent:
                role = (
                    "跨页前段" if r.get("continuation_side") == "before" else "跨页续段"
                )
            for pos, part in enumerate(pieces):
                entry = reviews.get(rid, {}) if not pos and not parent else {}
                values = [
                    _Link(rid if not pos else rid + " 续", "原文定位", ar + 1),
                    pg,
                    primary,
                    " / ".join(r.get("section_path", [])) or r.get("section", ""),
                    part,
                    *([""] * 6 if pos else assessment),
                    entry.get("decision", ""),
                    entry.get("note", ""),
                    r.get("row_key", "") if not pos else "",
                    r.get("context", "") if not pos else "",
                    nav.source(parent, parent) if parent else "",
                    "续行" if pos else role,
                ]
                if not pos:
                    if rid in issue_rows and values[6]:
                        values[6] = _Link(values[6], "复核清单", issue_rows[rid])
                    values.extend(
                        [raw_link, header_link, title_text, *ref_links, *notes]
                    )
                write_row(matrix, mr, values)
                if values[5] in ("未分类", "待判定"):
                    matrix.write(mr, 5, values[5], warn)
                if values[7] and values[7] != "不适用":
                    matrix.write(
                        mr, 7, values[7], soft if values[7] == "符合" else warn
                    )
                mr += 1
            ar += 1

        # Clauses link to exact ledger rows, page numbers to the original anchor.
        # Only the first line of an extended response owns editable fields.
        first_input = 4 if classified else 3
        letter = "E" if classified else "D"
        response_row = 4
        input_ranges = []
        for entry in responses:
            detail = reviews.get(entry.key, {})
            blocks = [
                _response_parts(entry.text, 52),
                _response_parts(entry.context, 32),
            ]
            if classified:
                blocks.append(_response_parts(entry.analysis, 32 if analyzed else 14))
            for position, fields in enumerate(zip_longest(*blocks, fillvalue="")):
                label = entry.clause if not position else entry.clause + "（续）"
                write_row(
                    response,
                    response_row,
                    [
                        nav.source(entry.key, label),
                        *fields,
                        detail.get("decision", "") if not position else "",
                        detail.get("note", "") if not position else "",
                        _Link(entry.pages, "原文定位", nav.anchors[entry.key]),
                    ],
                    38,
                )
                if not position:
                    for offset, key in enumerate(("decision", "note")):
                        value = detail.get(key, "")
                        column = first_input + offset
                        if value:
                            response.write_string(response_row, column, value, editable)
                        else:
                            response.write_blank(response_row, column, None, editable)
                    if input_ranges and input_ranges[-1][1] == response_row - 1:
                        input_ranges[-1][1] = response_row
                    else:
                        input_ranges.append([response_row, response_row])
                response_row += 1
        for first, last in input_ranges:
            response.data_validation(
                first,
                first_input,
                last,
                first_input,
                {
                    "validate": "list",
                    "source": ["已核对", "需修订", "待澄清", "接受", "偏离", "不适用"],
                },
            )
        if not responses:
            response.merge_range(
                4,
                0,
                4,
                len(column_widths[response]) - 1,
                "本版暂无已判定的需求，请核对原文台账与复核清单。"
                if classified
                else "未筛出预审条款，请核对原文台账。",
                warn,
            )
            response.set_row(4, 40)
        for j, (p, origin, msg, note, *tables) in enumerate(review, 4):
            owner = nav.source(origin, origin)
            if origin == "原文捕获" and p in nav.first_on_page:
                owner = _Link(origin, "原文定位", nav.first_on_page[p])
            write_row(risks, j, [p, owner, msg, note, *(tables[0] if tables else [])])
            if note:
                risks.write_string(j, 3, note, editable)
            else:
                risks.write_blank(j, 3, None, editable)
        for sh, rows, last in [
            (response, response_row, len(column_widths[response]) - 1),
            (matrix, mr, len(widths) - 1),
            (anchors, ar, len(column_widths[anchors]) - 1),
            (raw, tr, len(column_widths[raw]) - 1),
            (risks, 4 + len(review), len(column_widths[risks]) - 1),
        ]:
            if rows > 4:
                sh.autofilter(3, 0, rows - 1, last)
        summary = [
            [
                "文件指纹",
                program["sha256"],
                "采用 SHA-256 校验原件，页码按 PDF 物理顺序。",
            ],
            ["PDF 页数", program["pages"], "原文与模型判断分开保存。"],
            [
                "原文条目",
                len(records),
                f"含标题、目录、非需求和图表。共 {len(main_items)} 个主项，跨页续段沿用主项判断。",
            ],
            [
                "物理表格",
                len(program["tables"]),
                "点击原文台账中的表格类型查看原表，原表数据可筛选。",
            ],
            [
                "复核提示",
                len(review),
                f"原文捕获提示 {len(warnings)} 条。复核清单合并同表疑点，并列出引用缺口与人工待办。",
            ],
            [
                "分类记录",
                classified,
                f"未分类 {categories['未分类']} 项，待判定 {categories['待判定']} 项。"
                + (
                    f"分类模型 {meta['model']}"
                    if meta.get("model")
                    else "本版未调用分类模型。"
                ),
            ],
            [
                "分析记录",
                analyzed,
                (
                    f"分析模型 {meta['analysis_model']}。包含证据不足的主项。"
                    if meta.get("analysis_model")
                    else "本版未做知识库分析，无符合性结论。"
                ),
            ],
            [
                "证据不足",
                counts["证据不足"],
                "不得视为已满足。分析建议仅供工程师复核。",
            ],
            [
                "工程师已填写",
                filled,
                "统计矩阵中已填的决定及矩阵外已有的复核决定。仅填写备注不计入。",
            ],
            [
                "知识库版本",
                meta.get("kb") or "本版未使用",
                "只统计本版分析所用的知识文件。模型建议须经工程师复核。",
            ],
            [
                "判为需求的主项",
                sum(n for c, n in categories.items() if _role(c) == "需求")
                if classified
                else "尚未分类",
                "需求矩阵在分类后只列需求主项。预审草稿的候选条款数不计入已判定需求。",
            ],
        ]
        for i, values in enumerate(summary, 4):
            write_row(overview, i, values)
        if response_row > 4:
            outside = filled - sum(
                bool(reviews.get(r.key, {}).get("decision")) for r in responses
            )
            overview.write_formula(
                12,
                1,
                f"=COUNTA('需求矩阵'!{letter}5:{letter}{response_row})+{outside}",
                soft,
                filled,
            )
        overview.set_column(1, 1, 35)
        shortcuts = [
            ("需求矩阵", "客户条款", "B", "工程师决定", letter),
            ("原文台账", "全部条目", "E", "原文判定、原格与引用图表", "Q"),
            ("图表原件", "对应原文条目", "D", "引用正文与跨页续表", "I"),
            ("原表数据", "单元格原文", "G", "条目、首读文字与所属表", "I"),
            ("原文定位", "原表行范围", "E", "原图、表头来源与上一段", "H"),
            ("复核清单", "复核项目", "C", "工程师备注", "D"),
        ]
        for i, (name, left, one, right, two) in enumerate(shortcuts, 15):
            write_row(
                overview,
                i,
                [
                    _Link("打开 " + name + "  →", name, 2),
                    _Link(left, name, 4, one),
                    _Link(right, name, 4, two),
                ],
                26,
            )
