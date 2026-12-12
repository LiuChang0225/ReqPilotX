"""Keep a printed list's scope with its subitems, without rewriting the source."""

import re

_MARKER = re.compile(r"^\s*(?P<label>[0-9]{1,3}|[a-zA-Z])[)）]\s*\S")
_STATE = re.compile(r"(?:\bstate|\bmode|状态|模式)\s*$", re.I)
_OBLIGATION = re.compile(
    r"应当|应能|至少|下限|上限|必须|不得|禁止|不允许|shall|must|[≥≤<>]", re.I
)


def _ordinal(text):
    hit = _MARKER.match(text)
    if hit:
        label = hit["label"]
        return ("n", int(label)) if label.isdecimal() else ("a", ord(label.lower()))
    return None


def _scope(parent, child):
    name = parent["text"].strip()
    space = (
        child.get("display_box", child["box"])[0]
        - parent.get("display_box", parent["box"])[0]
    )
    if (
        len(name) > 150
        or parent["page"] != child["page"]
        or parent.get("review_reason")
        or parent.get("section") != child.get("section")
    ):
        return None
    state = bool(_STATE.search(name.splitlines()[0]) and _ordinal(name))
    if state and 9 <= space <= 64 and not _OBLIGATION.search(name):
        return "state"
    if name.endswith(("：", ":")) and -4 <= space <= 64:
        return "list"
    return None


def _link(row, parent, label):
    if not any(x.get("id") == parent["id"] for x in row.get("references", ())):
        row.setdefault("references", []).append(
            dict(id=parent["id"], kind="正文", page=parent["page"], label=label)
        )
    row["context"] = "\n".join(
        filter(None, [row.get("context"), label + " · " + parent["text"]])
    )


def bind_list_context(items):
    """Only carry a list over a page break when numbering, margin and section agree."""
    prev = None
    for j, row in enumerate(items):
        parent = prev
        prev = row if row["kind"] == "正文" and row.get("method") == "PDF" else None
        if not parent or not prev or not (first := _ordinal(row["text"])):
            continue
        mode = _scope(parent, row)
        if not mode:
            continue
        margin = row.get("display_box", row["box"])[0]
        prior = parent
        related = []
        for k in range(j, min(j + 64, len(items))):
            child = items[k]
            marker = _ordinal(child["text"])
            if (
                child["kind"] != "正文"
                or child.get("method") != "PDF"
                or child.get("section") != row.get("section")
                or marker != (first[0], first[1] + k - j)
                or abs(child.get("display_box", child["box"])[0] - margin) > 4
                or child["page"] - row["page"] not in (0, 1)
                or child["page"] != prior["page"]
                and not prior["text"].rstrip().endswith((";", "；", "：", ":"))
                or child is not row
                and _STATE.search(child["text"].splitlines()[0])
                and mode == "list"
            ):
                break
            _link(child, parent, "所属状态" if mode == "state" else "清单引文")
            if mode == "state":
                for condition in related[-2:]:
                    _link(child, condition, "同组前文")
                line = child["text"].strip()
                if (
                    len(line) <= 80
                    and line.endswith((";", "；"))
                    and not _OBLIGATION.search(line)
                    and not child.get("review_reason")
                ):
                    related.append(child)
                else:
                    related.clear()
            prior = child
