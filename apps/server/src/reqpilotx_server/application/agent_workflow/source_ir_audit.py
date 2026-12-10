"""Inspect a concrete SourceIR revision against its original and parser observations."""

from collections import defaultdict
import hashlib
from pathlib import Path
import re
import unicodedata

from reqpilotx.application.agent_workflow.source_requirement_baseline import canonical_json_sha256
from reqpilotx.application.project_visual_source import visual_body_source_ids, visual_pdf_gap_page
from reqpilotx.domain.extraction.source_ir import SourceIRSnapshot, SourceNodeKind


_FURNITURE = {SourceNodeKind.HEADER, SourceNodeKind.FOOTER, SourceNodeKind.WATERMARK}
_TEXT_PAGE_TYPES = {"NATIVE_TEXT", "SCAN", "MIXED", "DRAWING"}


def _body_text(nodes):
    for node in nodes:
        if node.kind not in _FURNITURE and node.raw_text.strip():
            yield node.raw_text
        if node.table_payload is not None:
            yield from (cell.raw_text for cell in node.table_payload.cells if cell.raw_text.strip())


def _page_audit(page, nodes, operations):
    text = list(_body_text(nodes))
    observations = sum(node.visual_text_ref is not None for node in nodes)
    finding = None
    if page["kind"] in _TEXT_PAGE_TYPES and not text:
        remedies = []
        if page["kind"] == "DRAWING" and "capture-pdf-text" in operations:
            remedies.append("capture-pdf-text")
        if "read-pdf-visual" in operations:
            remedies.append("read-pdf-visual")
        remedies.insert(0, "reqpilot_read")
        finding = {"code": "NO_READABLE_BODY", "tools_to_try": remedies}
    elif (page["kind"] == "MIXED" and not observations) or (page["kind"] == "VISUAL" and not text):
        finding = {"code": "RASTER_REGION_TO_CHECK", "tools_to_try": ["reqpilot_read"]}

    return {
        "page": page["page"],
        "page_type": page["kind"],
        "source_text_facts": len(text),
        "table_facts": sum(node.table_payload is not None for node in nodes),
        "visual_observations": observations,
        **({"finding": finding} if finding else {}),
    }


def compare_pdf_page(source, page_number, nodes):
    """A page-scoped second parser exposes differences for original-page review."""
    import pdfplumber

    with pdfplumber.open(source) as pdf:
        page = pdf.pages[page_number - 1]
        text = page.extract_text() or ""
        table_comparison_supported = page.rotation == 0 and page.cropbox == page.mediabox
        tables = [
            {"bbox": list(table.bbox), "rows": len(table.rows), "columns": len(table.columns)}
            for table in page.find_tables()
        ] if table_comparison_supported else []
    captured = "\n".join(_body_text(nodes))
    captured_tables = [
        {"bbox": node.native_locator.bbox, "rows": node.table_payload.row_count, "columns": node.table_payload.column_count}
        for node in nodes if node.table_payload is not None
    ]

    def numbers(value):
        return set(re.findall(r"\d+(?:[.,]\d+)?", unicodedata.normalize("NFKC", value)))

    return {
        "page": page_number,
        "parser": "pdfplumber",
        "source_ir_excerpt": captured[:1400],
        "alternative_excerpt": text[:1400],
        "alternative_only_numbers": sorted(numbers(text) - numbers(captured))[:30],
        "source_ir_only_numbers": sorted(numbers(captured) - numbers(text))[:30],
        "table_comparison_supported": table_comparison_supported,
        "source_ir_table_regions": captured_tables[:20],
        "alternative_table_regions": tables[:20],
        "region_coordinate_space": "pdfplumber-page-points",
        "instruction": "Check the original page, including its coordinate frame, before making a correction. Alternative output is comparison evidence.",
    }


def audit_source_ir(
    source: Path,
    source_ir_path: Path,
    parser_plan: dict,
    *,
    operations: set[str],
    comparison_page: int | None = None,
) -> dict:
    raw = source_ir_path.read_bytes()
    snapshot = SourceIRSnapshot.model_validate_json(raw)
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    if source_hash != snapshot.source_sha256 or source_hash != parser_plan["source_sha256"]:
        raise ValueError("The original, parser inspection and SourceIR must bind the same source")

    grouped = defaultdict(list)
    visual_body = visual_body_source_ids(snapshot)
    for node in snapshot.nodes:
        if node.visual_text_ref is None or node.source_node_id in visual_body:
            grouped[node.native_locator.page_number].append(node)

    source_format = parser_plan["format"]
    if source_format in {"docx", "xlsx"}:
        from reqpilotx.application.agent_workflow.office_source_evidence import verify_office_source_ir

        verify_office_source_ir(source, snapshot)

    available = operations if parser_plan.get("ocr_available") else operations - {"read-pdf-visual"}
    pages = [_page_audit(page, grouped[page["page"]], available) for page in parser_plan.get("pages", [])]
    if source_format == "pdf" and {node.native_locator.page_number for node in snapshot.nodes} - {None, *(page["page"] for page in pages)}:
        raise ValueError("The SourceIR contains PDF nodes outside the original page range")
    unreadable = [page["page"] for page in pages if page.get("finding", {}).get("code") == "NO_READABLE_BODY"]
    native_visual_gaps = {page for item in snapshot.diagnostics if (page := visual_pdf_gap_page(item)) is not None}
    result = {
        "schema_version": "reqpilot-source-ir-audit/v1",
        "source_sha256": source_hash,
        "source_ir_sha256": hashlib.sha256(raw).hexdigest(),
        "source_format": source_format,
        "adapter_id": snapshot.adapter_id,
        "adapter_version": snapshot.adapter_version,
        "adapter_status": snapshot.status.value,
        "record_count": len(snapshot.nodes),
        "asset_count": len(snapshot.assets),
        "pages": pages,
        "unreadable_pages": unreadable,
        "native_visual_gap_pages": sorted(native_visual_gaps),
        "pages_with_visual_body_evidence": sorted({node.native_locator.page_number for node in snapshot.nodes
                                                   if node.source_node_id in visual_body}),
        "diagnostic_codes": sorted({item.code for item in snapshot.diagnostics}),
        "instruction": (
            "Check flagged pages against the original. Use capture-pdf-text or read-pdf-visual as indicated. "
            "For wrong OCR text or cells, use revise-visual-text with source refs and reasons, then audit the new SourceIR. "
            "For ruled table grids, use actual page regions with read-pdf-visual when table OCR is available. "
            "This audit checks lineage and coverage signals. Verify values, order and cell ownership against the original."
        ),
    }
    if comparison_page is not None:
        if type(comparison_page) is not int or source_format != "pdf" or not 1 <= comparison_page <= len(pages):
            raise ValueError("Select one original PDF page for secondary parser comparison")
        result["comparison"] = compare_pdf_page(source, comparison_page, grouped[comparison_page])
    return result


def source_ir_audit_receipt_path(root: Path, source_ir_path: Path) -> Path:
    snapshot = SourceIRSnapshot.model_validate_json(source_ir_path.read_bytes())
    identity = canonical_json_sha256(snapshot.model_dump(mode="json"))
    return root / "source-ir-audits" / f"{identity}.json"
