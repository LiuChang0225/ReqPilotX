"""Recover review boundaries within paired, native bilingual source paragraphs.

A parallel block belongs to the group. It is never silently substituted for an
individual clause, and differences between languages stay open for review.
"""

import re

from .program_list_context import _reference

_HEADER = re.compile(r"^(?:\d+(?:[.．]\d+)+\s+|[a-zA-Z][)）]\s*)")
_BREAK = re.compile(r"(?<=[；。])\n(?=[A-Z])")
_EXAMPLE = re.compile(
    r"示例|例如|除非|除外|举例|仅供参考|(?:for example|except|unless)\b", re.I
)
_MODAL = re.compile(r"\b(?:shall|must|should)\b", re.I)


def parallel_cuts(text, boundaries):
    """Only cut the first language when both layout and grammar give evidence."""
    header = _HEADER.match(text)
    boundary = _BREAK.search(text)
    if not header or not boundary or _EXAMPLE.search(text):
        return None
    original = text[header.end() : boundary.start()]
    foreign = text[boundary.end() :]
    if (
        not _MODAL.search(foreign)
        or re.search(r"[\u3400-\u9fff]", foreign)
        or not original
        or re.match(r"若|当|假如|如果|在.+时", original)
    ):
        return None
    cuts = {}
    # A new condition starts a separate assertion in both printed languages.
    if (
        re.search(r"；\s*(?:若|如果|一旦)", original)
        and re.search(r";\s*(?:if|when|once)\b", foreign, re.I)
        and len(_MODAL.findall(foreign)) >= 2
    ):
        cuts = boundaries(text[: boundary.start()], header[0].strip())
        if not cuts or len(cuts) != 1:
            return None
        cut = next(iter(cuts))
        cuts[cut] = text[header.end() : cut].rstrip("；")
    # A governed pair of deliverables, each with its own complete English
    # obligation. An ordinary coordinated noun phrase is insufficient.
    elif (
        pair := re.fullmatch(
            r"(?P<prefix>[^，；。]{2,32}?(?:必须|应当|应)有)"
            r"[^，；。和]{2,32}(?P<second>和符合[^，；。]{2,80}要求的[^，；。]{2,32})[；。]",
            original,
        )
    ) and len(
        re.findall(r"(?:^|\.\s+)[A-Z][^.]{0,100}\b(?:shall|must)\b", foreign)
    ) == 2:
        cuts[header.end() + pair.start("second")] = pair["prefix"]
    # Distinguish a relationship from forward and reverse lookup. The second
    # lookup has to start with the previous target, and the parallel text must
    # explicitly support a reciprocal operation.
    elif (
        (
            relations := re.fullmatch(
                r"[^，；。]+(?:必须|应当|应)[^，；。]+(?:关联|对应|绑定)[，；]"
                r"(?P<forward>通过[^，；。]+?(?:找到|查询到|检索到|获得|确定)[^，；。]*?"
                r"(?P<key>[A-Z][A-Z0-9_-]{1,20}))。"
                r"(?P<reverse>(?:同样|反之|反向)[，,]\s*通过(?P=key)[^，；。]*"
                r"(?:确认|查询|检索|获得|找到|确定)[^，；。]+。)",
                original,
            )
        )
        and re.search(r"\bvice versa\b|\bin both directions\b", foreign, re.I)
        and relations["key"] in foreign
    ):
        cuts[header.end() + relations.start("forward")] = (
            original[: relations.start("forward")].strip().rstrip("，；")
        )
        cuts[header.end() + relations.start("reverse")] = (
            original[: relations.start("forward")].strip().rstrip("，；")
        )
    # Specifying requirements in an artifact and performing an action to a
    # cited standard are separately verifiable. Keep the governing scope.
    elif (
        action := re.fullmatch(
            r"[^，；。]{2,80}(?:文件|图纸|记录|文档)[^，；。]{0,50}"
            r"(?:应|须|必须)(?:明确|说明|规定|列明)[^，；。]+要求，"
            r"(?P<action>按照[^，；。]{1,100}?\d{3,}[^，；。]{0,36}?"
            r"(?:进行|执行|实施)[\u3400-\u9fff]{2,16}。)",
            original,
        )
    ) and re.search(r"\b(?:in accordance with|according to)\b", foreign, re.I):
        cuts[header.end() + action.start("action")] = original[
            : action.start("action")
        ].rstrip("，")
    if not cuts:
        return None
    return {**cuts, boundary.end(): ""}


def mark_parallel(parts):
    """Retain original reading order and keep the comparison text only once."""
    count = len(parts) - 1
    for i, part in enumerate(parts[:-1], 1):
        part["split"] = {"index": i, "count": count}
    tail = parts[-1]
    tail.pop("split")
    tail.update(
        kind="对照原文",
        parallel_count=count,
        review_reason="同段外文与多项原文对应，需核对语义差异，未重复分类。",
    )


def link_parallel(items):
    """Link only siblings proved by the same split, never by a nearby word."""
    for index, tail in enumerate(items):
        count = tail.get("parallel_count")
        if not count:
            continue
        parts = items[index - count : index]
        for i, part in enumerate(parts, 1):
            _reference(part, tail, "同段对照原文", navigation_only=True)
            _reference(tail, part, f"对应原文 {i}", navigation_only=True)
            if i > 1 and not parts[0].get("label"):
                _reference(part, parts[0], "同项首段", navigation_only=True)
                _reference(parts[0], part, f"同项第 {i} 段", navigation_only=True)


def bind_parallel_lists(items):
    """Numbered lists advance by printed ordinal, not by clause/translation count."""
    from .program_list_context import _link, bind_list_context

    by_id = {r["id"]: r for r in items}
    tails = [
        (i, r["parallel_count"]) for i, r in enumerate(items) if r.get("parallel_count")
    ]
    extra = {k for i, count in tails for k in range(i - count + 1, i + 1)}
    bind_list_context([row for k, row in enumerate(items) if k not in extra])
    for i, count in tails:
        head = items[i - count]
        for ref in head.get("references", []):
            if ref.get("label") in ("清单引文", "所属状态") and ref.get("id") in by_id:
                label = ref["label"]
                for sibling in items[i - count + 1 : i]:
                    _link(
                        sibling,
                        by_id[ref["id"]],
                        label,
                        "清单条目" if label == "清单引文" else "状态下的条目",
                    )
    link_parallel(items)
