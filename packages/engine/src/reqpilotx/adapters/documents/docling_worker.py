"""Child-only native Docling execution with network denied before imports."""
from __future__ import annotations

import json
from importlib.metadata import version
from pathlib import Path
import sys


def deny_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.bind", "socket.sendto"}:
        raise RuntimeError("Docling worker network access is disabled")


def main():
    source, output, artifacts = (Path(value).resolve() for value in sys.argv[1:])
    sys.addaudithook(deny_network)
    try:
        from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.layout_model_specs import DOCLING_LAYOUT_V2
        from docling.datamodel.pipeline_options import PdfPipelineOptions, LayoutOptions, TableFormerMode
        from docling.document_converter import DocumentConverter, PdfFormatOption
        options = PdfPipelineOptions(artifacts_path=artifacts, do_ocr=False,
            do_table_structure=True, generate_picture_images=True,
            enable_remote_services=False, allow_external_plugins=False,
            do_picture_classification=False, do_picture_description=False,
            do_code_enrichment=False, do_formula_enrichment=False,
            layout_options=LayoutOptions(model_spec=DOCLING_LAYOUT_V2),
            accelerator_options=AcceleratorOptions(device=AcceleratorDevice.CPU, num_threads=2),
            document_timeout=240)
        options.table_structure_options.mode = TableFormerMode.ACCURATE
        converter = DocumentConverter(allowed_formats=[InputFormat.PDF],
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})
        result = converter.convert(source, max_num_pages=100, max_file_size=25*1024*1024, raises_on_error=False)
        raw = {"parser_version": version("docling"), "core_version": version("docling-core"),
            "status": result.status.value, "errors": [e.model_dump(mode="json") for e in result.errors],
            "order": [item.self_ref for item, _ in result.document.iterate_items(traverse_pictures=True)],
            "document": result.document.export_to_dict()}
        with output.open("x", encoding="utf-8") as target:
            json.dump(raw, target, ensure_ascii=False, allow_nan=False)
    except Exception as exc:
        with output.open("x", encoding="utf-8") as target:
            json.dump({"status": "FAILED", "error_type": type(exc).__name__, "message": str(exc)[:2000]}, target)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
