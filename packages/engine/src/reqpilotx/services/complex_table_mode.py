from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
from typing import Any


_GENERIC_COMPLEX_TABLE_CUES = (
    "对应gb",
    "要求解读",
    "cybersecurity activity",
    "生命周期",
    "矩阵",
    "网络安全活动",
)

_GENERIC_COMPLEX_TABLE_SECTION_REF_PATTERN = re.compile(r"\b\d+(?:\.\d+){1,3}\b")


@dataclass(frozen=True)
class ComplexTableGroup:
    group_id: str
    label: str
    sort_order: int
    page_start: int
    page_end: int
    section_code: str
    section_title: str
    start_label: str = ""
    next_label_hint: str = ""
    snapshot_mode: str = "anchor_window"


@dataclass(frozen=True)
class ComplexTableZone:
    zone_id: str
    family: str
    page_start: int
    page_end: int
    review_title: str
    groups: list[ComplexTableGroup] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    source_only: bool = True
    summary_review_only: bool = True


def detect_complex_table_zones(
    *,
    segments: list[dict[str, Any]],
    source_file_path: str = "",
) -> list[dict[str, Any]]:
    # ``source_file_path`` remains in the compatibility signature, but a file
    # name is never structure evidence.  Detection is deliberately limited to
    # source-bound, non-destructive generic metadata.
    _ = source_file_path
    page_text = _collect_page_text(segments)
    zones = _detect_generic_complex_table_zones(
        page_text,
        reserved_page_ranges=[],
    )

    return [asdict(zone) for zone in sorted(zones, key=lambda item: (item.page_start, item.page_end, item.family))]


def rewrite_preview_rows_for_complex_tables(
    rows: list[dict[str, Any]],
    *,
    zones: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Copy rows without applying the retired automatic table collapse."""
    return [dict(row) for row in rows]


def rewrite_preview_sections_for_complex_tables(
    sections: list[dict[str, Any]],
    *,
    zones: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Copy sections without applying the retired automatic table collapse."""
    return [dict(row) for row in sections]


def is_complex_table_row(row: dict[str, Any] | None, *, include_summary: bool = True) -> bool:
    if not isinstance(row, dict):
        return False
    if not bool(row.get("complex_table_mode")):
        return False
    role = str(row.get("complex_role") or "").strip().lower()
    if include_summary:
        return role in {"zone_summary", "group"}
    return role == "group"


def is_complex_review_only_row(row: dict[str, Any] | None) -> bool:
    return bool(is_complex_table_row(row) and str((row or {}).get("complex_row_policy") or "").strip().lower() == "review_only")


def hydrate_complex_row_metadata(row: dict[str, Any]) -> dict[str, Any]:
    copied = dict(row)
    refs = copied.get("table_refs") if isinstance(copied.get("table_refs"), list) else []
    complex_ref = next(
        (
            item
            for item in refs
            if isinstance(item, dict) and bool(item.get("complex_table_mode"))
        ),
        None,
    )
    if bool(copied.get("complex_table_mode")):
        copied["complex_table_mode"] = True
    elif complex_ref is not None:
        copied["complex_table_mode"] = True
    else:
        copied["complex_table_mode"] = False

    if not copied["complex_table_mode"]:
        copied["complex_zone_id"] = str(copied.get("complex_zone_id") or "")
        copied["complex_family"] = str(copied.get("complex_family") or "")
        copied["complex_role"] = str(copied.get("complex_role") or "")
        copied["complex_group_label"] = str(copied.get("complex_group_label") or "")
        copied["complex_split_level"] = str(copied.get("complex_split_level") or "")
        copied["complex_warnings"] = _normalize_string_list(copied.get("complex_warnings"))
        copied["complex_row_policy"] = str(copied.get("complex_row_policy") or "")
        copied["complex_shadow_signatures"] = _normalize_string_list(copied.get("complex_shadow_signatures"))
        return copied

    if complex_ref is not None:
        copied.setdefault("complex_zone_id", complex_ref.get("complex_zone_id"))
        copied.setdefault("complex_family", complex_ref.get("complex_family"))
        copied.setdefault("complex_split_level", complex_ref.get("complex_split_level"))
        copied.setdefault("complex_group_label", complex_ref.get("complex_group_label"))
        copied.setdefault("complex_warnings", complex_ref.get("complex_warnings"))
        copied.setdefault("complex_shadow_signatures", complex_ref.get("complex_shadow_signatures"))

    copied["complex_zone_id"] = str(copied.get("complex_zone_id") or "")
    copied["complex_family"] = str(copied.get("complex_family") or "")
    copied["complex_role"] = str(copied.get("complex_role") or ("group" if complex_ref else "")).strip()
    copied["complex_group_label"] = str(
        copied.get("complex_group_label")
        or copied.get("section_title")
        or copied.get("parent_section_title")
        or ""
    ).strip()
    copied["complex_split_level"] = str(copied.get("complex_split_level") or "group").strip()
    copied["complex_warnings"] = _normalize_string_list(copied.get("complex_warnings"))
    copied["complex_row_policy"] = str(copied.get("complex_row_policy") or ("exportable_group" if copied["complex_role"] == "group" else "")).strip()
    copied["complex_shadow_signatures"] = _normalize_string_list(copied.get("complex_shadow_signatures"))
    return copied


def row_is_shadowed_by_complex_group(
    row: dict[str, Any],
    complex_rows: list[dict[str, Any]],
) -> bool:
    if not complex_rows:
        return False
    signature = _row_shadow_signature(row)
    if not signature:
        return False

    for item in complex_rows:
        if not is_complex_table_row(item, include_summary=False):
            continue
        shadow_signatures = _complex_row_shadow_signatures(item)
        if signature in shadow_signatures:
            return True
    return False


def _collect_page_text(segments: list[dict[str, Any]]) -> dict[int, str]:
    pages: dict[int, list[str]] = {}
    for segment in segments or []:
        page = _positive_int(segment.get("source_page"))
        text = str(segment.get("text") or "").strip()
        if page <= 0 or not text:
            continue
        pages.setdefault(page, []).append(text)
    return {page: "\n".join(chunks) for page, chunks in pages.items()}


def _detect_generic_complex_table_zones(
    page_text: dict[int, str],
    *,
    reserved_page_ranges: list[tuple[int, int]],
) -> list[ComplexTableZone]:
    if not page_text:
        return []

    candidate_pages = [
        page
        for page, text in sorted(page_text.items())
        if not _page_in_reserved_ranges(page, reserved_page_ranges) and _looks_like_generic_complex_table_page(text)
    ]
    if not candidate_pages:
        return []

    grouped_pages: list[list[int]] = []
    current_group: list[int] = []
    for page in candidate_pages:
        if current_group and page != current_group[-1] + 1:
            if len(current_group) >= 2:
                grouped_pages.append(current_group)
            current_group = []
        current_group.append(page)
    if len(current_group) >= 2:
        grouped_pages.append(current_group)

    zones: list[ComplexTableZone] = []
    for pages in grouped_pages:
        page_start = pages[0]
        page_end = pages[-1]
        zones.append(
            ComplexTableZone(
                zone_id=f"cx-generic-complex-table-p{page_start}-p{page_end}",
                family="generic_complex_table",
                page_start=page_start,
                page_end=page_end,
                review_title=f"复杂跨页表候选（第 {page_start}-{page_end} 页）",
                groups=[],
                warnings=["复杂表候选，仅输出 metadata；V1 不做 destructive collapse。"],
                source_only=True,
                summary_review_only=True,
            )
        )
    return zones


def _page_in_reserved_ranges(page: int, reserved_page_ranges: list[tuple[int, int]]) -> bool:
    return any(start <= page <= end for start, end in reserved_page_ranges)


def _looks_like_generic_complex_table_page(text: str) -> bool:
    compact = str(text or "").strip()
    if not compact:
        return False
    lowered = compact.lower()
    pipe_count = compact.count("|")
    section_ref_count = len(_GENERIC_COMPLEX_TABLE_SECTION_REF_PATTERN.findall(compact))
    cue_hits = sum(1 for cue in _GENERIC_COMPLEX_TABLE_CUES if cue in lowered)
    return (
        (pipe_count >= 8 and section_ref_count >= 2)
        or (pipe_count >= 6 and cue_hits >= 1 and section_ref_count >= 2)
        or (cue_hits >= 2 and section_ref_count >= 3)
    )


def _normalize_string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    items = [str(item).strip() for item in value if str(item).strip()]
    deduped: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        deduped.append(item)
    return deduped


def _positive_int(value: Any) -> int:
    try:
        token = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return token if token > 0 else 0


def _row_shadow_signature(row: dict[str, Any]) -> str:
    page_start = _positive_int(row.get("source_page"))
    page_end = _positive_int(row.get("source_page_end")) or page_start
    if page_start <= 0:
        return ""
    entry_kind = str(row.get("entry_kind") or "").strip().upper()
    section_code = str(row.get("section_code") or "").strip()
    source_anchor = _normalize_signature_text(row.get("source_anchor"))
    text = _normalize_signature_text(
        row.get("raw_text")
        or row.get("display_text")
        or row.get("requirement_text")
        or row.get("heading_text")
        or row.get("section_title")
        or ""
    )
    return "|".join(
        [
            entry_kind,
            str(page_start),
            str(page_end),
            section_code,
            source_anchor[:120],
            text[:240],
        ]
    )


def _normalize_signature_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _complex_row_shadow_signatures(row: dict[str, Any]) -> set[str]:
    signatures = _normalize_string_list(row.get("complex_shadow_signatures"))
    refs = row.get("table_refs") if isinstance(row.get("table_refs"), list) else []
    for ref in refs:
        if not isinstance(ref, dict) or not bool(ref.get("complex_table_mode")):
            continue
        signatures.extend(_normalize_string_list(ref.get("complex_shadow_signatures")))
    return set(_normalize_string_list(signatures))
