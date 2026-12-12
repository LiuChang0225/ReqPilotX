"""Read-only hierarchy of printed enumerations for the reader and the workbook."""

import re

from .program_list_context import _BRANCH, _MARKER, _ordinal, _section, _state

# PDF points. Well aligned columns can drift a few points across pages/fonts.
_ALIGN = 5
_DIVISION = re.compile(r"分为[一二三四五六七八九十两\d]+(?:类|种|组|部分)[：:]")
_INTRO = ("：", ":")


def _left(item):
    return (item.get("display_box") or item["box"])[0]


def _adjacent(a, b):
    if not a or not b or a["kind"] != "正文" or b["kind"] != "正文":
        return False
    step = b["page"] - a["page"]
    return (
        a.get("method") == b.get("method") == "PDF"
        and _section(a) == _section(b)
        and (not step or (step == 1 and bool(_section(b))))
        and not a.get("review_reason")
        and not b.get("review_reason")
    )


def _next_marker(previous, current):
    a, b = _ordinal(previous["text"]), _ordinal(current["text"])
    return (
        a and b == (a[0], a[1] + 1) and abs(_left(previous) - _left(current)) <= _ALIGN
    )


def _points_to(item, parent, *labels):
    return any(
        ref.get("label") in labels and ref.get("id") == parent["id"]
        for ref in item.get("references", ())
    )


def _branch(stack, row, following):
    """A second condition at the parent's margin can resume its child sequence."""
    return (
        len(stack) >= 2
        and _BRANCH.match(row["text"])
        and row["text"].rstrip().endswith(_INTRO)
        and abs(_left(row) - _left(stack[-2])) <= _ALIGN
        and _adjacent(row, following)
        and _next_marker(stack[-1], following)
        and _points_to(following, row, "所属状态", "清单引文")
    )


def _can_nest(parent, row, following):
    if not 9 <= _left(row) - _left(parent) <= 64:
        return False
    if _points_to(row, parent, "所属状态", "清单引文"):
        return True
    if parent["page"] != row["page"]:
        return False
    # A short unpunctuated label can introduce a sublist when two siblings
    # independently confirm the new margin. A lone indented line cannot.
    title = parent["text"].rstrip()
    return bool(
        _state(title)
        or title.endswith(_INTRO)
        or (
            len(title) <= 64
            and not title.endswith(("。", ".", "；", ";", "！", "!"))
            and _adjacent(row, following)
            and _next_marker(row, following)
        )
    )


def _introduces(previous, row):
    margin = _left(row) - _left(previous)
    return (
        not _ordinal(previous["text"])
        and -_ALIGN <= margin <= 64
        and (
            _points_to(row, previous, "清单引文", "所属状态")
            or (
                row["page"] == previous["page"]
                and (
                    previous["text"].rstrip().endswith(_INTRO)
                    or (margin >= 9 and _DIVISION.search(previous["text"]))
                )
            )
        )
    )


def with_list_hierarchy(items):
    """Use the original tokens, never turn a printed child into a new section.

    Keep layout separate from semantic references. In particular, same-letter
    nested lists are legal and a reference to preceding text is not a parent.
    The input can be a sealed older extraction, so no item is edited in place.
    """
    result = []
    stack = []
    for index, source in enumerate(items):
        prev = result[-1] if result else None
        row = dict(source)
        result.append(row)
        if not _adjacent(prev, row):
            stack.clear()
        if (
            row["kind"] != "正文"
            or row.get("method") != "PDF"
            or row.get("review_reason")
        ):
            continue
        marker = _MARKER.match(row["text"])
        following = items[index + 1] if index + 1 < len(items) else None
        if not marker:
            if stack and _points_to(row, stack[-1], "所属清单项"):
                row["list_item"] = dict(
                    stack[-1]["list_item"],
                    marker="",
                    parent_id=stack[-1]["id"],
                    continuation=True,
                )
            elif _branch(stack, row, following):
                parent = stack[-2]
                row["list_item"] = dict(
                    parent["list_item"],
                    marker="",
                    parent_id=parent["id"],
                    depth=len(stack),
                )
                stack.pop()
            else:
                stack.clear()
            continue

        # Try a sibling at any open indentation, then an explicitly indented
        # child. A gap, sequence restart or uncertain page seam closes scope.
        while stack and _left(stack[-1]) - _left(row) > _ALIGN:
            stack.pop()
        parent_id = lead_id = None
        if stack and _next_marker(stack[-1], row):
            sibling = stack.pop()["list_item"]
            parent_id = sibling.get("parent_id")
            lead_id = sibling.get("lead_id")
        elif (
            stack
            and prev.get("list_item", {}).get("marker") == ""
            and _points_to(row, prev, "所属状态", "清单引文")
        ):
            parent_id = prev["id"]
            lead_id = prev["list_item"].get("lead_id")
        elif stack and _can_nest(stack[-1], row, following):
            parent_id = stack[-1]["id"]
            lead_id = stack[-1]["list_item"].get("lead_id")
        else:
            stack.clear()
            if _adjacent(prev, row) and _introduces(prev, row):
                parent_id = lead_id = prev["id"]
        token = marker.string[marker.start("label") : marker.end("label") + 1]
        path = [r["list_item"]["marker"] for r in stack] + [token]
        info = {"marker": token, "path": path, "depth": len(path)}
        if parent_id:
            info["parent_id"] = parent_id
        if lead_id:
            info["lead_id"] = lead_id
        row["list_item"] = info
        stack.append(row)
    return result
