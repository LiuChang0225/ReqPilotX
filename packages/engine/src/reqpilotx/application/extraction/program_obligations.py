"""Split independently stated body obligations against native PDF glyphs."""

import re
from typing import NamedTuple

import pymupdf

from .program_parallel import mark_parallel, parallel_cuts
from .program_geometry import unrotate_result
from .program_layout import MARKER, union


_CUT = re.compile(r"[，,；;]|并且|同时|但是|且|但|\b(?:and|but|whereas)\b", re.I)
_SEPARATOR = re.compile(r"(?<!\d),|,(?!\d)|[，；;：:。！？!?]")
_LEAD = re.compile(
    r"^(?:并且|并|同时|但是|且|但|则|(?:and|but|whereas|then)\b)\s*", re.I
)
_CONDITIONAL = re.compile(
    r"^(?:如果|如遇|若(?!干)|当(?!班|前|地|事|值|日|月|年)|除非|只有|只要|一旦|即使|无论|"
    r"(?:if|unless|when(?:ever)?|while|once|before|after|provided)\s)",
    re.I,
)
_CONDITION_PHRASE = re.compile(r"^[在于].+下$|^(?:under|during|in|at|on|for)\s", re.I)
_CONDITION_END = re.compile(r"(?:时|前|后|期间)$")
_SHARED = re.compile(
    r"^(?:(?P<condition>[^：:；;]+?)(?:执行|遵守|适用)以下(?:要求|规定)|"
    r"(?:if|when|under)\b[^：:;]+?,\s*the following (?:requirements|rules) apply)[:：]",
    re.I,
)
_MODAL = re.compile(
    r"不得|不应(?!用)|不允许|不容许|严禁|禁止|必须|应当|"
    r"(?<![供响对适反相])应(?!用|力|变|急|答)|(?<!必)须|"
    r"\b(?:shall not|must not|may not|shall|must|should|is required to|are required to)\b",
    re.I,
)
_PROHIBITION = re.compile(
    r"不得|不应|不允许|不容许|严禁|禁止|(?:shall|must|may) not", re.I
)
_SUBJECT_GUARD = re.compile(
    r"^(?P<actor>[\w -]{1,24}?)\s*在[^，,；;：:]{1,60}"
    r"(?:情况下|条件下|状态下|期间|时)\s*[，,]\s*"
)
_LIMIT = re.compile(
    r"(?:(?:不)?(?:超过|[大小高低少多]于)|(?:至少|至多)(?:为|达到|保持|重)?|[≤≥<>]|"
    r"\b(?:at least|at most|no (?:more|less) than|exceed|below|above)\b)"
    r"\s*(?:[+-]?\d|[零一二三四五六七八九十百千两])",
    re.I,
)
_DECISION = re.compile(
    r"(?P<object>[^，,；;：:]+?)由[^，,；;：:]+?(?:决定|确定|审批|批准|裁定)$|"
    r"由(?P<decider>[^，,；;：:]+?)(?:决定|确定|裁定)(?:是否|何时|如何)\S+|"
    r"(?P<subject>.+?)\s+(?:is|are)\s+(?:decided|determined|approved)\s+by\s+\S.+|"
    r"(?P<reviewer>.+?)\s+(?:decides|determines)\s+(?:whether|when|how)\s+\S.+",
    re.I,
)
_DEADLINE = re.compile(
    r"\b(?:within|before|no later than|by the end of)\b|"
    r"(?:(?:[\d零一二三四五六七八九十百千两]+\s*(?:个?工作)?(?:秒|分钟|小时|天|日|周|月|年))内|"
    r"(?:在|于)[^，,；;]{1,24}(?:之前|以前|前))",
    re.I,
)
_DUE = re.compile(
    r"(?P<subject>.+?)(?:截止(?:于|时间为)|最迟于)\s*\S.*|"
    r"(?P<due>.+?)\s+(?:is|are) due\s+(?:by|on|within|before)\s+\S.+",
    re.I,
)
_COMPLEMENT = re.compile(
    r"(?:规定|注明|说明|提示|写明|表明|证明|确认|内容|警示|示例|"
    r"\b(?:states?|specif(?:y|ies)|indicates?|shows?|confirms?|verif(?:y|ies)|"
    r"ensure[sd]?|read[sd]?|example|warning))\s*[:：]?\s*$|"
    r"\b(?:that|which|whose|whom|who|where|so that|such that)\b",
    re.I,
)
_DEPENDENT = re.compile(r"^(?:以便|以免|以确保|用于|位于|从而|so\b|as\b)", re.I)
_SHARED_TAIL = re.compile(
    r"(?:上述|前述|以上)(?:要求|条款|规定)|(?:两项|二者|两者)均|"
    r"\b(?:in both cases|for both|(?:the )?(?:above|preceding) (?:clauses|requirements))\b",
    re.I,
)
_ACTOR = re.compile(r"[A-Za-z\u3400-\u9fff]+(?:[ -][A-Za-z\u3400-\u9fff]+){0,5}$")
_PRONOUN = re.compile(
    r"^(?:其|它|他们|还|也|仍|亦|另|it|they|this|that|these|those)$", re.I
)
_EXCEPTION = re.compile(
    r"^(?:except\b|unless\b|除非|除[^，,；;。]+(?:以外|之外|外))", re.I
)
_TIMING = re.compile(
    r"\s+(?:when(?:ever)?|while|before|after|during|upon|if|once)\s+", re.I
)
_SENTENCE = re.compile(r"[。！？!?]\s*\S|(?<=[a-z]{2})\.(?=\s+[A-Z])")
_OPEN = dict(zip("（([［【“‘「『《〈", "）)]］】”’」』》〉"))
_CLOSE = set(_OPEN.values())
_QUOTES = set("\"'”’」』》〉")
_REVIEW = "复合义务的边界或条件适用范围待核对"
_GLYPHS = "复合义务无法与原页字形和独立位置核对"


class _Claim(NamedTuple):
    actor: str
    action: str
    form: str
    condition: bool = False


def _surface(text):
    """Protect quoted examples, references and subordinate asides from the cutter."""
    stack = []
    visible = list(text)
    parentheses = []
    for i, ch in enumerate(text):
        if stack and ch == stack[-1][1]:
            start, _ = stack.pop()
            if not stack and text[start] in "（(":
                parentheses.append((start, i))
            visible[i] = " "
            continue
        if stack and stack[-1][1] in _QUOTES:
            visible[i] = " "
            continue
        if ch in _OPEN:
            stack.append((i, _OPEN[ch]))
        elif ch in "\"'":
            prior = text[i - 1] if i else ""
            if prior.isalnum():  # Contractions, possessives and measurement marks.
                continue
            stack.append((i, ch))
        elif ch in _CLOSE and not stack:
            if ch != "’" or not i or not text[i - 1].isalnum():
                return "", []
        if stack:
            visible[i] = " "
    return ("".join(visible), parentheses) if not stack else ("", [])


def _conditional(text):
    return bool(
        _CONDITIONAL.match(text)
        or _CONDITION_PHRASE.search(text)
        or _CONDITION_END.search(text)
    )


def _claim(text):
    text = _LEAD.sub("", text.lstrip(), count=1)
    # A modal inside an exception still qualifies the preceding obligation.
    if _EXCEPTION.match(text):
        return None
    if guard := _SUBJECT_GUARD.match(text):
        actor = guard["actor"].strip()
        tail = text[guard.end() :]
        if actor and not _MODAL.search(actor) and (verb := _PROHIBITION.match(tail)):
            action = _SEPARATOR.split(tail[verb.end() :], maxsplit=1)[0].strip()
            if action:
                return _Claim(actor, action, "prohibition", True)
    end = _SEPARATOR.search(text)
    initial = text[: end.start()].strip() if end else text.strip()
    condition = bool(end and end[0] in "，," and _conditional(initial))
    if condition:
        text = _LEAD.sub("", text[end.end() :].lstrip(), count=1)
        end = _SEPARATOR.search(text)
        initial = text[: end.start()].strip() if end else text.strip()
    if _CONDITIONAL.match(initial):
        return None
    initial = initial.rstrip(".").strip()
    if decision := _DECISION.fullmatch(initial):
        actor = next(group for group in decision.groups() if group)
        return _Claim(actor, initial, "decision", condition)
    if due := _DUE.fullmatch(initial):
        return _Claim(due["subject"] or due["due"], initial, "deadline", condition)
    if modal := _MODAL.search(initial):
        action = initial[modal.end() :].strip()
        if not action or not action[0].isalnum() and not _LIMIT.search(action):
            return None
        form = (
            "limit"
            if _LIMIT.search(action)
            else ("prohibition" if _PROHIBITION.fullmatch(modal[0]) else "action")
        )
        return _Claim(initial[: modal.start()].strip(), action, form, condition)
    if limit := _LIMIT.search(initial):
        actor = initial[: limit.start()].rstrip()
        if actor and not _COMPLEMENT.search(actor):
            return _Claim(actor, initial[limit.start() :], "limit", condition)
    return None


def _cut_context(left, right, prior, printed):
    """Return the exact inherited actor, empty context, or an unresolved boundary."""
    if left.condition and not right.condition:
        return None
    if (
        _COMPLEMENT.search(prior)
        or _COMPLEMENT.search(right.actor)
        or _DEPENDENT.match(right.actor)
    ):
        return None
    if right.actor and not _PRONOUN.fullmatch(right.actor):
        return ""
    if (
        not right.actor
        and not right.condition
        and left.form in ("action", "limit")
        and right.form == "prohibition"
        and _DEADLINE.search(left.action)
        and _ACTOR.fullmatch(left.actor)
        and not _CUT.search(left.actor)
        and (modal := _MODAL.search(prior))
        and _LEAD.sub("", printed[: modal.start()].strip()).strip() == left.actor
    ):
        return left.actor
    return None


def _same_action(left, right):
    if (
        left.form != right.form
        or right.actor
        and left.actor.casefold() != right.actor.casefold()
    ):
        return False
    if left.form == "limit":
        # Paired bounds share a measure unless both predicates print different ones.
        first = left.action[: _LIMIT.search(left.action).start()].strip()
        second = right.action[: _LIMIT.search(right.action).start()].strip()
        return not (first and second) or first.casefold() == second.casefold()

    # A repeated verb can govern two independently verifiable objects. Ignore
    # a timing adjunct only when the entire predicate before it is identical.
    def predicate(action):
        return " ".join(_TIMING.split(action, maxsplit=1)[0].casefold().split())

    return predicate(left.action) == predicate(right.action)


def _delivery_context(left, right, printed):
    """Keep a literal deliverable as search context for a following bare limit."""
    if (
        left.form != "action"
        or right.form != "limit"
        or left.condition
        or right.condition
    ):
        return ""
    match = re.search(r"(?:提交|提供|交付|上传|附上)\s*([\w -]{2,72})$", left.action)
    if not match:
        return ""
    name = match[1].strip()
    if (
        name not in printed
        or _MODAL.search(name)
        or _CUT.search(name)
        or re.search(r"(?<![A-Za-z0-9])\d", name)
    ):
        return ""
    return f"同条前文交付对象 · {name}"


def _boundaries(text, label):
    """Return contiguous cuts and local inherited context, or flag a disputed scope."""
    start = 0
    if label and (prefix := re.match(re.escape(label) + r"[.．、]?(?=\s|\D)\s*", text)):
        start = prefix.end()
    elif marker := MARKER.match(text):
        start = marker.end()
    printed = text[start:]
    if not _CUT.search(printed) and "(" not in printed and "（" not in printed:
        return {}
    visible, parentheses = _surface(printed)
    if not visible:
        return None if _CUT.search(printed) and len(_MODAL.findall(printed)) > 1 else {}
    shared = ""
    if (header := _SHARED.match(visible)) and (
        not header["condition"] or _conditional(header["condition"])
    ):
        shared = text[start : start + header.end()]
        visible = " " * header.end() + visible[header.end() :]
    cuts = {}
    prior_start = len(shared)
    for token in _CUT.finditer(visible):
        if token.start() < prior_start:
            continue
        if (
            token[0] == ","
            and visible[token.start() - 1 : token.start()].isdigit()
            and (visible[token.end() : token.end() + 1].isdigit())
        ):
            continue
        at = token.end() if token[0] in "，,；;" else token.start()
        left_text = visible[prior_start : token.start()].rstrip()
        right_text = visible[at:]
        left, right = _claim(left_text), _claim(right_text)
        if not left or not right or _same_action(left, right):
            continue
        if (
            token[0] in "，,"
            and right.condition
            and not _LEAD.match(right_text.lstrip())
            and not _SUBJECT_GUARD.match(right_text.lstrip())
        ):
            return None
        # An intervening exception belongs to the surrounding sentence.
        # Its closing comma does not introduce an independent actor.
        if _EXCEPTION.match(re.split(r"[，,]", left_text)[-1].lstrip()):
            return None
        inherited = _cut_context(
            left, right, left_text, printed[prior_start : token.start()]
        )
        if (
            inherited is None
            or ";" in left_text
            or "；" in left_text
            or _SENTENCE.search(visible)
            or _SHARED_TAIL.search(right_text)
        ):
            return None
        if label and not shared and not inherited and token[0] in "，,":
            inherited = _delivery_context(
                left, right, printed[prior_start : token.start()]
            )
        cuts[start + at] = "\n".join(filter(None, (shared, inherited)))
        prior_start = at + len(right_text) - len(right_text.lstrip())

    for opening, closing in parentheses:
        if opening > prior_start:
            inside, _ = _surface(text[start + opening + 1 : start + closing])
            left_text = visible[prior_start:opening].rstrip()
            left, right = _claim(left_text), _claim(inside)
            if left and right and right.condition and right.actor:
                if (
                    visible[closing + 1 :].strip(" .。！？!?")
                    or _cut_context(
                        left, right, left_text, printed[prior_start:opening]
                    )
                    is None
                    or _SENTENCE.search(visible)
                    or _SHARED_TAIL.search(inside)
                ):
                    return None
                cuts[start + opening] = shared
    return cuts


def _line_glyphs(page, line, matrix):
    """Demand a unique, visible native line reproducing the SourceIR characters."""
    bounds = pymupdf.Rect(line["box"])
    native = bounds * page.derotation_matrix if matrix else bounds
    raw = page.get_text(
        "rawdict", clip=native + (-0.8, -0.8, 0.8, 0.8), flags=pymupdf.TEXTFLAGS_TEXT
    )
    # Oblique watermark glyphs can intersect every line on the page.
    # Only a single horizontal reading is eligible. Some PDFs paint the
    # enumeration marker in a separate text object on the same baseline.
    rows = []
    for block in raw["blocks"]:
        for entry in block.get("lines", ()):
            dx, dy = entry["dir"]
            if matrix:
                dx, dy = matrix.a * dx + matrix.c * dy, matrix.b * dx + matrix.d * dy
            if not entry.get("wmode") and dx >= 0.999 and abs(dy) <= 0.01:
                rows.append(entry)
    if len(rows) == 2 and MARKER.match(line["text"]):
        left, right = (pymupdf.Rect(r["bbox"]) for r in rows)
        if matrix:
            left, right = left * matrix, right * matrix
        gap = right.x0 - left.x1
        prefix = "".join(ch["c"] for s in rows[0]["spans"] for ch in s["chars"])
        if (
            not re.fullmatch(r"(?:[A-Za-z]|\d{1,3})[)）]", prefix)
            or not 0 < gap <= left.height * 2
            or abs(left.y1 - right.y1) > 1
        ):
            return None
        separator = pymupdf.Rect(left.x1, left.y0, right.x0, left.y1)
        if matrix:
            separator *= page.derotation_matrix
        space = {"chars": [{"c": " ", "bbox": list(separator)}]}
        row = dict(
            bbox=union([r["bbox"] for r in rows]),
            spans=[*rows[0]["spans"], space, *rows[1]["spans"]],
        )
    elif len(rows) == 1:
        row = rows[0]
    else:
        return None
    glyphs = []
    prior = float("-inf")
    for span in row["spans"]:
        if span.get("alpha", 255) == 0:
            return None
        for ch in span["chars"]:
            value = ch["c"]
            rect = pymupdf.Rect(ch["bbox"])
            if matrix:
                rect *= matrix
            if len(value) != 1 or value == "\ufffd":
                return None
            if not value.isspace():
                if ch.get("synthetic") or rect.is_empty or rect.x0 <= prior:
                    return None
                prior = rect.x0
            glyphs.append((value, list(rect)))
    printed = "".join(g[0] for g in glyphs)
    if printed.strip() != line["text"]:
        return None
    if max(abs(a - b) for a, b in zip(native, row["bbox"])) > 1:
        return None
    return glyphs[len(printed) - len(printed.lstrip()) : len(printed.rstrip())]


def _fragments(page, row, lines, cuts, matrix):
    if "\n".join(line["text"] for line in lines) != row["text"]:
        return []
    mapped = []
    offset = 0
    for line in lines:
        glyphs = _line_glyphs(page, line, matrix)
        if not glyphs:
            return []
        # Some CJK fonts compress adjacent punctuation (。 + opening bracket)
        # into one advance. Limit only the separator highlight to the next
        # verified glyph origin. Never shorten a text glyph or alter the PDF.
        for cut in cuts:
            i = cut - offset
            if 0 < i < len(glyphs) and glyphs[i - 1][0] in "，,；;。":
                mark, following = glyphs[i - 1][1], glyphs[i][1]
                overlap = mark[2] - following[0]
                compressed = glyphs[i - 1][0] == "。" and glyphs[i][0] in "（("
                limit = (mark[2] - mark[0]) * 0.55 if compressed else 0.25
                if 0 < overlap <= limit and following[0] > mark[0]:
                    mark[2] = following[0]
        mapped.append((offset, offset + len(glyphs), glyphs, line["refs"]))
        offset += len(glyphs) + 1
    result = []
    for start, end in zip((0, *cuts), (*cuts, len(row["text"]))):
        text = row["text"][start:end].strip()
        boxes, refs = [], []
        for a, b, glyphs, owners in mapped:
            if a < end and start < b:
                ink = [
                    box
                    for c, box in glyphs[max(start - a, 0) : min(end - a, b - a)]
                    if not c.isspace()
                ]
                if ink:
                    boxes.append(union(ink))
                    refs.extend(owners)
        if not text or not boxes:
            return []
        if result and any(
            (pymupdf.Rect(a) & pymupdf.Rect(b)).get_area() > 0.5
            for a in result[-1].get("parts", [result[-1]["box"]])
            for b in boxes
        ):
            return []
        part = dict(row, text=text, box=union(boxes), refs=list(dict.fromkeys(refs)))
        part["split"] = {"index": len(result) + 1, "count": len(cuts) + 1}
        part.pop("display_box", None)
        if len(boxes) > 1:
            part["parts"] = boxes
        if start:
            part["label"] = None
            if cuts[start]:
                part["context"] = cuts[start]
        result.append(part)
    return result


def _nested_action(text):
    """A list item may end in a named subcase with its own trigger and command."""
    marker = MARKER.match(text)
    if not marker:
        return None
    offset = marker.end()
    main, pairs = _surface(text[offset:])
    if not main or len(pairs) != 1:
        return None
    opening, closing = pairs[0]
    if main[closing + 1 :].strip() or not main[:opening].rstrip().endswith("。"):
        return None
    body = text[offset + opening + 1 : offset + closing]
    if re.search(r"示例|例如|举例|仅供参考|除非|除外", body):
        return None
    case = re.search(r"[;；]\s*[^;；：:。]{1,40}[：:]\s*(.+)$", body, re.S)
    if case and re.search(
        r".{1,30}(?:检测到|接收到|监测到|识别到)[^。；]{1,70}(?:时|后)(?:应|须|必须)?立即(?:进入|切换|停止|关闭|启动|发送|执行|退出)",
        case[1],
        re.S,
    ):
        return offset + opening
    return None


def split_obligations(page, row, *, display_layout=False):
    """Keep one review row unless the exact text spans have independent anchors."""
    lines = row.pop("_source_lines", [])
    paired = row.pop("_paired", False)
    if row["kind"] != "正文" or row.get("review_reason"):
        return [row]
    text = row["text"]
    if paired and page is not None and (cuts := parallel_cuts(text, _boundaries)):
        parts = _fragments(
            page, row, lines, cuts, page.rotation_matrix if display_layout else None
        )
        if parts:
            mark_parallel(parts)
            if display_layout:
                unrotate_result(page, parts)
            return parts
    nested = _nested_action(text)
    cuts = {nested: ""} if nested else _boundaries(text, row.get("label"))
    if (
        cuts is None
        or cuts
        and (paired or MARKER.match(text) and not nested or "option_state" in row)
    ):
        row.setdefault("review_reason", _REVIEW)
    elif cuts:
        if page is not None:
            result = _fragments(
                page, row, lines, cuts, page.rotation_matrix if display_layout else None
            )
            if result:
                if display_layout:
                    unrotate_result(page, result)
                return result
        row.setdefault("review_reason", _GLYPHS)
    return [row]
