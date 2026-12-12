"""Split a protocol table only when the columns and complete row roles agree."""

import re
import unicodedata


def _word(t):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", t)).lower()


def _layout(rows):
    first, second = ([_word(c["text"]) for c in r] for r in rows[:2])
    if first == ["参数", "增强型诊断"] and second == ["超时值", "性能要求"]:
        return "timer", 2, 3
    if first in (
        ["参数", "描述", "推荐值", "超时"],
        ["参数", "描述", "推荐值", "超时值"],
    ):
        return "timer", 1, 4
    if first == ["诊断服务列表", "禁止肯定响应"] and second == ["sid(hex)", "服务名称"]:
        return "service", 2, 3
    if first in (["hex", "cvt", "errortext"], ["nrc(hex)", "errortext"]):
        return "response", 1, len(first)
    if (
        len(first) == 4
        and first[0].endswith(("状态", "state"))
        and first[1] in ("tx", "tx(发送)", "发送")
        and first[2] in ("rx", "rx(接收)", "接收")
        and first[3] in ("描述", "description")
    ):
        return "state", 1, 4
    return None


def _valid(kind, values):
    key = values[0]
    if kind == "timer":
        return re.fullmatch(r"[a-zA-Z][\w.-]*", key, re.ASCII) and any(
            re.search(r"\d|[<>≤≥]", s) for s in values[1:]
        )
    if kind == "state":
        options = {"禁止", "使能", "禁止/使能", "使能/禁止", "disabled", "enabled"}
        return all(_word(x) in options for x in values[1:3]) and values[3]
    if not re.fullmatch(r"[a-fA-F0-9]{2}(?:/[a-fA-F0-9]{2})*", key):
        return False
    if kind == "service":
        return values[1] and values[2] in ("Y", "N")
    return values[-1] and (
        len(values) == 2 or re.fullmatch(r"(?:M|U|C\d*)(?:/U)?", values[1])
    )


def protocol_records(g, key, rows, emit, warn):
    if len(rows) < 3 or g.get("continues"):
        return None
    layout = _layout(rows)
    if not layout:
        return None
    kind, start, cols = layout
    if (
        g["cols"] != cols
        or len(rows) < start + 2
        or any(c["rs"] + c["row"] > start for row in rows[:start] for c in row)
    ):
        return None
    data = []
    seen = set()
    notes = []
    for n, row in enumerate(rows[start:], start):
        values = [c["text"].strip() for c in row]
        if kind == "response" and len(row) == 1 and row[0]["cs"] == cols:
            tag = re.match(r"^(C\d*)[:：]", values[0])
            if not tag:
                return None
            notes.append((n, tag[1]))
            continue
        if (
            notes
            or [c["col"] for c in row] != list(range(cols))
            or any(c["rs"] != 1 or c["cs"] != 1 for c in row)
            or not values[0]
            or values[0] in seen
            or not _valid(kind, values)
        ):
            return None
        seen.add(values[0])
        data.append((n, values))
    if len(data) < 2:
        return None
    # A code and a name alone do not establish a set of separate actions.
    if (
        kind == "response"
        and sum(
            bool(re.search(r"如果|发送|应当|满足.*时|返回|shall|must", r[-1], re.I))
            for _, r in data
        )
        < 2
    ):
        return None
    if any(
        not any(len(v) == 3 and tag in v[1].split("/") for _, v in data)
        for _, tag in notes
    ):
        return None

    context = emit(0, start)["text"]
    g["header_rows"] = [1, start]
    g["protocol_role"] = kind
    out = []
    for i, v in data:
        row = emit(
            i, i + 1, context, row_key=v[0], header_from=key, header_rows=[1, start]
        )
        if kind == "response" and len(v) == 3:
            row["condition_flags"] = v[1].split("/")
        if (
            kind == "response"
            and i == data[-1][0]
            and re.search(r"[：:；;，,]$", v[-1])
        ):
            row["review_reason"] = "响应条件在段尾未完结，请核对后续原页。"
            warn(row["review_reason"])
        out.append(row)
    for i, tag in notes:
        note = emit(i, i + 1, table_role="note", condition_tag=tag)
        note.update(kind="表注", text=rows[i][0]["text"])
        out.append(note)
    return out


def flag_continuation_conflicts(grids, members, warnings):
    """Even without a SourceIR link, a printed continuation can contradict its number."""
    previous = None
    for key, g in grids.items():
        caption = g.get("caption", "")
        old = previous
        previous = g
        if not (
            old
            and g.get("protocol_role")
            and old.get("protocol_role") == g["protocol_role"]
            and old["page"] + 1 == g["page"]
            and old.get("caption_number")
            and g.get("caption_number")
            and old["caption_number"] != g["caption_number"]
            and re.search(r"续|continued", caption, re.I)
        ):
            continue

        def subject(text):
            label = re.sub(
                r"^(?:表|table)[a-z]?[.．]?\d+(?:[.．-]\d+)*", "", _word(text)
            )
            return re.sub(r"\(?(?:续|continued)\)?$", "", label)

        if not subject(caption) or subject(caption) != subject(old.get("caption", "")):
            continue
        msg = f"第{old['page']}页表{old['caption_number']}与第{g['page']}页续表{g['caption_number']}同题异号，请核对适用范围。"
        warnings.append([g["page"], f"{key} · {msg}"])
        for group in (old, g):
            for r in members[group["logical_table"]]:
                r["review_reason"] = "\n".join(
                    filter(None, [r.get("review_reason"), msg])
                )
