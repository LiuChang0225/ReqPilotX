"""Derive review units from table roles, while retaining the physical grid."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

from .program_layout import union
from .program_protocol import protocol_records, flag_continuation_conflicts
from .program_bands import section_rows, split_form
from .program_seams import bind_fragments, propagate_cell_reviews

SERIAL = re.compile(
    r"(?:序号|编号|序|试验编号|条款编号|测试编号|no|seq|id|testno|serialnumber|序号(?:no|sn|serialnumber))"
)
CODE = re.compile(
    r"(?:[A-Za-z]{0,5}\d+(?:[.\-]\d+)*[a-zA-Z]?[.、]?)(?:\((?:可选|选装|optional)\))?",
    re.IGNORECASE,
)
NOTE = re.compile(r"^(?:注[：:0-9]|备注[:：]|注note|note[:：])", re.IGNORECASE)
TOTAL = re.compile(
    r"^(?:上述|以上).{0,24}(?:之和|总和|总量|合计)|^sumof", re.IGNORECASE
)
BLOCK = re.compile(
    r"零部件号|零件号|物料清单|partnumber|\bbom\b|物料编码|图纸版本|件号|测试分组|法规及指令号|官方网站",
    re.IGNORECASE,
)


def norm(s):
    return re.sub(r"[\s/_.-]", "", unicodedata.normalize("NFKC", s)).lower()


def compact(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def header(cells):
    """Recognize a *column role*, never infer a new heading from rising numbers."""
    labels = {c["col"]: norm(c["text"]) for c in cells if c["text"]}
    if len(labels) < 2:
        return None
    first = labels.get(0, "")
    line = "|".join(labels.values())
    if CODE.fullmatch(compact(next((c["text"] for c in cells if c["col"] == 0), ""))):
        return None
    if first == "章节" and "试验项目" in line and "试验分组" in line:
        return ("index", 0)
    if not first and labels.get(1) == "项目" and len(labels) >= 2:
        return ("index", 0)
    if (
        (
            BLOCK.search(line)
            and (
                SERIAL.fullmatch(first)
                or "物料清单" in line
                or "测试分组" in line
                or "bom" in line
            )
        )
        or ("层级" in line and "数量" in line)
        or ("版本" in line and "重量" in line and "名称" in line)
    ):
        return ("keep", 0)
    if (
        first in ("hex", "位序号", "bit", "byte", "coding", "等级grade", "value")
        and "requiredaction" not in line
    ):
        return ("keep", 0)
    if first in (
        "参数",
        "parameter",
        "parameters",
        "参数parameter",
        "电压范围名称",
    ) and re.search(
        "标称|典型|最小|最大|容差|单位|符号|performance|minimum|maximum|tolerance|供电电压",
        line,
    ):
        return ("parameter", 0)
    if first in (
        "项目item",
        "项目",
        "item",
        "试验项目",
        "测试项目",
        "testitem",
    ) and re.search("频率|frequency|判据", line):
        return ("criterion", 0)
    if first in ("信号名称", "signalname") and re.search(
        "信号值|发送|接收|sender", line
    ):
        return ("signal", 0)
    if first in ("管脚", "管脚名", "pin#", "pinnumber", "pinnr", "pin") and re.search(
        "功能|强制|voltage|额定电流|current|signaldesc|signaltype", line
    ):
        return ("pin", 0)
    if first == "value" and "requiredaction" in line:
        return ("action", 0)
    if "物质种类" in line and "管控对象" in line and "限值" in line:
        return ("substance", 1)
    if (
        "安装位置" in line
        and "工作温度范围" in line
        and "存储温度范围" in line
        and not first
    ):
        return ("condition", 0)
    if "防水等级" in first and "试验方法" in line:
        return ("grade", 0)
    if "类型" in first and "方法代码" in line and "持续时间" in line:
        return ("reagent", 0)
    for col in (0, 1):
        label = labels.get(col, "")
        if SERIAL.fullmatch(label) and (col == 0 or first.startswith("分组")):
            return ("index", col)
    if first in ("item", "项目", "测试项目", "试验名称", "试验项目") and any(
        term in line for term in ("说明", "标准", "描述", "试验方法", "测试条件")
    ):
        return ("index", 0)
    return None


def right_key(mode, value):
    v = compact(value)
    if not v or NOTE.match(v):
        return False
    if mode in ("condition", "index", "grade"):
        return bool(
            CODE.fullmatch(v) or (mode == "index" and re.match(r"^测试[前后]", v))
        )
    if mode == "substance":
        return bool(re.match(r"^\d+\.\d+", v))
    if mode == "reagent":
        return bool(re.match(r"^\d+\)", v))
    if mode == "action":
        return bool(re.match(r"^0x[0-9a-fA-F]+", v))
    return True


def aligned(a, b):
    if a["cols"] != b["cols"] or b["page"] != a["page"] + 1:
        return False

    def starts(g):
        x, _, end, _ = g.get("display_box", g["box"])
        out = defaultdict(list)
        for c in g["cells"]:
            if c.get("box"):
                out[c["col"]].append(
                    (c.get("display_box", c["box"])[0] - x) / max(end - x, 1)
                )
        return {k: sorted(v)[len(v) // 2] for k, v in out.items()}

    aa, bb = starts(a), starts(b)
    common = aa.keys() & bb.keys()
    # Column zero starts at the left border in both coordinate systems.
    # It is not evidence of any matching internal separator.
    return any(j > 0 for j in common) and all(
        abs(aa[j] - bb[j]) <= 0.035 for j in common
    )


def _carry(g, grids, rows):
    linked = [
        (k, p)
        for k, p in grids.items()
        if g.get("continues")
        and p["ref"] == g["continues"]
        and p["page"] == g["page"] - 1
    ]
    if len(linked) == 1:
        k, prior = linked[0]
        if aligned(prior, g):
            return k, prior
        return None, None
    # Some signal catalogues repeat the exact column layout but omit the
    # continuation label. Require both a page boundary and data-role evidence.
    if not g.get("continues") and grids and g["box"][1] < 120:
        k = next(reversed(grids))
        prior = grids[k]
        if (
            prior.get("schema", {}).get("mode") == "signal"
            and prior["box"][3] > 620
            and aligned(prior, g)
            and sum(
                any(
                    c["col"] == 1
                    and re.match("CAN|LIN|FlexRay|Ethernet", c["text"], re.IGNORECASE)
                    for c in row
                )
                for row in rows
            )
            >= 2
        ):
            return k, prior
    return None, None


def _matrix_context(g, rows):
    """Retain the axes of whole matrices, including nested column headings."""
    if not rows or not rows[0]:
        return ""
    tolerance = {"误差", "容差", "tolerance", "误差tolerance", "容差tolerance"}
    if not any(c["cs"] > 1 for c in rows[0]):
        if len(rows[0]) >= 2 and any(norm(c["text"]) in tolerance for c in rows[0]):
            g["header_rows"] = [1, 1]
        return ""
    depth = max(c["rs"] for c in rows[0])
    if depth > len(rows):
        return ""
    g["header_rows"] = [1, depth]
    spans = []
    for c in g["cells"]:
        if not c["text"] or c["rs"] == c["cs"] == 1:
            continue
        i, j = c["row"] + 1, c["col"] + 1
        row = f"第{i}行" if c["rs"] == 1 else f"第{i}至{i + c['rs'] - 1}行"
        col = f"第{j}列" if c["cs"] == 1 else f"第{j}至{j + c['cs'] - 1}列"
        spans.append(f"{row}{col}共用原格 {c['text']}")
    return "\n".join(spans)


def _headers(rows):
    """A printed subheading within a merged record cannot reset the outer columns."""
    locked_until = 0
    result = []
    for i, row in enumerate(rows):
        if i >= locked_until and (role := header(row)):
            result.append((i, role))
        for c in row:
            if c["col"] == 0 and c["rs"] > 1 and right_key("index", c["text"]):
                locked_until = max(locked_until, i + c["rs"])
    return result


def table_records(g, key, grids, warnings, *, page=None):
    """Separate form sections only at a full-width, physically bounded break."""
    rows = [[] for _ in range(g["rows"])]
    for cell in sorted(g["cells"], key=lambda c: (c["row"], c["col"])):
        rows[cell["row"]].append(cell)
    heads = _headers(rows)
    bands = section_rows(g, rows, heads)
    if bands and (
        heads
        or (len(bands) < len(rows) and (0 in bands or (grids and min(bands) >= 2)))
    ):
        return split_form(g, key, grids, warnings, rows, bands, page, _records)
    return _records(g, key, grids, warnings)


def _records(g, key, grids, warnings, *, carry=None, offset=0):
    """Generate ordered physical rows with explicit header, owner and fragment links."""
    rows = [[] for _ in range(g["rows"])]
    for c in sorted(g["cells"], key=lambda c: (c["row"], c["col"])):
        rows[c["row"]].append(c)
    texts = [
        " | ".join(c["text"].replace("\n", " ") for c in row if c["text"])
        for row in rows
    ]

    def text(a, b):
        return "\n".join(filter(None, texts[a:b]))

    def emit(a, b, ctx="", **more):
        box = union(c["box"] for row in rows[a:b] for c in row if c.get("box"))
        return dict(
            kind="表",
            table=key,
            text=text(a, b),
            box=box if box[2] > box[0] and box[3] > box[1] else g["box"],
            context=ctx,
            rows=[a + 1, b],
            refs=[g["ref"]],
            **more,
        )

    pg = g["page"]

    def warn(msg):
        tip = [pg, f"{key} · {msg}"]
        if tip not in warnings:
            warnings.append(tip)

    def unresolved(a, b, reason, ctx="", **more):
        warn(reason)
        return emit(
            a,
            b,
            "\n".join(filter(None, [ctx, reason])),
            pending_binding=True,
            binding_issue=reason,
            **more,
        )

    if not carry and not offset:
        protocol = protocol_records(g, key, rows, emit, warn)
        if protocol is not None:
            return protocol
    prev_key, prev = carry or _carry(g, grids, rows)
    prior = prev.get("schema") if prev else None
    heads = _headers(rows)
    # Disconnected blocks with no reliable heading stay a single review unit.
    if not heads and not prior:
        if (
            g.get("continues")
            and not prev
            and any(
                p.get("schema") and p["ref"] == g["continues"] for p in grids.values()
            )
        ):
            return (
                [unresolved(0, len(rows), "续表列布局改变，未沿用前页表头")]
                if any(texts)
                else []
            )
        # A common requirement spanning several condition columns has a
        # single matrix of parameters. Subscript digits are not row numbers.
        matrix_context = _matrix_context(g, rows)
        if matrix_context and any(
            c["cs"] > 1
            and re.search(r"要求|requirement|规格|specification", c["text"], re.I)
            for c in rows[0]
        ):
            return [emit(0, len(rows), matrix_context, table_role="matrix")]
        if (
            len(rows) >= 5
            and sum(bool(r) for r in texts) >= 4
            and sum(
                bool(c["text"]) and bool(CODE.fullmatch(compact(c["text"])))
                for c in g["cells"]
                if c["col"] == 0
            )
            >= 3
        ):
            warn("存在多个编号，未确认列含义，保留整表")
        if matrix_context:
            return [emit(0, len(rows), matrix_context, table_role="matrix")]
        return [emit(0, len(rows))] if any(texts) else []
    out = []
    if (
        heads
        and heads[0][0] > 0
        and (
            prior
            or sum(
                bool(
                    row
                    and row[0]["col"] == 0
                    and CODE.fullmatch(compact(row[0]["text"]))
                )
                for row in rows[: heads[0][0]]
            )
            >= 2
        )
    ):
        if not prior:
            h = heads[0][0]
            if text(0, h):
                out.append(unresolved(0, h, "中途重印表头，上段缺少已验证的列定义"))
        else:
            heads.insert(0, (-1, None))
    if not heads:
        heads = [(-1, None)]
    # A ruled note spanning the full table is not a value in the final key.
    # Keep its own physical anchor. Its earlier pages are linked after IDs exist.
    body_end = len(rows)
    while body_end > 0:
        row = [c for c in rows[body_end - 1] if c["text"]]
        if not (
            len(row) == 1
            and row[0]["cs"] == g["cols"]
            and NOTE.match(compact(row[0]["text"]))
        ):
            break
        body_end -= 1
    for pos, (idx, role) in enumerate(heads):
        end = heads[pos + 1][0] if pos + 1 < len(heads) else body_end
        start = 0 if pos == 0 and not out else max(0, idx)
        inherited = idx < 0
        g.pop("schema", None)
        if inherited:
            mode, col = prior["mode"], prior["col"]
            owner = prior["origin"]
            context = prior["context"]
            data = 0
        else:
            mode, col = role
            owner = key
            data = idx + 1
            if mode == "keep" or re.search(
                r"物料清单|\bBOM\b", text(start, idx + 1), re.IGNORECASE
            ):
                if text(start, end):
                    out.append(emit(start, end))
                continue
            while (
                data < end
                and not any(c["col"] == col and c["text"] for c in rows[data])
                and data <= idx + 2
                and any(c.get("rs", 1) > data - idx for c in rows[idx])
            ):
                data += 1
            context = text(start, data)
            if pos == 0:
                g["header_rows"] = [idx + 1, data]

        def value(i, col=col):
            return next((c["text"].strip() for c in rows[i] if c["col"] == col), "")

        def group(i):
            nonempty = [c for c in rows[i] if c["text"]]
            return (
                len(nonempty) == 1
                and nonempty[0]["cs"] > 1
                and nonempty[0]["cs"] >= g["cols"] - 1
                and not NOTE.match(compact(texts[i]))
                and not CODE.fullmatch(compact(texts[i]))
            )

        keys = [
            i
            for i in range(data, end)
            if right_key(mode, value(i))
            and not group(i)
            and (mode == "index" or sum(bool(c["text"]) for c in rows[i]) >= 2)
        ]
        # A split label and a new parameter with only a note can look
        # identical. Isolate it for review instead of joining the names.
        divided_name = (
            inherited
            and mode == "parameter"
            and not prior.get("open_tail")
            and prev.get("last_record")
            and len(keys) > 1
            and keys[0] == 0
            and g["cols"] >= 4
            and {c["col"] for c in rows[0] if c["text"]} == {0, g["cols"] - 1}
            and texts[0].endswith(("。", "."))
        )
        if divided_name:
            keys = keys[1:]
        if inherited and keys and mode == "index" and prior.get("last"):
            old, new = compact(prior["last"]), compact(value(keys[0]))
            if old.isdigit() and new.isdigit() and int(new) <= int(old):
                out.append(unresolved(start, end, "首列编号重启，未自动沿用旧表头"))
                continue
        schema = {"mode": mode, "col": col, "origin": owner, "context": context}
        if not keys:
            if not inherited and data == end:
                g["schema"] = schema
            if text(start, end):
                if inherited:
                    out.append(
                        unresolved(
                            start,
                            end,
                            "无可确认的主键，须检查前页归属",
                            context,
                            header_from=owner,
                        )
                    )
                else:
                    out.append(emit(start, end))
            continue
        g["schema"] = schema
        if inherited:
            g["header_from"] = owner
            g["previous_table"] = prev_key
        first = keys[0]
        prefix = text(data, first)
        repeated = prior and pos == 0 and not inherited and prior["context"] == context
        if (
            prefix
            and (inherited or repeated)
            and not all(
                group(n) or NOTE.match(compact(texts[n]))
                for n in range(data, first)
                if texts[n]
            )
        ):
            previous = (
                prev.get("last_record")
                if inherited and not prior.get("open_tail")
                else None
            )
            # An empty index alone cannot prove that a different subject and
            # its condition belong to the last record on the previous page.
            columns = {c["col"] for row in rows[data:first] for c in row if c["text"]}
            single_column = (
                len(columns) == 1
                and col not in columns
                and not any(
                    NOTE.match(compact(t)) or TOTAL.match(compact(t))
                    for t in texts[data:first]
                )
            )
            if previous and single_column:
                out.append(
                    emit(
                        data,
                        first,
                        context + "\n承接前页条目 " + previous,
                        continuation_of=previous,
                        header_from=owner,
                    )
                )
            else:
                out.append(
                    unresolved(
                        data, first, "页首残行归属待核对", context, header_from=owner
                    )
                )
        elif prefix:
            context = "\n".join(filter(None, [context, prefix]))
        last = prior.get("last", "") if inherited else ""
        shared = [
            texts[i]
            for i in range(data, end)
            if NOTE.match(compact(texts[i]))
            and len([c for c in rows[i] if c["text"]]) == 1
        ]
        # A total across several substances is a distinct limit. Its source
        # remains one record, with a reference in each participating row.
        total = next(
            (
                j
                for j in range(keys[-1] + 1, end)
                if sum(bool(c["text"]) for c in rows[j]) == 1
                and TOTAL.match(compact(texts[j]))
            ),
            end,
        )
        if total < end:
            total_cell = next(c for c in rows[total] if c["text"])
            last_col = total_cell["col"] + total_cell["cs"]
            scope = f"合计限值原格覆盖第{total_cell['col'] + 1}至{last_col}列，按所指对象合并判定。"
            shared.append(scope + texts[total])
        for i, stop in zip(keys, keys[1:] + [total]):
            heading = value(i)
            if (
                mode == "index"
                and (old := compact(last)).isdigit()
                and (new := compact(heading)).isdigit()
                and int(new) != int(old) + 1
            ):
                warn(f"原编号 {old} → {new}，按原文保留")
            last = heading
            group_start = stop
            while group_start > i + 1 and group(group_start - 1) and stop < total:
                group_start -= 1
            trail = group_start
            if mode == "index":
                anchor = next(c for c in rows[i] if c["col"] == col)
                boundary = i + anchor["rs"]
                # A visibly ended merged number also bounds intermediate
                # rows, including bands before the next key or a separate sum.
                for j in range(boundary, group_start):
                    if (
                        anchor["rs"] > 1
                        and not value(j)
                        and sum(bool(c["text"]) for c in rows[j]) >= 2
                    ) or (
                        group(j)
                        and re.match(r"^\d+(?:\.\d+)*[)）、]", compact(texts[j]))
                    ):
                        trail = j
                        break
            related = [
                f"共享第{c['col'] + 1}列（第{offset + c['row'] + 1}至{offset + c['row'] + c['rs']}行） "
                + c["text"]
                for c in g["cells"]
                if c["text"]
                and data <= c["row"] < trail
                and i < c["row"] + c["rs"]
                and c["rs"] > 1
            ]
            extra = [v for v in shared if v not in texts[i:trail]]
            ctx = "\n".join(filter(None, [context, *related, *extra]))
            item = emit(i, trail, ctx, row_key=heading, header_from=owner)
            if mode == "index" and any(header(row) for row in rows[i + 1 : trail]):
                issue = f"第{offset + i + 1}至{offset + trail}行含组内表头，请核对组内各指标的适用范围"
                item["review_reason"] = issue
                warn(issue)
            shared_text = ctx.removeprefix(schema["context"]).strip()
            if shared_text:
                item["shared_context"] = shared_text
            if inherited:
                item["refs"].append(grids[owner]["ref"])
            out.append(item)
            if trail < group_start:
                out.append(
                    unresolved(
                        trail,
                        group_start,
                        "超出编号单元格范围，归属待核对",
                        context,
                        header_from=owner,
                    )
                )
                if stop == total:
                    schema["open_tail"] = True
            if group_start < stop:
                context = "\n".join(
                    filter(None, [schema["context"], text(group_start, stop)])
                )
        if total < end:
            out.append(
                emit(
                    total,
                    end,
                    context + "\n" + scope,
                    header_from=owner,
                )
            )
            # Any following fragment would touch the sum, not the last key.
            schema["open_tail"] = True
        schema["last"] = last
        schema["context"] = context
    for i in range(body_end, len(rows)):
        note = emit(i, i + 1, table_role="note")
        note["kind"] = "表注"
        note["text"] = next(c["text"] for c in rows[i] if c["text"])
        out.append(note)
        if "schema" in g:
            g["schema"]["open_tail"] = True
    return out


_CAPTION = re.compile(r"^(?:表|Table)\s*([A-Z]?[.．]?\d+(?:[.．-]\d+)*)", re.I)
_REFERENCE = re.compile(r"(?:表|Table)([A-Z]?[.]?\d+(?:[.-]\d+)*)", re.I)


def _caption_number(item):
    if item.get("caption_number"):
        return compact(str(item["caption_number"]))
    match = _CAPTION.match(item["text"])
    return compact(match[1]) if match else ""


def _bind_caption(items, start, grid):
    """Only adjacent caption anchors may describe this physical grid."""
    captions = []
    for i in range(start - 1, max(-1, start - 4), -1):
        item = items[i]
        if item["kind"] != "表题":
            break
        number = _caption_number(item)
        if not number or captions and number != _caption_number(captions[-1]):
            break
        if item["page"] == grid["page"]:
            if (
                not -3
                <= grid.get("display_box", grid["box"])[1]
                - item.get("display_box", item["box"])[3]
                <= 65
            ):
                break
        elif not (
            item["page"] == grid["page"] - 1
            and grid.get("continues")
            and re.search(r"续|continued", item["text"], re.I)
        ):
            break
        captions.append(item)
    if captions:
        captions.reverse()
        grid["caption"] = "\n".join(c["text"] for c in captions)
        grid["caption_ids"] = [c["id"] for c in captions]
        grid["caption_number"] = _caption_number(captions[0])


def _heading(grid):
    if not grid.get("header_rows"):
        return {}
    start, end = grid["header_rows"]
    return {
        (c["row"] + 1 - start, c["col"], c["rs"], c["cs"]): compact(c["text"])
        for c in grid["cells"]
        if start <= c["row"] + 1 <= end
    }


def _header_issue(a, b, prior_page, page):
    """Report competing references without deciding which edition to use."""
    for pos, text in a.items():
        other = b.get(pos, "")
        if text == other or not _REFERENCE.search(text) or not _REFERENCE.search(other):
            continue
        if _REFERENCE.sub("#", text) == _REFERENCE.sub("#", other):
            one = "/".join(dict.fromkeys(_REFERENCE.findall(text)))
            two = "/".join(dict.fromkeys(_REFERENCE.findall(other)))
            if one != two:
                return (
                    f"续表第{pos[1] + 1}列表头引用不一致，第{prior_page}页为表{one}，"
                    f"第{page}页为表{two}，请核对适用依据。"
                )
    return ""


def _reject_header(key, g, members, warnings):
    """Revoke an inferred continuation contradicted by the printed caption."""
    reason = "原表题与前页不一致，未采用前页表头或条目，请核对行列归属。"
    g.pop("previous_table", None)
    g.pop("header_from", None)
    if g.get("schema", {}).get("origin") != key:
        g.pop("schema", None)
    for row in members:
        if row.get("header_from", key) == key and not row.get("continuation_of"):
            continue
        row.pop("continuation_of", None)
        row.pop("header_from", None)
        row.pop("shared_context", None)
        row.update(pending_binding=True, context=reason, refs=[g["ref"]])
    warnings.append([g["page"], f"{key} · {reason}"])


def bind_table_context(items, grids, warnings):
    """Link physical segments only with source, layout and caption evidence."""
    members = defaultdict(list)
    for i, r in enumerate(items):
        key = r.get("table")
        if key in grids:
            if not members[key]:
                _bind_caption(items, i, grids[key])
            members[key].append(r)

    families = defaultdict(list)
    sources = defaultdict(list)
    disputes = {}
    for key, g in grids.items():
        root = key
        # SourceIR may share one reference across split physical grids.
        # Avoid using any prior when the predecessor is ambiguous.
        linked = sources.get((g["page"] - 1, g.get("continues")), [])
        prev = linked[0] if len(linked) == 1 else g.get("previous_table")
        sources[g["page"], g["ref"]].append(key)
        if (
            prev
            and aligned(grids[prev], g)
            and not g.get("header_bands")
            and not (grids[prev].get("header_bands") and g.get("header_rows"))
        ):
            prior = grids[prev]
            origin = prior["logical_table"]
            old = grids[origin].get("caption_number")
            new = g.get("caption_number")
            repeated = _heading(g)
            original = _heading(grids[origin])
            last = compact(prior.get("schema", {}).get("last", ""))
            first = next(
                (compact(r["row_key"]) for r in members[key] if r.get("row_key")), ""
            )
            reset = last.isdecimal() and first.isdecimal() and int(first) <= int(last)
            rejected = old and new and old != new
            if rejected and g.get("previous_table"):
                _reject_header(key, g, members[key], warnings)
            elif not rejected and not (reset and not (old and new)):
                root = origin
                g["previous_table"] = prev
                if repeated and repeated == original:
                    g["header_from"] = root
                    for row in members[key]:
                        if row.get("row_key") and row.get("header_from") == key:
                            row["header_from"] = root
                            if grids[root]["ref"] not in row["refs"]:
                                row["refs"].append(grids[root]["ref"])
                elif repeated and original:
                    issue = _header_issue(
                        original, repeated, grids[root]["page"], g["page"]
                    )
                    if issue:
                        disputes[root] = issue
                        warnings.append([g["page"], f"{key} · {issue}"])
        g["logical_table"] = root
        families[root].append(key)
        for row in members[key]:
            row["logical_table"] = root
            if caption := grids[root].get("caption") or g.get("caption"):
                row["table_caption"] = caption
            if g.get("previous_table"):
                row["previous_table"] = g["previous_table"]

    flag_continuation_conflicts(grids, members, warnings)
    bind_fragments(items, grids, warnings)
    for root, keys in families.items():
        rows = [r for key in keys for r in members[key] if r.get("row_key")]
        notes = [
            r for key in keys for r in members[key] if r.get("table_role") == "note"
        ]
        shared = [
            {name: r[name] for name in ("id", "text", "page", "rows", "table")}
            for r in notes
        ]
        for note in notes:
            tag = note.get("condition_tag")
            note["shared_with"] = [
                row["id"]
                for row in rows
                if not tag or tag in row.get("condition_flags", [])
            ]
        for key in keys:
            if shared:
                grids[key]["shared_notes"] = shared
        for row in rows:
            active = [n for n in notes if row["id"] in n["shared_with"]]
            if active:
                row["shared_notes"] = [
                    n for n in shared if any(t["id"] == n["id"] for t in active)
                ]
                scope = [
                    f"第{n['page']}页第{n['rows'][0]}行表注（按原注适用范围） {n['text']}"
                    for n in active
                ]
                row["context"] = "\n".join(filter(None, [row.get("context"), *scope]))
            if root in disputes:
                row["review_reason"] = "\n".join(
                    filter(None, [row.get("review_reason"), disputes[root]])
                )

    propagate_cell_reviews(items, grids, warnings)
