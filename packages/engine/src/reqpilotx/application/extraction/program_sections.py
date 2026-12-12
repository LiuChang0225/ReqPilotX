"""Keep page decorations outside body text and attribute exact source paths."""

import re
from collections import defaultdict

from .program_text import MEASUREMENT, OBLIGATION


def _flat(text):
    return "".join(text.split())


class PageMargins:
    """Use confirmed running heads/feet to recognize missed lines in mixed nodes."""

    def __init__(self, nodes):
        self.headers = defaultdict(list)
        self.feet = []
        for page, entries in nodes.items():
            for n in entries:
                box = n["native_locator"]["bbox"]
                if not box:
                    continue
                value = _flat(n["raw_text"])
                if n["kind"] == "header" and value:
                    self.headers[value].append((page, box))
                if n["kind"] == "footer" and re.fullmatch(r"[0-9]{1,5}", value):
                    self.feet.append((page, box, int(value)))

    def strip(self, page, height, lines, decorations):
        numbers = {
            num for p, box, num in self.feet if p == page and box[1] > height * 0.9
        }
        cleaned = []
        for line in lines:
            a = line["box"]
            value = _flat(line["text"])
            role = ""
            if a[3] < height * 0.12 and any(
                p != page and max(abs(x - y) for x, y in zip(a, b)) < 3
                for p, b in self.headers.get(value, [])
            ):
                role = "页眉"
            if a[1] > height * 0.9 and re.fullmatch(
                r"(?:\d{1,5}|[IVXLCDM]{1,8})", value
            ):
                supporting = {
                    p
                    for p, b, _ in self.feet
                    if p != page
                    and abs(a[1] - b[1]) < 3
                    and min(abs(a[0] - b[0]), abs(a[2] - b[2])) < 3
                }
                if len(supporting) >= 2:
                    role = "页码"
                    if value.isdecimal():
                        numbers.add(int(value))
            if role:
                decorations.append(
                    dict(
                        page=page,
                        kind=role,
                        text=line["text"],
                        box=a,
                        refs=[line["ref"]],
                    )
                )
            else:
                cleaned.append(line)
        return cleaned, next(iter(numbers)) if len(numbers) == 1 else None


class Outline:
    def __init__(self):
        self.headings = {}
        self.path = []
        self.cover = ""
        self.printed = None
        self.gap = False

    def begin_page(self, page, printed, text_items, has_tables):
        self.gap = (
            self.printed is not None
            and printed is not None
            and printed > self.printed + 1
        )
        self.printed = printed
        if self.gap:
            self.headings.clear()
            self.path = []
        if (
            page == 1
            and not has_tables
            and not any(r["kind"] == "章节" for r in text_items)
            and any(
                re.search(r"发布|实施|代替|封面|发布日期", r["text"])
                for r in text_items
            )
        ):
            for r in text_items:
                if (
                    r["kind"] == "正文"
                    and not r["label"]
                    and not OBLIGATION.search(r["text"])
                ):
                    r["kind"] = "封面"
                    self.cover += _flat(r["text"])
        elif (
            self.cover
            and not self.headings
            and any(r["kind"] == "章节" for r in text_items)
        ):
            for r in text_items:
                if r["kind"] != "正文" or r.get("label"):
                    break
                text = _flat(r["text"])
                if len(text) < 4 or text not in self.cover:
                    break
                r["kind"] = "文档标题"

    def assign(self, r, *, follows_caption=False, heading_title=None):
        label = str(r.get("label") or "").replace("．", ".")
        kind = r["kind"]
        role = r.get("table_role")
        first = r["text"].partition("\n")[0]
        in_table = kind == "表" and role in ("section", "section_content")
        if in_table and (m := re.match(r"^(\d+(?:\.\d+)*)(?:、|\s+)(?=\D)", first)):
            label = m[1]
        # Caption and following prose can share one source node. Promote only a
        # printed, consecutive sibling, never an arbitrary decimal in a figure.
        if (
            follows_caption
            and kind == "正文"
            and not label
            and (
                match := re.match(
                    r"^(\d{1,3}(?:\.\d{1,3})*)\.(\d{1,3})\s+[^\d\s]", first
                )
            )
            and self.headings.get(f"{match[1]}.{int(match[2]) - 1}") == self.path
            and not MEASUREMENT.match(first)
            and OBLIGATION.search(first)
        ):
            label = r["label"] = f"{match[1]}.{match[2]}"
        # A numbered heading can start in a grid and continue in the body.
        if (
            not label
            and kind == "正文"
            and (m := re.match(r"^(\d+)\.(\d+)\s+[^\d\s].*?[：:]", first))
        ):
            prior = f"{m[1]}.{int(m[2]) - 1}"
            if (
                prior in self.headings
                and self.headings[prior] == self.path
                and not MEASUREMENT.match(first)
            ):
                label = r["label"] = f"{m[1]}.{m[2]}"
        if kind in ("封面", "目录", "文档标题"):
            # These roles are local. Never make the next independent paragraph
            # a child of the preceding contents page or cover.
            path = [kind]
        else:
            if kind == "前言":
                self.path = [kind]
            elif label and (kind in ("章节", "正文") or in_table):
                parent = label.rpartition(".")[0]
                if label.endswith(".0") and label.count(".") == 1:
                    parent = ""
                title = first if in_table else label
                if kind == "章节":
                    title = heading_title or r["text"]
                self.path = [*self.headings.get(parent, []), title]
                self.headings[label] = self.path
                if label.endswith(".0") and label.count(".") == 1:
                    self.headings[label[:-2]] = self.path
                self.gap = False
            elif self.gap and kind == "正文":
                r.setdefault(
                    "review_reason", "印刷页码不连续，页首正文所属条款需核对。"
                )
            path = self.path
        r.update(section_path=path, section=" / ".join(path))


_TERM_CODE = re.compile(
    r"(?P<code>[A-Z][A-Za-z0-9_/-]{1,19})\s*[(（][A-Za-z][A-Za-z \-/,.'’]{2,120}[)）]"
)


def _plain_term_part(row):
    return (
        row["kind"] == "正文"
        and not row.get("label")
        and not row.get("review_reason")
        and not row.get("table")
    )


def _beside(first, second, *, max_indent):
    if first.get("page") != second.get("page"):
        return False
    a = first.get("display_box") or first["box"]
    b = second.get("display_box") or second["box"]
    return -5 <= b[0] - a[0] <= max_indent and -2 <= b[1] - a[3] <= 15


def glossary_heading(rows, index, outline):
    """Confirm a separately printed glossary number using its following text.

    The containing section is required. A value with a unit, ordinary list
    number, or isolated abbreviation without a definition cannot open a branch.
    """
    row = rows[index]
    if not _plain_term_part(row) or index + 1 >= len(rows):
        return None
    number = re.fullmatch(r"(\d{1,3})\.\d{1,3}", row["text"].strip())
    if not number:
        return None
    parent = outline.headings.get(number[1])
    if (
        not parent
        or outline.path[: len(parent)] != parent
        or not re.search(r"术语|terms and definitions", parent[-1], re.I)
    ):
        return None
    term = rows[index + 1]
    if not _plain_term_part(term) or not _beside(row, term, max_indent=32):
        return None
    title, _, definition = term["text"].strip().partition("\n")
    if (
        definition.strip()
        and re.search(r"[\u3400-\u9fff]", title)
        and re.search(r"[a-zA-Z]{2,}", title)
    ):
        return number[0]
    # An acronym with its expansion may be a complete line in bold, with a
    # separately indented definition underneath. Never guess missing letters.
    name = _TERM_CODE.fullmatch(title.strip())
    if not name:
        return None
    if not definition.strip() and index + 2 < len(rows):
        body = rows[index + 2]
        if not _plain_term_part(body) or not _beside(term, body, max_indent=5):
            return None
        definition = body["text"]
    if not re.search(r"[\u3400-\u9fff]{2,}", definition) or OBLIGATION.search(
        definition
    ):
        return None
    return f"{number[0]} {name['code']}"
