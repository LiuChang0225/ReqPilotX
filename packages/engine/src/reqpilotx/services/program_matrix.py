"""Local V3 draft export. The document snapshot is the source for every sheet."""

from __future__ import annotations

import hashlib
import math
import unicodedata
from collections import Counter
from io import BytesIO

import pymupdf
import xlsxwriter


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


def write_matrix(destination, program, source, filename, decisions=None, meta=None):
    """Produce an editable matrix and exact page crops without trusting user-supplied formulas."""
    decisions = decisions or {}
    meta = meta or {}
    if hashlib.sha256(source.read_bytes()).hexdigest() != program["sha256"]:
        raise ValueError("Original changed")
    records = program["items"]
    if not set(decisions).issubset(r["id"] for r in records):
        raise ValueError("Unbound decision")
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
                "title": "ReqPilotX · 需求合规矩阵",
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

        def sheet(name, subtitle, head, widths, freeze=1):
            sh = wb.add_worksheet(name)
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
                "REQPILOTX    /    " + name + "     ·     审阅稿",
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

        overview = sheet(
            "交付概览", filename, ("检查项", "当前结果", "核对说明"), [26, 33, 70]
        )
        widths = [17, 10, 12, 32, 64, 15, 30, 15, 42, 29, 48, 20, 36, 22, 52, 22]
        matrix = sheet(
            "需求矩阵",
            "蓝色列供工程师填写。点击编号查看原页位置，点击图表或公式查看原图。表头与续行归属见 O、P 列。",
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
                "工程师决定",
                "责任人 / 措施",
                "原表行键",
                "表头与共同条件",
                "续行归属",
            ],
            widths,
            2,
        )
        evidence = sheet(
            "图表原件",
            "原始 PDF 局部渲染，保留图、表、表内附图和嵌套表的原始相对位置。",
            ["编号", "页码", "原文图表", "对应条目", "说明"],
            [16, 10, 100, 20, 32],
        )
        raw = sheet(
            "原表数据",
            "同一表号对应同一物理网格，行列从 1 开始。合并范围可回查图表原件。",
            [
                "表号",
                "页码",
                "行",
                "列",
                "跨行",
                "跨列",
                "单元格原文",
                "位置（左、上、右、下）",
            ],
            [14, 10, 9, 9, 10, 10, 61, 34],
        )
        anchors = sheet(
            "原文定位",
            "PDF 物理页，坐标为未旋转原页点数。OCR 内容需回原页核对。",
            ["编号", "页码", "识别方式", "原文框", "原表 / 行", "共享表头", "依据标识"],
            [17, 10, 15, 34, 18, 52, 43],
        )
        risks = sheet(
            "复核清单",
            "提示只用于定位核查范围，未列出的内容也需工程师验收。",
            ["PDF 页", "来源", "复核项目", "工程师备注"],
            [12, 20, 72, 38],
        )

        def write_row(sh, row, values, widths):
            h = 25
            for j, v in enumerate(values):
                if len(str(v)) > 32767:
                    raise ValueError("Excel cell exceeds limit")
                sh.write(row, j, v, cells[row % 2])
                h = max(h, 16 * _height(v, widths[j]) + 9)
            sh.set_row(row, min(h, 400))

        er = tr = ar = mr = 4
        seen = {}
        start_rows = {}

        def row_trace(r):
            return ", ".join(str(round(c, 1)) for c in r)

        def table_cells(key, g):
            nonlocal tr
            for c in g["cells"]:
                vals = [
                    key,
                    g["page"],
                    c["row"] + 1,
                    c["col"] + 1,
                    c["rs"],
                    c["cs"],
                    c["text"],
                    row_trace(c["box"] or []),
                ]
                write_row(raw, tr, vals, [14, 10, 9, 9, 10, 10, 61, 34])
                tr += 1
            for j, child in enumerate(g["children"], 1):
                table_cells(key + "." + str(j), dict(child, page=g["page"]))

        for r in records:
            rid = r["id"]
            start_rows[rid] = mr + 1
            parent = r.get("continuation_of")
            d = decisions.get(rid, {})
            pg = r["page"]
            table = r.get("table")
            rowid = table or rid
            if r["kind"] in ("图", "表", "原页", "公式") and rowid not in seen:
                g = program["tables"].get(table)
                rect = pymupdf.Rect(g["box"] if g else r["box"])
                page = pdf[pg - 1]
                rect = (rect * page.rotation_matrix) & page.rect
                if rect.is_empty:
                    rect = page.rect
                pix = page.get_pixmap(
                    clip=rect, matrix=pymupdf.Matrix(1.65, 1.65), alpha=False
                )
                scale = min(680 / pix.width, 490 / pix.height, 1)
                evidence.set_row(er, max(72, pix.height * scale * 0.75 + 18))
                evidence.write(er, 0, rowid, cells[er % 2])
                evidence.write(er, 1, pg, cells[er % 2])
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
                        "description": rid,
                    },
                )
                evidence.write_url(er, 3, f"internal:'需求矩阵'!A{mr + 1}", link, rid)
                info = r["kind"]
                if g:
                    table_cells(table, g)
                    info = f"{g['rows']} 行 × {g['cols']} 列\n表内图 {len(g['embedded'])}  /  子表 {len(g['children'])}"
                    if g.get("header_from"):
                        info += "\n沿用 " + g["header_from"] + " 表头"
                    if g["continues"]:
                        info += "\n与前页有关联"
                evidence.write(er, 4, info, cells[er % 2])
                seen[rowid] = er
                er += 1
            vals = [
                rid,
                pg,
                r["method"],
                row_trace(r["box"]),
                str(table or "")
                + (" · {}–{}".format(*tuple(r["rows"])) if table else ""),
                r.get("context", ""),
                "\n".join(r["refs"]),
            ]
            write_row(anchors, ar, vals, [17, 10, 15, 34, 18, 52, 43])
            anchors.write_url(ar, 0, f"internal:'需求矩阵'!A{mr + 1}", link, rid)
            # Preserve long content in consecutive rows, never truncate to Excel's display height.
            body = r["text"] or "见原页图像"
            pieces = []
            current = ""
            for part in body.splitlines(keepends=True):
                while len(part) > 520:
                    if current:
                        pieces.append(current)
                    current = ""
                    pieces.append(part[:520])
                    part = part[520:]
                if current and _height(current + part, 64) > 21:
                    pieces.append(current)
                    current = ""
                current += part
            if current:
                pieces.append(current)
            for pos, part in enumerate(pieces):
                values = [
                    rid if not pos else rid + " 续",
                    pg,
                    r["kind"],
                    r["section"],
                    part,
                    d.get("category", "未分类"),
                    d.get("classification", ""),
                    d.get("status", ""),
                    d.get("analysis", ""),
                    d.get("citation", ""),
                    d.get("quote", ""),
                ]
                if pos:
                    values[5:] = [""] * 6
                values.extend(
                    [
                        r.get("row_key", "") if not pos else "",
                        r.get("context", "") if not pos else "",
                        parent or "",
                    ]
                )
                write_row(matrix, mr, values, widths)
                if parent:
                    matrix.write_url(
                        mr,
                        15,
                        f"internal:'需求矩阵'!A{start_rows[parent]}",
                        link,
                        parent,
                    )
                    matrix.write(mr, 5, "见主项", soft)
                matrix.write_url(
                    mr, 0, f"internal:'原文定位'!A{ar + 1}", link, values[0]
                )
                if rowid in seen:
                    matrix.write_url(
                        mr,
                        2,
                        f"internal:'图表原件'!A{seen[rowid] + 1}",
                        link,
                        r["kind"],
                    )
                if values[7]:
                    matrix.write(
                        mr, 7, values[7], soft if values[7] == "符合" else warn
                    )
                for col in (11, 12):
                    if not parent and not pos:
                        matrix.write_blank(mr, col, None, editable)
                mr += 1
            ar += 1
        if mr > 4:
            matrix.data_validation(
                4,
                11,
                mr - 1,
                11,
                {"validate": "list", "source": ["接受", "偏离", "待澄清", "不适用"]},
            )
        for j, (p, msg) in enumerate(program["warnings"], 4):
            write_row(risks, j, [p, "原文捕获", msg], [12, 20, 72])
            risks.write_blank(j, 3, None, editable)
        for sh, rows, last in [
            (matrix, mr, 15),
            (anchors, ar, 6),
            (raw, tr, 7),
            (risks, 4 + len(program["warnings"]), 3),
        ]:
            if rows > 4:
                sh.autofilter(3, 0, rows - 1, last)
        counts = Counter(x.get("status") for x in decisions.values())
        summary = [
            [
                "文件指纹",
                program["sha256"],
                "采用 SHA-256 校验原件，页码按 PDF 物理顺序。",
            ],
            ["PDF 页数", program["pages"], "原文与模型判断分开保存。"],
            ["原文条目", len(records), "含标题、目录、非需求和图表，续行不重复计数。"],
            [
                "物理表格",
                len(program["tables"]),
                "点击需求矩阵中的表格类型查看原表，原表数据可筛选。",
            ],
            [
                "复核提示",
                len(program["warnings"]),
                "包括 OCR、图形定位及结构疑点。提示数不代表错误数。",
            ],
            ["分类记录", len(decisions), meta.get("model") or "尚未调用分类模型。"],
            [
                "已分析",
                sum(n for k, n in counts.items() if k),
                meta.get("analysis_model") or "无已验证的分析结果。",
            ],
            [
                "证据不足",
                counts["证据不足"],
                "不得视为已满足。分析建议仅供工程师复核。",
            ],
            ["工程师已填写", None, "统计已填写决定的行数，适用于当前工作簿。"],
            [
                "知识库版本",
                meta.get("kb") or "未加载",
                "对应本次任务冻结的知识文件集合。",
            ],
        ]
        for i, values in enumerate(summary, 4):
            write_row(overview, i, values, [26, 33, 70])
        if mr > 4:
            overview.write_formula(12, 1, f"=COUNTA('需求矩阵'!L5:L{mr})", soft, 0)
        overview.set_column(1, 1, 35)
        for i, name in enumerate(
            ["需求矩阵", "图表原件", "原表数据", "原文定位", "复核清单"], 15
        ):
            overview.set_row(i, 26)
            overview.write_url(
                i, 0, f"internal:'{name}'!A1", link, "打开 " + name + "  →"
            )
