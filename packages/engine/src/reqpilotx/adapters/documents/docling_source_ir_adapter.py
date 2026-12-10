"""Opt-in, offline Docling 2.60.1 bridge to the existing SourceIR model.

No Docling imports, model discovery, installation, or downloads at module load.
The native conversion runs in a network-denied child; mapping remains testable
without pretending that a contract fixture came from a real Docling invocation.
"""
from __future__ import annotations

import base64
from datetime import datetime
import hashlib
from importlib.metadata import PackageNotFoundError, version
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from reqpilotx.domain.extraction.source_ir import (
    MergedRegion, NativeDocumentFormat, NativeLocator, SourceAssetKind, SourceAssetRef,
    SourceDiagnostic, SourceDiagnosticSeverity, SourceIRSnapshot, SourceIRStatus,
    SourceNode, SourceNodeKind, TableCellIR, TableIR, stable_cell_id, stable_document_id,
    stable_node_id, stable_source_ir_id, stable_table_id,
)

DOCLING_VERSION = "2.60.1"
DOCLING_CORE_VERSION = "2.48.2"
MODEL_FILES = (
    "ds4sd--docling-layout-old/config.json",
    "ds4sd--docling-layout-old/preprocessor_config.json",
    "ds4sd--docling-layout-old/model.safetensors",
    "ds4sd--docling-models/model_artifacts/tableformer/accurate/tm_config.json",
    "ds4sd--docling-models/model_artifacts/tableformer/accurate/tableformer_accurate.safetensors",
)


class DoclingDependencyMissing(RuntimeError):
    pass


class DoclingUnsupported(RuntimeError):
    pass


def _version(package):
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def docling_readiness(artifacts_path: Path | None = None) -> dict:
    installed = _version("docling")
    core = _version("docling-core")
    result = {"id": "docling", "name": "Docling", "version": installed,
        "adapter_version": "lab2", "required_version": DOCLING_VERSION,
        "availability": "MISSING_DEPENDENCY", "dependency_status": "MISSING_DEPENDENCY"}
    if installed is None or core is None:
        return {**result, "reason": "按需 adapter 已实现；缺少 docling==2.60.1 / docling-core==2.48.2，未安装或下载模型。"}
    if (installed, core) != (DOCLING_VERSION, DOCLING_CORE_VERSION):
        return {**result, "availability": "UNSUPPORTED", "dependency_status": "UNSUPPORTED",
            "reason": "此版本尚未验证；仅支持 Docling 2.60.1 / core 2.48.2 的原生契约。"}
    if artifacts_path is None:
        return {**result, "reason": "未显式指定本地模型目录；不会搜索缓存或自动下载。"}
    root = Path(artifacts_path).resolve()
    missing = [relative for relative in MODEL_FILES if not (root / relative).is_file()
        or not (root / relative).resolve().is_relative_to(root) or (root / relative).stat().st_size == 0]
    if missing:
        return {**result, "reason": "缺少指定本地模型文件；不会自动下载。", "missing_model_files": missing}
    return {**result, "availability": "READY", "dependency_status": "READY", "reason": "仅本地模型；OCR/远端/下载关闭。"}


def extract_docling(source: Path, *, preflight, created_at: datetime, observer,
                    source_asset_publisher, artifacts_path: Path | None) -> SourceIRSnapshot:
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    if not preflight.processable or digest != preflight.identity.source_sha256:
        raise ValueError("Docling source changed or preflight rejected")
    readiness = docling_readiness(artifacts_path)
    if readiness["availability"] == "UNSUPPORTED":
        raise DoclingUnsupported(readiness["reason"])
    if readiness["availability"] != "READY":
        raise DoclingDependencyMissing(readiness["reason"])
    root = Path(artifacts_path).resolve()
    config = {"docling": DOCLING_VERSION, "docling_core": DOCLING_CORE_VERSION,
        "do_ocr": False, "do_table_structure": True, "enable_remote_services": False,
        "allow_external_plugins": False, "layout_model": "docling_layout_v2", "table_mode": "accurate",
        "network": "DENIED_IN_CHILD", "model_sha256": {
            relative: hashlib.sha256((root / relative).read_bytes()).hexdigest() for relative in MODEL_FILES}}
    # Keep offline/cache flags confined to this child, never mutate the host's environment.
    environment = {key: os.environ[key] for key in ("PATH", "PYTHONPATH", "TMPDIR", "LANG", "LC_ALL", "SYSTEMROOT") if key in os.environ}
    environment.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_DATASETS_OFFLINE="1", DO_NOT_TRACK="1")
    with tempfile.TemporaryDirectory(prefix="reqpilotx-docling-") as temporary:
        output = Path(temporary) / "native.json"
        try:
            result = subprocess.run([sys.executable, "-B", "-m", "reqpilotx.adapters.documents.docling_worker",
                str(source.resolve()), str(output), str(root)], env=environment,
                capture_output=True, timeout=300)
        except subprocess.TimeoutExpired as exc:
            observer(0, "docling-worker", config, {"status": "TIMEOUT", "stdout": exc.stdout or b"", "stderr": exc.stderr or b""})
            raise RuntimeError("Docling conversion timeout (300s); raw process output retained") from exc
        raw = json.loads(output.read_bytes()) if output.is_file() else None
        observer(0, "docling-export", config, {"returncode": result.returncode,
            "stdout": result.stdout, "stderr": result.stderr, "native": raw})
        if result.returncode or raw is None:
            raise RuntimeError("Docling conversion failed; native process evidence retained")
    # Recheck all bound model files after conversion rather than silently accepting changed weights.
    if any(hashlib.sha256((root / relative).read_bytes()).hexdigest() != expected
           for relative, expected in config["model_sha256"].items()):
        raise RuntimeError("Docling model files changed during conversion")
    return map_docling_export(raw, source=source, source_sha256=digest, created_at=created_at,
        config=config, source_asset_publisher=source_asset_publisher)


def map_docling_export(raw: dict, *, source: Path, source_sha256: str, created_at: datetime,
                       config: dict, source_asset_publisher) -> SourceIRSnapshot:
    """Map native JSON plus native iterate_items order; never infer parser success."""
    import pymupdf
    from PIL import Image
    if raw.get("parser_version") != DOCLING_VERSION or raw.get("core_version") != DOCLING_CORE_VERSION:
        raise DoclingUnsupported("Native Docling output version does not match the supported contract")
    if raw.get("status") not in {"success", "partial_success"}:
        raise RuntimeError("Native Docling status is not success/partial_success")
    if hashlib.sha256(source.read_bytes()).hexdigest() != source_sha256:
        raise ValueError("Docling source hash mismatch")
    fingerprint = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:24]
    identity = dict(source_sha256=source_sha256, adapter_id="docling-native", adapter_version=f"lab2-{DOCLING_VERSION}-{fingerprint}")
    doc_id = stable_document_id(source_sha256)
    document = raw["document"]
    items = {f"#/{kind}/{i}": item for kind in ("texts", "tables", "pictures") for i, item in enumerate(document.get(kind, []))}
    diagnostics, nodes, assets = [], [], {}
    def diagnostic(code, message):
        diagnostics.append(SourceDiagnostic(code=code, severity=SourceDiagnosticSeverity.WARNING, message=message))
    diagnostic("docling_scope", "仅本地布局/原生文本/表格/已生成图片；OCR、跨页对象、旋转裁剪页及业务语义未验收。")
    if raw.get("errors"):
        diagnostic("docling_native_errors", json.dumps(raw["errors"], ensure_ascii=False)[:2000])
    visited = set()
    with pymupdf.open(source) as pdf:
        def box(value, page_number):
            geometry = pdf[page_number-1]
            if geometry.rotation or geometry.cropbox != geometry.mediabox:
                raise ValueError("rotated/cropped Docling page geometry is unsupported")
            size = document.get("pages", {}).get(str(page_number), {}).get("size", {})
            width, height = float(size["width"]), float(size["height"])
            if abs(width-geometry.rect.width) > .1 or abs(height-geometry.rect.height) > .1:
                raise ValueError("Docling and rendered page dimensions disagree")
            left, top, right, bottom = (float(value[k]) for k in ("l", "t", "r", "b"))
            origin = value.get("coord_origin")
            if origin == "BOTTOMLEFT":
                top, bottom = height-top, height-bottom
            elif origin != "TOPLEFT":
                raise ValueError("unknown Docling coordinate origin")
            if not all(math.isfinite(v) for v in (left, top, right, bottom)) or not (0 <= left < right <= width and 0 <= top < bottom <= height):
                raise ValueError("Docling bbox is outside the visible page")
            return (left, top, right, bottom)
        for index, ref in enumerate(raw.get("order", [])):
            if ref in visited:
                diagnostic("docling_duplicate_order_ref", str(ref)); continue
            visited.add(ref)
            if ref not in items:
                diagnostic("docling_unmapped_order_ref", str(ref)); continue
            item = items[ref]
            try:
                provenance = item.get("prov", [])
                if len(provenance) != 1:
                    raise ValueError("item needs exactly one proven native page span")
                page_number = provenance[0]["page_no"]
                if not isinstance(page_number, int) or not 1 <= page_number <= len(pdf):
                    raise ValueError("invalid Docling page number")
                bbox = box(provenance[0]["bbox"], page_number)
                table_index = int(ref.rsplit("/", 1)[1]) if ref.startswith("#/tables/") else None
                locator = NativeLocator(format=NativeDocumentFormat.PDF, page_number=page_number,
                    block_index=index if table_index is None else None, table_index=table_index, bbox=bbox)
                label = item.get("label", "")
                kind = {"section_header": SourceNodeKind.HEADING, "title": SourceNodeKind.HEADING,
                    "list_item": SourceNodeKind.LIST_ITEM, "page_header": SourceNodeKind.HEADER,
                    "page_footer": SourceNodeKind.FOOTER, "footnote": SourceNodeKind.NOTE}.get(label, SourceNodeKind.PARAGRAPH)
                payload, asset_ref = None, None
                if table_index is not None:
                    kind = SourceNodeKind.TABLE
                    data = item["data"]
                    table_id = stable_table_id(**identity, native_locator=locator)
                    cells, merged, coverage = [], [], set()
                    for cell in data["table_cells"]:
                        row, column = cell["start_row_offset_idx"], cell["start_col_offset_idx"]
                        row_span = cell["end_row_offset_idx"]-row
                        col_span = cell["end_col_offset_idx"]-column
                        coordinates = box(cell["bbox"], page_number) if cell.get("bbox") else None
                        cells.append(TableCellIR(cell_id=stable_cell_id(table_id, row, column), row=row, column=column,
                            row_span=row_span, column_span=col_span, raw_text=cell["text"], native_locator=NativeLocator(
                                format=NativeDocumentFormat.PDF, page_number=page_number, table_index=table_index,
                                row_index=row, column_index=column, bbox=coordinates)))
                        if row_span > 1 or col_span > 1:
                            merged.append(MergedRegion(row=row, column=column, row_span=row_span, column_span=col_span))
                        coverage.update((r, c) for r in range(row, row+row_span) for c in range(column, column+col_span))
                    if len(coverage) != data["num_rows"] * data["num_cols"] or len(coverage) > 100_000:
                        raise ValueError("Docling table has incomplete or oversized cell topology")
                    payload = TableIR(table_id=table_id, row_count=data["num_rows"], column_count=data["num_cols"],
                        cells=tuple(cells), merged_regions=tuple(merged))
                elif ref.startswith("#/pictures/"):
                    kind = SourceNodeKind.IMAGE
                    uri = item.get("image", {}).get("uri", "")
                    if not isinstance(uri, str) or not uri.startswith("data:image/png;base64,"):
                        raise ValueError("picture lacks an embedded PNG asset; region alone is not an IMAGE")
                    data = base64.b64decode(uri.split(",", 1)[1], validate=True)
                    if not data or len(data) > 25 * 1024 * 1024:
                        raise ValueError("Docling image byte budget exceeded")
                    with Image.open(io.BytesIO(data)) as image:
                        if image.format != "PNG" or image.width * image.height > 20_000_000:
                            raise ValueError("Docling image pixel/format budget exceeded")
                        image.verify()
                    digest = hashlib.sha256(data).hexdigest()
                    asset_ref = "asset-" + digest[:32]
                    asset = SourceAssetRef(asset_id=asset_ref, kind=SourceAssetKind.IMAGE,
                        content_sha256=digest, media_type="image/png", storage_key=f"source-assets/{digest[:2]}/{digest}.png")
                    if asset_ref not in assets:
                        source_asset_publisher(asset, data)
                        assets[asset_ref] = asset
                nodes.append(SourceNode(source_node_id=stable_node_id(**identity, kind=kind, native_locator=locator),
                    kind=kind, source_order=len(nodes), native_locator=locator,
                    raw_text=item.get("text", "") if kind not in {SourceNodeKind.TABLE, SourceNodeKind.IMAGE} else "",
                    table_payload=payload, asset_ref=asset_ref))
            except (ValueError, KeyError, TypeError, IndexError) as exc:
                diagnostic("docling_item_unmapped", f"{ref}: {exc}")
    if set(items) - visited:
        diagnostic("docling_content_missing_from_order", f"{len(set(items)-visited)} native objects absent from iterate_items order; retained in raw")
    return SourceIRSnapshot(**identity, document_id=doc_id,
        source_ir_id=stable_source_ir_id(document_id=doc_id, **identity), status=SourceIRStatus.PARTIAL,
        nodes=tuple(nodes), assets=tuple(assets.values()), diagnostics=tuple(diagnostics), created_at=created_at)
