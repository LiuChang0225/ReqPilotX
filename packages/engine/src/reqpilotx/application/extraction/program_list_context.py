"""Keep a printed list's scope with its subitems, without rewriting the source."""

import re

_MARKER = re.compile(r"^\s*(?P<label>[0-9]{1,3}|[a-zA-Z])[)）]\s*\S")
_STATE = re.compile(r"(?:\bstate|\bmode|状态|模式)\s*[：:]?\s*$", re.I)
_OBLIGATION = re.compile(
    r"(?<![供响对适反])应(?!用|力|变|急|答)|须|至少|下限|上限|必须|不得|禁止|不允许|不容许|"
    r"\b(?:shall|must)\b|[≥≤<>]",
    re.I,
)
_CONDITION_LABEL = r"(?:[\w /-]{0,30}条件|(?:[\w /-]{1,30} )?conditions?)"
_BRANCH = re.compile(
    r"^\s*(?:[0-9]{1,3}[)）]|[a-z][)）])?\s*"
    rf"(?:{_CONDITION_LABEL}\s*[：:=]|"
    r"[^，,。；;：:\n]{2,80}(?<!小)时(?=\s*[，,：:；;]|\s*$)|"
    r"若|如(?:果|无|有)|只(?:有|在|要)|仅(?:在|限|当)|"
    r"除非|除.*外|否则|但|(?:if|when|while|only|except|unless|otherwise|however)\b)",
    re.I,
)
_OBSERVATION = re.compile(
    r"(?:处于|切换(?:至|到)|处在|进入|保持在|已(?:完成|连接|断开|启用)|"
    r"(?:运行|就绪|接通|断开|可用|完成后)\s*[；;]$|"
    r"(?:(?:过程|流程|阶段|周期|程序)(?:已经|已)?开始|"
    r"\b(?:process|phase|cycle) (?:begins|starts))\s*[；;]$|"
    r"\b(?:is|are|has been|switches to|transitions to|becomes)\b)",
    re.I,
)
_INTRO_END = ("：", ":")
_UNCERTAIN_SEAM = "跨页清单缺少连续页、章节或缩进依据，所属条件待核对。"


def _section(item):
    return tuple(item.get("section_path") or ()) or item.get("section")


def _ordinal(text):
    hit = _MARKER.match(text)
    if hit:
        label = hit["label"]
        return ("n", int(label)) if label.isdecimal() else ("a", ord(label.lower()))
    return None


def _state(text):
    first = text.strip().partition("\n")[0]
    return bool(
        (_ordinal(first) or first.endswith(_INTRO_END)) and _STATE.search(first)
    )


def _scope(parent, child, section):
    name = parent["text"].strip()
    # Long translations must not erase an explicit bilingual list introduction.
    bilingual = bool(
        re.search(r"[：:]\s*\n[A-Za-z]", name) and name.endswith(_INTRO_END)
    )
    space = (
        child.get("display_box", child["box"])[0]
        - parent.get("display_box", parent["box"])[0]
    )
    page_step = child["page"] - parent["page"]
    if (
        len(name) > (450 if bilingual else 150)
        or page_step not in (0, 1)
        or parent.get("review_reason")
        or _section(parent) != section
        or (page_step and (not section or space < 9))
    ):
        return None
    if _state(name) and 9 <= space <= 64 and not _OBLIGATION.search(name):
        return "state"
    if name.endswith(_INTRO_END) and -4 <= space <= 64:
        return "list"
    return None


def _reference(source, target, label, *, navigation_only=False):
    ref = dict(id=target["id"], kind=target["kind"], page=target["page"])
    refs = source.setdefault("references", [])
    if not any(all(existing.get(k) == v for k, v in ref.items()) for existing in refs):
        ref["label"] = label
        if navigation_only:
            ref["navigation_only"] = True
        refs.append(ref)


def _link(row, parent, label, reverse_label):
    _reference(row, parent, label)
    _reference(parent, row, reverse_label, navigation_only=True)
    excerpt = label + " · " + parent["text"]
    context = row.get("context") or ""
    if f"\n{excerpt}\n" not in f"\n{context}\n":
        row["context"] = "\n".join(filter(None, (context, excerpt)))


def bind_list_context(items):
    """Carry a printed introduction across a page break with local layout evidence."""
    prev = None
    for j, row in enumerate(items):
        parent = prev
        prev = row if row["kind"] == "正文" and row.get("method") == "PDF" else None
        if not parent or not prev:
            continue
        section = _section(row)
        mode = _scope(parent, row, section)
        if not mode:
            continue
        bilingual_list = (
            mode == "list"
            and re.search(r"[：:]\s*\n[A-Za-z]", parent["text"])
            and parent["text"].endswith(_INTRO_END)
        )

        def blocked(item):
            reason = item.get("review_reason")
            # The list membership can be known even if the clause needs review.
            return reason and not (bilingual_list and reason.startswith("复合义务"))

        if blocked(row):
            continue
        guarded = any(_BRANCH.match(line) for line in parent["text"].splitlines())
        label, reverse_label = (
            ("所属状态", "状态下的条目")
            if mode == "state"
            else ("清单引文", "清单条目")
        )
        first = _ordinal(row["text"])
        bullet = re.match(r"^(——|[•●▪])\s*\S", row["text"])
        if mode == "list" and bullet and not first:
            margin = row["box"][0]
            for index in range(j, len(items)):
                part = items[index]
                if (
                    part["kind"] != "正文"
                    or part.get("method") != "PDF"
                    or part.get("review_reason")
                    or part["page"] != row["page"]
                    or _section(part) != section
                    or abs(part["box"][0] - margin) > 4
                    or not part["text"].startswith(bullet[1])
                ):
                    break
                _link(part, parent, label, reverse_label)
            continue
        if not first:
            if (
                row["page"] == parent["page"] + 1
                and parent["text"].rstrip().endswith(_INTRO_END)
                and _OBLIGATION.search(row["text"])
                and not _BRANCH.match(row["text"])
            ):
                _link(row, parent, label, reverse_label)
            continue
        if bilingual_list and first in (("a", ord("a")), ("n", 1)):
            # A numbered child with its own local trigger still belongs to
            # the explicitly enumerated bilingual list.
            guarded = False
        margin = row.get("display_box", row["box"])[0]
        prior = parent
        related = []
        for k in range(j, len(items)):
            child = items[k]
            line = child["text"].strip()
            new_branch = bool(_BRANCH.match(line))
            if (
                child["kind"] != "正文"
                or child.get("method") != "PDF"
                or blocked(child)
                or _section(child) != section
                or (child is not row and _state(line))
                or (guarded and new_branch)
            ):
                break
            # Lists can span many pages. Each seam needs a consecutive
            # ordinal, a matching margin and an adjacent page in this section.
            # A full stop ends a sentence, not necessarily the numbered list.
            ordinal = _ordinal(line)
            aligned = abs(child.get("display_box", child["box"])[0] - margin) <= 4
            step = child["page"] - prior["page"]
            expected = first[1] + k - j
            if ordinal != (first[0], expected):
                if (
                    k > j
                    and bilingual_list
                    and not step
                    and aligned
                    and re.match(r"^(?:注|Note)\s*[：:]", line, re.I)
                ):
                    _reference(parent, child, "清单注释", navigation_only=True)
                    _reference(child, parent, "关联清单", navigation_only=True)
                    _bind_note_choices(items[j:k], child)
                # A restart can open a new list. A forward gap in the same
                # column at a page break could instead hide a missing item.
                if (
                    step
                    and aligned
                    and ordinal
                    and ordinal[0] == first[0]
                    and ordinal[1] > expected
                ):
                    child["review_reason"] = "跨页清单编号跳号，所属条件待核对。"
                break
            if step and (step != 1 or not section or not aligned):
                child["review_reason"] = _UNCERTAIN_SEAM
                break
            if not aligned:
                break
            _link(child, parent, label, reverse_label)
            if mode == "state":
                if child.get("split") == {"index": 1, "count": 2} and k + 1 < len(
                    items
                ):
                    sibling = items[k + 1]
                    if (
                        sibling.get("split") == {"index": 2, "count": 2}
                        and sibling["page"] == child["page"]
                        and _section(sibling) == section
                        and sibling["text"].startswith(("（", "("))
                    ):
                        _link(sibling, parent, label, reverse_label)
                        _reference(child, sibling, "同项独立条件", navigation_only=True)
                        _reference(sibling, child, "所属清单项", navigation_only=True)
                if new_branch:
                    related.clear()
                for condition in related[-2:]:
                    _link(child, condition, "同组前文", "同组后文")
                if (
                    len(line) <= 80
                    and line.endswith((";", "；"))
                    and not new_branch
                    and (guarded or _OBSERVATION.search(line))
                    and not _OBLIGATION.search(line)
                ):
                    related.append(child)
                else:
                    related.clear()
            prior = child


_CODE = r"[A-Z][A-Z0-9_/-]{0,14}"
_CHOICE = re.compile(
    rf'^(?:[a-zA-Z]|\d+)[)）]\s*(?:“({_CODE})”|"({_CODE})"|({_CODE}))\s*[：:]'
)
_APPLIES = re.compile(
    rf'^([^。；，]+?)(?:选择|选用|填入|标注为|归入)[“"]({_CODE})[”"]$'
)


def _bind_note_choices(members, note):
    """Map only explicit, distinct, quoted choices to unique local list codes."""
    choices = {}
    for member in members:
        match = _CHOICE.match(member["text"])
        if not match:
            return
        code = next(v for v in match.groups() if v)
        if code in choices:
            return
        choices[code] = member
    text = note["text"].split("\n", 1)[0]
    text = re.sub(r"^注\s*[：:]\s*", "", text)
    if not text.endswith("。"):
        return
    pending = {}
    for clause in re.split("[，；]", text[:-1]):
        match = _APPLIES.fullmatch(clause.strip())
        if (
            not match
            or match[2] not in choices
            or match[2] in pending
            or re.search(r"例如|举例|示例|可选|不(?:得|可|应)$|禁止$", match[1])
        ):
            return
        pending[match[2]] = clause.strip()
    for code, condition in pending.items():
        member = choices[code]
        _reference(member, note, f"{code} 适用注释")
        _reference(note, member, f"注释适用于 {code}", navigation_only=True)
        member["context"] = "\n".join(
            filter(None, (member.get("context"), "适用注释 · " + condition))
        )
