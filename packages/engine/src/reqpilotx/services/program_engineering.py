"""Read model for the first sheet. All source records stay in the separate ledger."""

from collections import defaultdict
from dataclasses import dataclass
import re

from reqpilotx.application.extraction.program_list_hierarchy import with_list_hierarchy
from reqpilotx.application.extraction.program_text import OBLIGATION


_BACKGROUND = re.compile(
    r"^(?:\d+(?:\.\d+)*[.、]?\s*)?(?:封面|目录|文档标题|前言|引言|范围|适用范围|"
    r"规范性引用文件|引用标准|术语(?:和|与|及)?定义|术语|缩略语|符号和缩略语|"
    r"参考文献|修订记录|scope|foreword|normative references|terms and definitions|"
    r"abbreviations)(?:\s|$)",
    re.I,
)
_LIMIT = re.compile(
    r"[<>≤≥±]|(?:不[大高小低]于|不超过|上限|下限|取值范围|至少|至多|仅限|限值)"
)
_LOOKUP = re.compile(
    r"^(?:.{0,38}(?:如下?[图表]|见[图表]\s*\d+|参见.{0,12}附录).{0,10}|示例[：:].*)[。.]?$"
)
_REQUIREMENT_CATEGORIES = {"功能", "约束", "质量", "项目", "过程"}


def requirement_category(category):
    return category in _REQUIREMENT_CATEGORIES


@dataclass(frozen=True)
class EngineeringRow:
    key: str
    clause: str
    text: str
    context: str
    analysis: str
    pages: str


def _section(row):
    path = row.get("section_path") or (row.get("section") or "").split(" / ")
    return path[-1].strip()


def _clause(row):
    section = _section(row)
    # The customer's numbering is authoritative, including repeated letters.
    path = row.get("list_item", {}).get("path", [])
    if path:
        number = re.match(r"^(?:[A-Z]\.)?\d+(?:\.\d+)*", section)
        return " ".join([number[0] if number else section, *path]).strip()
    if row.get("table_caption") and row.get("row_key"):
        return row["table_caption"] + "\n" + row["row_key"]
    return section or row.get("table_caption") or f"第 {row['page']} 页"


def _candidate(row, parents):
    """A transparent reading shortlist before classification, never a decision."""
    if row.get("table_role") in ("header", "section", "section_figure"):
        return False
    if row["kind"] not in ("正文", "表", "表注", "公式", "章节"):
        return False
    text = row["text"].strip()
    if not text:
        return False
    if OBLIGATION.search(text) or _LIMIT.search(text):
        return True
    if (
        row["kind"] == "章节"
        or _BACKGROUND.match(_section(row))
        or any(
            re.search(r"术语|terms and definitions", title, re.I)
            for title in (row.get("section_path") or [])[:-1]
        )
        or row["kind"] == "表注"
        or re.match(r"^.{1,30}是指", text)
    ):
        return False
    if row["id"] in parents or _LOOKUP.fullmatch(text):
        return False
    if row["kind"] == "正文" and (
        text.endswith(("：", ":")) or re.fullmatch(r"[\d.]+", text)
    ):
        return False
    return True


def _parent_text(row, by_id):
    """The second condition belongs to the same mode, not to the first condition."""
    info = row.get("list_item", {})
    parent = by_id.get(info.get("parent_id"))
    if not parent:
        return []
    lines = []
    if "list_item" in parent:
        ancestor = by_id.get(parent["list_item"].get("parent_id"))
        if (
            ancestor
            and not parent["list_item"]["marker"]
            and not parent["list_item"].get("continuation")
        ):
            lines.append(ancestor["text"].partition("\n")[0])
    lines.append(parent["text"])
    return lines


def _display_text(row):
    """Label aligned table values without guessing a header for ambiguous grids."""
    text = row["text"]
    if row["kind"] != "表" or row.get("review_reason") or " | " not in text:
        return text
    labels = row.get("context", "").partition("\n")[0].split(" | ")
    values = text.split(" | ")
    if len(labels) != len(values) or not all(labels) or len(set(labels)) != len(labels):
        return text
    return "\n".join(
        f"{label}　{value}" for label, value in zip(labels, values, strict=True)
    )


def _conditions(row, parts, by_id, parameters):
    lines = _parent_text(row, by_id)
    if any(part.get("review_reason") or part.get("pending_binding") for part in parts):
        lines.insert(0, "原文待核对，详见台账")
    for ref in row.get("references", []):
        if (
            ref.get("label") == "同组前文"
            and not ref.get("navigation_only")
            and ref.get("id") in by_id
        ):
            lines.append(by_id[ref["id"]]["text"])
    for parameter in parameters.values():
        # The caller already checked the symbol span and exact original table cell.
        caption = parameter.get("table_caption") or "参数表"
        lines.append(f"{caption} · P{parameter['page']}")
        body = _display_text(parameter)
        context = parameter.get("context") or ""
        if body != parameter["text"]:
            context = context.partition("\n")[2]
        lines.extend((body, context))
    for part in parts:
        context = part.get("context") or ""
        if part["kind"] == "表" and _display_text(part) != part["text"]:
            context = context.partition("\n")[2]
        for line in context.splitlines():
            if re.match(r"^承接[前后]页条目 ", line):
                continue
            value = re.sub(r"^(?:所属状态|清单引文|同组前文) · ", "", line)
            if not any(value in old.splitlines() for old in lines):
                lines.append(value)
        if part.get("shared_context"):
            lines.append(part["shared_context"])
        for note in part.get("shared_notes", []):
            if note["text"] not in context:
                lines.append(note["text"])
    return "\n".join(dict.fromkeys(line for line in lines if line))


def _analysis(assessment):
    category, _, status, reason, citation, quote = assessment
    if status == "未分析":
        return category
    return "\n".join(filter(None, (f"{category} · {status}", reason, citation, quote)))


def engineering_rows(records, assessments, classified, parameters):
    """Keep the print order. Only validated main IDs have a response field."""
    rows = with_list_hierarchy(records)
    by_id = {r["id"]: r for r in rows}
    parents = {
        r["list_item"].get("parent_id")
        for r in rows
        if "list_item" in r and not r["list_item"].get("continuation")
    }
    # Explicit condition fragments are read alongside the dependent clauses.
    # A duty or limit still gets its own row in the preliminary view.
    parents.update(
        ref["id"]
        for row in rows
        for ref in row.get("references", ())
        if ref.get("label") == "同组前文"
        and not ref.get("navigation_only")
        and ref.get("id") in by_id
        and _candidate(row, set())
    )
    groups = defaultdict(list)
    for row in rows:
        groups[row.get("continuation_of") or row["id"]].append(row)
    for key, members in groups.items():
        main = by_id[key]
        assessment = assessments[key]
        if classified:
            if not requirement_category(assessment[0]):
                continue
        elif not any(_candidate(r, parents) for r in members):
            continue
        parts = sorted(members, key=lambda p: p["page"])
        pages = list(dict.fromkeys(f"P{p['page']}" for p in parts))
        yield EngineeringRow(
            key,
            _clause(main),
            "\n".join(_display_text(r) for r in parts),
            _conditions(main, parts, by_id, parameters.get(key, {})),
            _analysis(assessment) if classified else "",
            "–".join(pages),
        )
