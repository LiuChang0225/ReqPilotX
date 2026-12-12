"""Conservative quantitative checks for a model-only projection of one source item."""

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

# Convert only known, linear scales. Relative humidity and plain percentages differ.
_UNITS = {}
for base in ("V", "A", "W", "Ω", "Hz", "Pa", "N", "s", "m"):
    for prefix, scale in (
        ("n", "1e-9"),
        ("μ", "1e-6"),
        ("m", "1e-3"),
        ("", "1"),
        ("k", "1e3"),
        ("M", "1e6"),
    ):
        _UNITS[prefix + base] = (base, Decimal(scale))
_UNITS.update(
    {
        "cm": ("m", Decimal("0.01")),
        "min": ("s", Decimal(60)),
        "h": ("s", Decimal(3600)),
        "g": ("g", Decimal(1)),
        "kg": ("g", Decimal(1000)),
    }
)
for symbol in (
    "°C",
    "%RH",
    "%",
    "ppm",
    "dB",
    "°",
    "rpm",
    "N·m",
    "次",
    "件",
    "个",
    "cycles",
    "mm²",
    "m/s",
    "m/s2",
):
    _UNITS[unicodedata.normalize("NFKC", symbol)] = (symbol, Decimal(1))

for alias, symbol in {
    "秒": "s",
    "毫秒": "ms",
    "微秒": "μs",
    "分钟": "min",
    "小时": "h",
    "毫米": "mm",
    "厘米": "cm",
    "微米": "μm",
    "伏": "V",
    "毫伏": "mV",
    "安培": "A",
    "毫安": "mA",
    "微安": "μA",
    "摄氏度": "°C",
    "欧姆": "Ω",
    "牛顿": "N",
    "千帕": "kPa",
}.items():
    _UNITS[alias] = _UNITS[symbol]

_UNIT = (
    "(?:"
    + "|".join(re.escape(u) for u in sorted(_UNITS, key=len, reverse=True))
    + r")(?![A-Za-z0-9/])"
)
_NUMBER = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)"
_MEASURE = re.compile(
    rf"(?<![A-Za-z0-9.])(?P<first>{_NUMBER})\s*"
    rf"(?:(?P<left>{_UNIT})?\s*(?P<separator>±|~|至|到|–|—|-|\bto\b)\s*(?P<second>{_NUMBER})\s*)?"
    rf"(?P<unit>{_UNIT})"
)
_LIST_PREFIX = re.compile(rf"(?<![A-Za-z0-9.])((?:{_NUMBER}\s*[、,]\s*)+)$")
# Keep negations ahead of their positive suffixes, e.g. 不小于 vs 小于.
_OPERATORS = (
    (
        "≤",
        r"≤|<=|不(?:得|应|可)?(?:超过|大于|高于|多于)|至多|最高|(?:上限|最大值)(?:为|是|[:=])?|at most|not exceed|no[t]? more than",
    ),
    (
        "≥",
        r"≥|>=|不(?:得|应|可)?(?:小于|低于|少于)|至少|最低|(?:下限|最小值)(?:为|是|[:=])?|at least|no[t]? less than",
    ),
    ("<", r"<|小于|低于|less than|below"),
    (">", r">|大于|高于|more than|greater than|above"),
)
_OPERATORS = tuple(
    (symbol, re.compile(rf"(?:{pattern})$", re.I)) for symbol, pattern in _OPERATORS
)
_REQUIRED = re.compile(
    r"应(?:当)?(?:为|达到|覆盖|保持|控制|在)|须|必须|不得|判据|限值|公差|容差|\b(?:shall|must|required)\b",
    re.I,
)
_BACKGROUND = re.compile(
    r"实测|测得|历史|修订记录|示例|例如|仅供参考|已废止|已取消|\b(?:measured|example|historical)\b",
    re.I,
)


def _normalize(text):
    value = unicodedata.normalize("NFKC", text).replace("−", "-").replace("～", "~")
    # Acrobat text runs can insert a gap within one Chinese predicate.
    value = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", value)
    value = re.sub(r"%\s*RH(?![a-zA-Z])", "%RH", value, flags=re.I)
    return re.sub(r"(?<=\d)\s*\+\s*/\s*-\s*(?=\d)", " ± ", value)


@dataclass(frozen=True)
class Reading:
    """Interval in base units. A missing endpoint represents an open-ended bound."""

    low: Decimal | None
    high: Decimal | None
    symbol: str = "="
    raw: str = ""

    @property
    def ambiguous(self):
        return self.symbol == "?" or (
            self.low is not None and self.high is not None and self.low > self.high
        )

    def contains(self, other):
        if self.low is not None and (
            other.low is None
            or other.low < self.low
            or (
                other.low == self.low
                and self.symbol in (">", "<")
                and other.symbol != ">"
            )
        ):
            return False
        if self.high is not None and (
            other.high is None
            or other.high > self.high
            or (other.high == self.high and self.symbol == "<" and other.symbol != "<")
        ):
            return False
        return True


def _operator(before, after, *, evidence):
    if after.startswith(("以内", "以下", "之内", "内")) or re.search(
        r"\bwithin$", before, re.I
    ):
        return "≤"
    if after.startswith("以上"):
        return "≥"
    # In a report a measured minimum/maximum is a point, not a design limit.
    if evidence and re.search(r"最[大小]值(?:为|是|[:=])?$", before):
        return "="
    return next(
        (symbol for symbol, pattern in _OPERATORS if pattern.search(before)), "="
    )


def _readings(text, *, evidence=False):
    groups = defaultdict(list)
    for match in _MEASURE.finditer(text):
        before = text[max(0, match.start() - 100) : match.start()].rstrip()
        after = text[match.end() : match.end() + 10].lstrip()
        dim, scale = _UNITS[match["unit"]]
        first = Decimal(match["first"]) * scale
        raw = match[0]
        if match["separator"]:
            if match["left"] and match["left"] != match["unit"]:
                # A different scale on each endpoint requires manual checking.
                groups[dim].append(Reading(None, None, "?", raw))
                continue
            second = Decimal(match["second"]) * scale
            if match["separator"] == "±":
                value = Reading(first - second, first + second, "±", raw)
            else:
                covers = re.search(
                    r"覆盖|涵盖|(?:工作|测量|运行|使用)范围|\bcover\b", before, re.I
                )
                value = Reading(first, second, "coverage" if covers else "range", raw)
        elif before.endswith("±"):
            value = Reading(-first, first, "±", "±" + raw)
        else:
            if prefix := _LIST_PREFIX.search(before):
                for number in re.findall(_NUMBER, prefix[1]):
                    point = Decimal(number) * scale
                    groups[dim].append(
                        Reading(point, point, "=", number + match["unit"])
                    )
            symbol = _operator(before, after, evidence=evidence)
            low = None if symbol in ("≤", "<") else first
            high = None if symbol in ("≥", ">") else first
            # An absolute error limit constrains negative and positive deviations.
            if symbol in ("≤", "<") and re.search(
                r"(?:绝对误差|误差绝对值|absolute error)[^,|。;]{0,24}$", before, re.I
            ):
                low = -first
            value = Reading(low, high, symbol, raw if symbol == "=" else symbol + raw)
        groups[dim].append(value)
    return groups


def _table_limits(item):
    """Use positioned headers and values for a sparse min/max/unit row."""
    if item.get("kind") != "表":
        return ""
    context = item.get("context", "")
    headers = [line for line in context.splitlines() if line.startswith("表头 列")]
    if len(headers) != 1:
        return ""

    def cells(line):
        return {int(k): v.strip() for k, v in re.findall(r"列(\d+)=([^|]*)", line)}

    headings = cells(headers[0])
    rows = [
        cells(line)
        for line in context.splitlines()
        if re.match(r"第\d+页第\d+行 列", line)
    ]
    if not rows:
        values = item["text"].split("|")
        if set(headings) != set(range(1, len(values) + 1)):
            return ""
        rows = [dict(enumerate((v.strip() for v in values), 1))]
    if len(rows) != 1:
        return ""
    row = rows[0]
    unit = next(
        (row.get(k, "") for k, v in headings.items() if v.lower() in ("单位", "unit")),
        "",
    )
    limits = {}
    for idx, name in headings.items():
        label = re.fullmatch(
            r"(最小值?|下限|最大值?|上限|min|max)(?:\s*\(([^)]+)\))?",
            _normalize(name),
            re.I,
        )
        if not label:
            continue
        value = _normalize(row.get(idx, ""))
        if not value:
            continue
        suffix = label[2] or unit
        if re.fullmatch(_NUMBER, value) and suffix:
            value += " " + suffix
        if not _MEASURE.fullmatch(value):
            return "?"
        symbol = "≥" if label[1].lower() in ("最小", "最小值", "下限", "min") else "≤"
        if symbol in limits:
            return "?"
        limits[symbol] = (idx, value)
    if not limits:
        return ""
    excluded = {idx for idx, _ in limits.values()}
    parts = [v for k, v in row.items() if k not in excluded]
    if len(limits) == 2:
        parts.append("限值 " + limits["≥"][1] + " 至 " + limits["≤"][1])
    else:
        parts.extend(symbol + value for symbol, (_, value) in limits.items())
    return " | ".join(parts)


def _quantity_text(item):
    return _normalize(_table_limits(item) or item.get("text", ""))


def protect_classification(item, result):
    """Preserve clear limits rejected as background, without classifying numeric facts."""
    if result["category"] != "非需求" or item.get("kind") not in (
        "正文",
        "表",
        "章节",
        "列表",
        "条款",
    ):
        return
    text = _quantity_text(item)
    if _BACKGROUND.search(text) and (
        not _REQUIRED.search(text) or re.search(r"例如|示例|已取消|已废止", text)
    ):
        return
    # A threshold inside the if-clause is context. Its consequence can have
    # its own independent limit, even without an explicit "shall".
    if re.match(
        r"^(?:\d+(?:\.\d+)*[.、]?\s*)?(?:若|当|在|如果|when\b|if\b)", text, re.I
    ) and not _REQUIRED.search(text):
        parts = re.split(r",|时(?!间|长)|下(?!限)|则", text, maxsplit=1)
        if len(parts) == 2:
            text = parts[1]
    readings = [v for values in _readings(text).values() for v in values]
    explicit = any(v.symbol in ("≤", "≥", "<", ">", "±", "coverage") for v in readings)
    mixed = bool(
        readings
        and not explicit
        and re.search(
            r"计至|计时终点|应(?:使用|选取|连续|记录)|不应(?:出现|发生)", text
        )
    )
    if not explicit and not mixed and not (readings and _REQUIRED.search(text)):
        if text != "?" and not re.search(
            r"[<>≤≥]=?\s*[+-]?\d|不(?:大于|小于|超过|低于)\s*\d", text
        ):
            return
    ambiguous = (
        mixed
        or not readings
        or any(v.ambiguous for v in readings)
        or re.search(r"报告|提交|交付|审批|流程|\b(?:submit|deliver)\b", text, re.I)
    )
    reason = (
        "量化条件需核对适用范围与分类"
        if ambiguous
        else "原文含独立量化判据，纳入性能评审"
    )
    result.update(
        category="待判定" if ambiguous else "质量",
        classification=f"{reason}。模型原判非需求，理由为{result['classification']}",
    )


def _partial_measurement(quote, passage, required):
    """Reject a cherry-picked reading within the same series. Do not join separate records."""
    if not passage or quote == passage:
        return False
    for match in re.finditer(re.escape(quote), passage):
        left = re.split(r"[。；;\n]", passage[: match.start()])[-1]
        right = re.split(r"[。；;\n]", passage[match.end() :])[0]
        for rest in (
            left if not quote.startswith(("- ", "•")) else "",
            right if not quote.endswith(("。", "；", ";")) else "",
        ):
            if re.search(r"未记录|未测|缺失|未知", rest):
                return True
            if set(_readings(_normalize(rest))) & set(required):
                return True
    return False


def default_conditions(text, quote):
    """A complete set of default conditions may list their values without axis names."""
    if not re.search(r"默认条件|默认工况|\bdefault conditions\b", quote, re.I):
        return False
    required = _readings(_normalize(text))
    return len(required) >= 3 and all(
        len(values) == 1 and values[0].symbol == "=" for values in required.values()
    )


def quantitative_gap(item, quote, passage=""):
    text = _quantity_text(item)
    if text == "?":
        return "原表的量化限值或单位无法唯一确定，请核对原格。"
    required = _readings(text)
    if not required:
        if re.search(
            r"(?:[<>≤≥]=?|不(?:得|应)?(?:大于|小于|超过|低于))\s*[+-]?\d", text
        ):
            return "限值的单位或表达式无法可靠识别，请核对原文与引文。"
        return ""
    if _partial_measurement(quote, passage, required):
        return "同一条记录中另有读数或数据缺口，请引用完整的测量结果。"
    cited = _readings(_normalize(quote), evidence=True)
    row_key = item.get("row_key", "")
    key = re.fullmatch(r"([A-Za-z]+[-_]?)\d+", row_key or "")
    if key:
        keys = re.findall(
            rf"(?<![A-Za-z0-9]){re.escape(key[1])}\d+(?![A-Za-z0-9])", quote
        )
        if keys and set(keys) != {row_key}:
            return "引文出现其他行键，请核对试验项目与适用条件。"
    # Report an out-of-limit reading before a less specific extra-condition warning.
    for dim, limits in sorted(
        required.items(), key=lambda pair: all(v.symbol == "=" for v in pair[1])
    ):
        values = cited[dim]
        if len(values) < len(limits):
            return "引文缺少对应数值或单位，请逐项核对工况、限值和单位。"
        if any(v.ambiguous for v in limits + values):
            return "数值范围或单位不明确，请核对原文。"
        # Keep same-unit conditions in source order. Searching for a matching
        # number anywhere would let an output value stand in for the input.
        bounds = [v for v in limits if v.symbol != "="]
        if len(bounds) > 1 and len(values) != len(limits):
            return "同单位的多个限值与引文无法一一对应，请核对各项实测值。"
        extra = len(values) - len(limits)
        past_bound = False
        indices = []
        for i, fixed in enumerate(limits):
            if fixed.symbol != "=":
                past_bound = True
                continue
            index = i + (extra if past_bound else 0)
            if not fixed.contains(values[index]):
                return f"引文未能核实原文的 {fixed.raw}，请核对数值和工况。"
            indices.append(index)
        for index in reversed(indices):
            values.pop(index)
        if not bounds:
            if any(not any(fixed.contains(v) for fixed in limits) for v in values):
                return "引文中还有其他读数，请核对对象和工况。"
            continue
        for i, actual in enumerate(values):
            limit = bounds[0] if len(bounds) == 1 else bounds[i]
            if limit.symbol == "coverage":
                valid = actual.symbol in ("range", "coverage") and actual.contains(
                    limit
                )
            else:
                valid = limit.contains(actual)
            if not valid:
                return f"引文的 {actual.raw} 不能证明满足原文的 {limit.raw}，请核对工况和限值。"
    return ""


def subject_terms_text(text):
    """Do not use the numbers or their units as the shared subject."""
    return _MEASURE.sub(" ", _normalize(text))
