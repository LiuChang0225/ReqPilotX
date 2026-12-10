"""Inspect the authorized original and expose parser choices to the document Agent."""

from collections import Counter
from importlib.util import find_spec
import os
from pathlib import Path
import shutil
import subprocess

from reqpilotx.adapters.documents.preflight import LocalDocumentPreflight


def _local_ocr_ready():
    binary = shutil.which("tesseract")
    if binary is None:
        return False
    command = [binary, "--list-langs"]
    if directory := os.environ.get("REQPILOT_TESSDATA_DIR"):
        command += ["--tessdata-dir", directory]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return False
    return {"eng", "chi_sim"}.issubset(result.stdout.splitlines())


def inspect_source_parser(source: Path, expected_sha256: str, *, operations: set[str]) -> dict:
    report = LocalDocumentPreflight().inspect(source)
    identity = report.identity
    if identity.source_sha256 != expected_sha256:
        raise ValueError("The parser inspection original changed")

    parser_plan = {
        "source_sha256": identity.source_sha256,
        "format": identity.detected_format.value,
        "processable": report.processable or report.controlled_conversion_eligible,
        "diagnostics": [item.code.value for item in report.diagnostics],
        "initial_capture": "capture",
        "primary_parser": {
            "pdf": "pymupdf", "docx": "native-docx", "xlsx": "native-xlsx", "xlsb": "controlled-xlsb-conversion",
        }.get(identity.detected_format.value),
    }
    if identity.detected_format.value != "pdf" or not report.processable:
        return parser_plan

    import pymupdf

    ocr_available = "read-pdf-visual" in operations and _local_ocr_ready()
    table_ocr_available = ocr_available and all(find_spec(name) is not None for name in ("cv2", "numpy"))
    drawing_text_available = "capture-pdf-text" in operations
    pages = []
    with pymupdf.open(source) as document:
        for number, page in enumerate(document, start=1):
            marks = page.get_bboxlog()
            counts = Counter(kind for kind, _ in marks)
            bounds = page.rect * page.derotation_matrix
            area = bounds.get_area()
            image_coverage = max(
                ((pymupdf.Rect(box) & bounds).get_area() / area
                 for kind, box in marks if kind == "fill-image" and area),
                default=0.0,
            )
            text = counts["fill-text"] + counts["stroke-text"]
            paths = counts["fill-path"] + counts["stroke-path"]
            if image_coverage >= 0.70:
                kind = "MIXED" if text else "SCAN"
                follow_up = "read-pdf-visual" if ocr_available else "reqpilot_read"
            elif text:
                kind = "NATIVE_TEXT"
                follow_up = None
            elif paths:
                kind = "DRAWING"
                follow_up = "capture-pdf-text" if drawing_text_available else "reqpilot_read"
            elif counts["fill-image"] or counts["ignore-text"]:
                kind = "VISUAL"
                follow_up = "reqpilot_read"
            else:
                kind = "NO_VISIBLE_MARKS"
                follow_up = None
            pages.append({"page": number, "kind": kind, "follow_up": follow_up,
                          "image_coverage": round(image_coverage, 3), "drawing_marks": paths})
    return {
        **parser_plan,
        "page_count": len(pages),
        "pages": pages,
        "ocr_available": ocr_available,
        "table_ocr_available": table_ocr_available,
        "drawing_text_available": drawing_text_available,
        "comparison_parser": "pdfplumber",
        "instruction": (
            "Start with native capture. For scan and mixed pages, inspect original views and use "
            "read-pdf-visual on the pages that need OCR. If table OCR is available, specify ruled table regions. "
            "For missing drawing text, try capture-pdf-text, then use OCR or the original page if no text is recovered. "
            "Pass each new source_ir.json into the next evidence tool and the Map compiler. "
            "Inspect original layout and table boundaries before grouping items. Report unreadable scope."
        ),
    }
