"""Derive review units from table roles, while retaining the physical grid."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

from .program_layout import union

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
        x, _, end, _ = g["box"]
        out = defaultdict(list)
        for c in g["cells"]:
            if c.get("box"):
                out[c["col"]].append((c["box"][0] - x) / max(end - x, 1))
        return {k: sorted(v)[len(v) // 2] for k, v in out.items()}

    aa, bb = starts(a), starts(b)
    common = aa.keys() & bb.keys()
    return bool(common) and all(abs(aa[j] - bb[j]) <= 0.035 for j in common)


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


def table_records(g, key, grids, warnings):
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

    prev_key, prev = _carry(g, grids, rows)
    prior = prev.get("schema") if prev else None
    heads = [(i, h) for i, row in enumerate(rows) if (h := header(row))]
    # Disconnected blocks with no reliable heading stay a single review unit.
    if not heads and not prior:
        if (
            g.get("continues")
            and not prev
            and any(
                p.get("schema") and p["ref"] == g["continues"] for p in grids.values()
            )
        ):
            warn("续表列布局改变，未沿用前页表头")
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
                out.append(emit(0, h))
                warn("中途重印表头，上段缺少已验证的列定义")
        else:
            heads.insert(0, (-1, None))
    if not heads:
        heads = [(-1, None)]
    for pos, (idx, role) in enumerate(heads):
        end = heads[pos + 1][0] if pos + 1 < len(heads) else len(rows)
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

        def value(i, col=col):
            return next((c["text"].strip() for c in rows[i] if c["col"] == col), "")

        def group(i):
            nonempty = [c for c in rows[i] if c["text"]]
            return (
                len(nonempty) == 1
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
        # A split row can contain the tail of its label and the final note
        # while all value columns between them are empty on the new page.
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
                warn("首列编号重启，未自动沿用旧表头")
                out.append(emit(start, end))
                continue
        schema = {"mode": mode, "col": col, "origin": owner, "context": context}
        if not keys:
            if not inherited and data == end:
                g["schema"] = schema
            if text(start, end):
                out.append(emit(start, end, context if inherited else ""))
                if inherited:
                    warn("无可确认的主键，须检查前页归属")
            continue
        g["schema"] = schema
        if inherited:
            g["header_from"] = owner
            g["previous_table"] = prev_key
        first = keys[0]
        prefix = text(data, first)
        if prefix and inherited and not any(group(n) for n in range(data, first)):
            previous = None if prior.get("open_tail") else prev.get("last_record")
            if previous and (
                divided_name or not any(value(i) for i in range(data, first))
            ):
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
                out.append(emit(data, first, context, header_from=owner))
                warn("页首残行归属待核对")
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
        tail = total
        if mode == "index" and total == end:
            anchor = next(c for c in rows[keys[-1]] if c["col"] == col)
            boundary = keys[-1] + anchor["rs"]
            if (
                anchor["rs"] > 1
                and boundary < end
                and not value(boundary)
                and sum(bool(c["text"]) for c in rows[boundary]) >= 2
            ):
                # The previous number's merged cell has visibly ended. A
                # separate blank band cannot safely inherit its decision.
                tail = boundary
            elif boundary < end:
                tail = next(
                    (
                        j
                        for j in range(boundary, end)
                        if group(j)
                        and re.match(r"^\d+(?:\.\d+)*[)）、]", compact(texts[j]))
                    ),
                    end,
                )
        for i, stop in zip(keys, keys[1:] + [tail]):
            heading = value(i)
            if (
                mode == "index"
                and (old := compact(last)).isdigit()
                and (new := compact(heading)).isdigit()
                and int(new) != int(old) + 1
            ):
                warn(f"原编号 {old} → {new}，按原文保留")
            last = heading
            trail = stop
            while trail > i + 1 and group(trail - 1) and stop < tail:
                trail -= 1
            related = [
                f"共享第{c['col'] + 1}列（第{c['row'] + 1}至{c['row'] + c['rs']}行） "
                + c["text"]
                for c in g["cells"]
                if c["text"]
                and data <= c["row"] <= i < c["row"] + c["rs"]
                and c["rs"] > 1
                and (i > c["row"] or c["row"] + c["rs"] > stop)
            ]
            extra = [v for v in shared if v not in texts[i:trail]]
            ctx = "\n".join(filter(None, [context, *related, *extra]))
            item = emit(i, trail, ctx, row_key=heading, header_from=owner)
            if inherited:
                item["refs"].append(grids[owner]["ref"])
            out.append(item)
            if trail < stop:
                context = "\n".join(
                    filter(None, [schema["context"], text(trail, stop)])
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
        elif tail < end:
            warn("末段超出编号单元格范围，归属待核对")
            out.append(
                emit(
                    tail,
                    end,
                    context + "\n归属待核对，未并入相邻编号。",
                    pending_binding=True,
                    header_from=owner,
                )
            )
            schema["open_tail"] = True
        schema["last"] = last
        schema["context"] = context
    return out
