"""Single-user, loopback-only V3 entry. The native workspace and prior versions stay read-only."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import zipfile
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from reqpilotx.application.extraction.program_geometry import display_regions, text_line_boxes
from reqpilotx.application.extraction.program_items import (
    VERSION,
    compile_program,
    read,
)
from reqpilotx.application.extraction.program_list_hierarchy import with_list_hierarchy
from reqpilotx.application.extraction.program_ocr import render_annotations
from reqpilotx.application.fast_source_capture import capture_fast_source
from reqpilotx.services.program_matrix import write_matrix

from reqpilotx_server.adapters.models.program_provider import (
    with_recovery,
    pair_installed,
    PAIR_VERSION,
)
from reqpilotx_server.application.program_analysis import (
    ModelConfig,
    invoke,
    load_evidence,
    run_analysis,
)

# PyMuPDF is not thread safe. Serialize file operations even across tasks.
_pdf_lock = Lock()
_mutex = Lock()
_active = set()
_reviewing = set()
_POLICY = "program-assessment/5"


class ReviewChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(pattern=r"^[0-9a-f]{32}$")
    id: str = Field(min_length=1, max_length=80)
    decision: Literal["", "已核对", "需修订", "待澄清"]
    note: str = Field(default="", max_length=1000)


class SourceChanged(Exception):
    pass


class Stopped(Exception):
    pass


def save(path, value):
    tmp = path.with_name(uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def update(root, **fields):
    path = root / "state.json"
    state = read(path) if path.exists() else {}
    state.update(fields)
    save(path, state)
    return state


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def bound_program(root, state):
    raw = (root / "program.json").read_bytes()
    if (
        state.get("program_sha")
        and hashlib.sha256(raw).hexdigest() != state["program_sha"]
    ):
        raise SourceChanged
    doc = json.loads(raw)
    if (
        doc["sha256"] != state["sha"]
        or file_hash(root / "original.pdf") != state["sha"]
    ):
        raise SourceChanged
    return doc


def accuracy_for(root, doc):
    """Load a local audit only when both the original and the entire extraction match."""
    path = root.parent / "accuracy.json"
    if not path.is_file():
        return None
    try:
        candidates = read(path)["documents"]
        for audit in candidates:
            if (audit["sha256"], audit["pages"], audit["version"]) != (
                doc["sha256"], doc["pages"], doc["version"]
            ):
                continue
            canonical = json.dumps(
                doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
            if hashlib.sha256(canonical.encode()).hexdigest() != audit["snapshot"]:
                continue
            if audit.get("checked") is False or not isinstance(audit["summary"], dict):
                return None
            pages = {item["id"]: item["page"] for item in doc["items"]}
            for check in audit["checks"]:
                ids = check["source_ids"]
                if (
                    not isinstance(ids, list)
                    or not set(ids) <= pages.keys()
                    or not 1 <= check["page"] <= doc["pages"]
                    or (ids and pages[ids[0]] != check["page"])
                    or not isinstance(check["tags"], list)
                    or not all(isinstance(tag, str) for tag in check["tags"])
                ):
                    return None
            return audit
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        # A damaged or obsolete sidecar must not block access to the original.
        return None
    return None


def bound_delivery(root, state, version, *, workbook=False):
    """A review, result and export must refer to the same immutable draft."""
    try:
        if (
            not re.fullmatch(r"[0-9a-f]{32}", version)
            or version not in state["versions"]
        ):
            raise SourceChanged
        raw = (root / (version + ".json")).read_bytes()
        expected = state.get("delivery_hashes", {}).get(version)
        if expected and hashlib.sha256(raw).hexdigest() != expected:
            raise SourceChanged
        data = json.loads(raw)
        if data.get("version", version) != version:
            raise SourceChanged
        if data.get("program_sha") and data["program_sha"] != state.get("program_sha"):
            raise SourceChanged
        if workbook:
            path = root / (version + ".xlsx")
            if not path.is_file() or (
                data.get("workbook_sha") and file_hash(path) != data["workbook_sha"]
            ):
                raise SourceChanged
        return data
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise SourceChanged from error


def publish(root, state, doc, delivery, **changes):
    """Publish the pointer last. A failed write never replaces a good version."""
    version = uuid4().hex
    excel = root / (version + ".xlsx")
    record = root / (version + ".json")
    try:
        with _pdf_lock:
            write_matrix(
                excel,
                doc,
                root / "original.pdf",
                state["name"],
                delivery["results"],
                delivery["meta"],
                reviews=delivery.get("reviews"),
            )
        with zipfile.ZipFile(excel) as wb:
            if wb.testzip() or "xl/workbook.xml" not in wb.namelist():
                raise ValueError("Invalid export")
        # Bind the actual bytes, not just the original PDF. A workbook from a
        # different review of this PDF may share all original source identifiers.
        save(
            record,
            dict(
                delivery,
                version=version,
                workbook_sha=file_hash(excel),
                program_sha=state.get("program_sha"),
            ),
        )
        digests = {**state.get("delivery_hashes", {}), version: file_hash(record)}
        update(
            root,
            version=version,
            delivery_hashes=digests,
            versions=state.get("versions", []) + [version],
            reviewed=len(delivery.get("reviews", {})),
            **changes,
        )
    except Exception:
        excel.unlink(missing_ok=True)
        record.unlink(missing_ok=True)
        raise
    return version


def store(upload, path):
    total = 0
    with path.open("xb") as stream:
        while chunk := upload.file.read(1024 * 1024):
            total += len(chunk)
            if total > 100 * 1024 * 1024:
                raise HTTPException(413, "单个文件超过 100 MB。")
            stream.write(chunk)
    if not total:
        raise HTTPException(400, "不支持空文件。")
    if path.suffix in (".xlsx", ".docx"):
        if not zipfile.is_zipfile(path):
            raise HTTPException(400, "Office 文件无效。")
        with zipfile.ZipFile(path) as doc:
            if sum(i.file_size for i in doc.infolist()) > 200 * 1024 * 1024:
                raise HTTPException(413, "文档解压后过大。")


def store_knowledge(knowledge, root):
    if len(knowledge) > 30:
        raise HTTPException(400, "最多选择 30 个知识文件。")
    refs = []
    for n, item in enumerate(knowledge):
        name = Path(item.filename or "").name
        suffix = Path(name).suffix.lower()
        if suffix not in (".pdf", ".docx", ".xlsx", ".md", ".txt"):
            raise HTTPException(400, "知识文件格式不支持。")
        path = root / ("knowledge-" + str(n) + suffix)
        store(item, path)
        refs.append({"name": name, "key": path.name, "sha": file_hash(path)})
    return refs


def _extract(root):
    def progress(done, total, *args):
        if (root / "stop").exists():
            raise Stopped
        update(
            root,
            phase="extracting",
            done=done,
            total=total,
            message=f"原文捕获 · {done}/{total}",
        )

    bundle = root / "capture"
    if not (bundle / "manifest.json").exists():
        work = root / ("capture-" + uuid4().hex)
        try:
            result = capture_fast_source(
                root / "original.pdf",
                output_dir=work,
                progress=progress,
                expected_sha256=read(root / "state.json")["sha"],
            )
            if result["source_ir_status"] == "FAILED":
                raise ValueError("PDF capture failed")
            work.rename(bundle)
        finally:
            if work.exists():
                shutil.rmtree(work)

    def per_page(done, total):
        if (root / "stop").exists():
            raise Stopped
        update(
            root,
            phase="extracting",
            done=done,
            total=total,
            message=f"拆解、定位与本地 OCR · {done}/{total}",
        )

    program = compile_program(bundle, progress=per_page)
    if not program["items"]:
        raise ValueError("No source items")
    save(root / "program.json", program)
    update(
        root,
        program_sha=file_hash(root / "program.json"),
        items=len(program["items"]),
        warnings=len(program["warnings"]),
        pages=program["pages"],
    )


def _run(root, model):
    try:
        if not model:
            with _pdf_lock:
                _extract(root)
        state = read(root / "state.json")
        program = bound_program(root, state)
        meta = {}
        results = {}
        reviews = {}
        if model:
            model.bind_task(root.name)
            reviews = bound_delivery(root, state, state["version"]).get("reviews", {})
            entries = []
            for entry in state["knowledge"]:
                if (root / "stop").exists():
                    raise Stopped
                path = root / entry["key"]
                if file_hash(path) != entry["sha"]:
                    raise ValueError("Changed knowledge")
                cached = path.with_suffix(".json")
                if not cached.exists():
                    with _pdf_lock:
                        save(cached, load_evidence(path, entry["name"]))
                entries.extend(read(cached))
            meta = {
                "policy": _POLICY,
                "provider": model.provider,
                "runtime": model.runtime,
                "model": model.model,
                "resource": model.resource,
                "analysis_model": (model.analysis_model or model.model)
                if entries
                else "",
                "kb": hashlib.sha256(
                    json.dumps(state["knowledge"], sort_keys=True).encode()
                ).hexdigest()
                if entries
                else "",
                "snapshot": file_hash(root / "program.json"),
            }
            snapshot = root / (
                "result-"
                + hashlib.sha256(json.dumps(meta, sort_keys=True).encode()).hexdigest()
                + ".json"
            )
            if snapshot.exists():
                results = read(snapshot)
            elif (root / "categories.json").is_file():
                previous = read(root / "categories.json")
                if all(
                    previous["meta"].get(k) == meta[k]
                    for k in (
                        "policy",
                        "provider",
                        "runtime",
                        "model",
                        "resource",
                        "snapshot",
                    )
                ):
                    results = previous["results"]

            def checkpoint(data):
                save(snapshot, data)

            def check_stop():
                if (root / "stop").exists():
                    raise Stopped

            def progress(title, n):
                check_stop()
                total = (
                    sum(1 for r in program["items"] if not r.get("continuation_of"))
                    if title.startswith("判断分类")
                    else sum(
                        v["category"] not in ("非需求", "待判定")
                        for v in results.values()
                    )
                )
                update(
                    root,
                    phase="analyzing",
                    done=n,
                    total=total,
                    message=f"{title} · {n}/{total}",
                )

            run_analysis(
                program,
                model,
                entries,
                results,
                checkpoint,
                progress,
                check_stop=check_stop,
            )
        if (root / "stop").exists():
            raise Stopped
        update(root, message="写入并校验 Excel")
        publish(
            root,
            state,
            program,
            {"results": results, "meta": meta, "reviews": reviews},
            phase="done" if model else "ready",
            done=1,
            total=1,
            message=(
                "已完成分类与分析"
                if state["knowledge"]
                else "分类完成 · 无知识库，跳过分析"
            )
            if model
            else "拆解完成 · 可核对原文",
        )
    except SourceChanged:
        update(root, phase="failed", message="原件或拆解版本已改变，请重新上传原件。")
    except Stopped:
        update(root, phase="paused", message="已停止，已验证的结果将保留。")
    except Exception as exc:  # noqa: BLE001 - isolate background task failures without exposing document text
        message = (
            "请检查 PDF、知识文件格式及 OCR 环境后重试。"
            if not model
            else "知识文件或模型回复无效，请检查文件和模型后重试。"
        )
        if isinstance(exc, RuntimeError) and str(exc).startswith(
            ("模型服务返回", "连接模型失败")
        ):
            message = str(exc)
        update(root, phase="failed", message=message)
    finally:
        with _mutex:
            _active.discard(root)


def build(storage):
    router = APIRouter(prefix="/api/v3", tags=["program"])

    def directory(job):
        if (
            not re.fullmatch("[0-9a-f]{32}", job)
            or not (storage / job / "state.json").is_file()
        ):
            raise HTTPException(404, "没有找到任务。")
        return storage / job

    def config(value):
        try:
            return ModelConfig.model_validate(value)
        except ValidationError:
            raise HTTPException(
                422, "请检查供应商、部署名、密钥及 Azure 资源名。"
            ) from None

    @router.get("/tasks")
    def tasks():
        states = []
        for path in sorted(
            storage.glob("*/state.json"), key=lambda p: p.stat().st_mtime, reverse=True
        ):
            state = read(path)
            with _mutex:
                if path.parent not in _active and state["phase"] in (
                    "extracting",
                    "analyzing",
                    "queued",
                ):
                    state.update(phase="paused", message="服务已重启，可继续处理。")
            states.append(state)
        return states

    @router.get("/model-runtime")
    def model_runtime():
        return {"pair": PAIR_VERSION if pair_installed() else None}

    @router.post("/test")
    def test(value: dict):
        model = config(value)
        try:
            for analysis in (
                [False, True]
                if model.analysis_model and model.analysis_model != model.model
                else [False]
            ):
                reply = with_recovery(
                    lambda analysis=analysis: invoke(
                        model, '请返回 {"ok":true}', {"check": "ReqPilotX"}, analysis
                    ),
                    delays=(2,),
                )
                if not isinstance(reply, dict) or reply.get("ok") is not True:
                    raise ValueError()
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(
                400,
                str(exc)
                if isinstance(exc, RuntimeError)
                else "没有收到有效的 JSON 响应。",
            ) from None
        return {"ok": True}

    @router.post("/tasks")
    def start(
        background: BackgroundTasks,
        pdf: Annotated[UploadFile, File()],
        knowledge: Annotated[list[UploadFile] | None, File()] = None,
    ):
        knowledge = knowledge or []
        if not (pdf.filename or "").lower().endswith(".pdf"):
            raise HTTPException(400, "请选择 PDF。")
        if len(knowledge) > 30:
            raise HTTPException(400, "最多选择 30 个知识文件。")
        root = storage / uuid4().hex
        root.mkdir(mode=0o700, parents=True)
        try:
            source = root / "original.pdf"
            store(pdf, source)
            with source.open("rb") as f:
                if b"%PDF-" not in f.read(1024):
                    raise HTTPException(400, "PDF 格式无效。")
            refs = store_knowledge(knowledge, root)
            return queue_extraction(
                root, background, Path(pdf.filename).name, file_hash(source), refs
            )
        except Exception:
            shutil.rmtree(root)
            raise

    def queue_extraction(root, background, name, sha, refs):
        with _mutex:
            state = update(
                root,
                id=root.name,
                name=name,
                sha=sha,
                phase="queued",
                message="等待拆解",
                knowledge=refs,
                done=0,
                total=1,
            )
            _active.add(root)
        background.add_task(_run, root, None)
        return state

    @router.post("/tasks/{job}/reextract")
    def reextract(job: str, background: BackgroundTasks):
        """Start over from checked inputs. IDs, cached decisions and reviews belong to the old task."""
        original = directory(job)
        previous = read(original / "state.json")
        if not previous.get("version"):
            raise HTTPException(409, "请先完成原任务拆解。")
        verified(original)
        root = storage / uuid4().hex
        root.mkdir(mode=0o700)
        try:
            refs = previous["knowledge"]
            inputs = [("original.pdf", previous["sha"])]
            for entry in refs:
                name = entry["key"]
                if not re.fullmatch(r"knowledge-\d+\.(pdf|docx|xlsx|md|txt)", name):
                    raise HTTPException(409, "知识文件记录无效，请重新选择文件。")
                inputs.append((name, entry["sha"]))
            for name, sha in inputs:
                source = original / name
                if source.is_symlink() or not source.is_file():
                    raise HTTPException(409, "原件或知识文件不可用，请重新选择文件。")
                shutil.copyfile(source, root / name)
                if file_hash(root / name) != sha:
                    raise HTTPException(409, "原件或知识文件已改变，请重新选择文件。")
            return queue_extraction(
                root, background, previous["name"], previous["sha"], refs
            )
        except Exception:
            shutil.rmtree(root)
            raise

    @router.post("/tasks/{job}/knowledge")
    def new_knowledge(job: str, knowledge: Annotated[list[UploadFile], File()]):
        original = directory(job)
        previous = read(original / "state.json")
        if not previous.get("versions"):
            raise HTTPException(409, "请先完成拆解。")
        verified(original)
        checked_version(original, previous["versions"][0], workbook=True)
        delivery = checked_version(original, previous["version"])
        root = storage / uuid4().hex
        root.mkdir(mode=0o700)
        try:
            refs = store_knowledge(knowledge, root)
            version = previous["versions"][0]
            for name in [
                "original.pdf",
                "program.json",
                version + ".xlsx",
                version + ".json",
            ]:
                shutil.copyfile(original / name, root / name)
            if delivery["results"]:
                save(
                    root / "categories.json",
                    {
                        "meta": delivery["meta"],
                        "results": {
                            key: {
                                field: item[field]
                                for field in ("category", "classification")
                            }
                            for key, item in delivery["results"].items()
                        },
                    },
                )
            if file_hash(root / "original.pdf") != previous["sha"]:
                raise HTTPException(409, "原文版本发生变化。")
            return update(
                root,
                **{
                    **previous,
                    "id": root.name,
                    "version": version,
                    "versions": [version],
                    "delivery_hashes": {version: file_hash(root / (version + ".json"))},
                    "reviewed": 0,
                    "phase": "ready",
                    "knowledge": refs,
                    "message": "已更新知识库 · 待分类与分析",
                    "done": 1,
                    "total": 1,
                },
            )
        except Exception:
            shutil.rmtree(root)
            raise

    @router.post("/tasks/{job}/run")
    def run(job: str, background: BackgroundTasks, value: dict):
        root = directory(job)
        with _mutex:
            if root in _active or root in _reviewing:
                raise HTTPException(409, "任务正在执行。")
            model = (
                config(value)
                if (root / "program.json").exists()
                and read(root / "state.json").get("version")
                else None
            )
            (root / "stop").unlink(missing_ok=True)
            state = update(
                root,
                phase="queued",
                done=0,
                total=1,
                message="准备分析" if model else "准备拆解",
            )
            _active.add(root)
        background.add_task(_run, root, model)
        return state

    @router.post("/tasks/{job}/stop")
    def stop(job: str):
        root = directory(job)
        (root / "stop").touch()
        return {"ok": True}

    @router.get("/tasks/{job}/source")
    def source(job: str):
        root = directory(job)
        pdf = root / "original.pdf"
        if file_hash(pdf) != read(root / "state.json")["sha"]:
            raise HTTPException(409, "原件已改变，请重新上传。")
        return FileResponse(
            pdf,
            media_type="application/pdf",
            headers={"Cache-Control": "no-store"},
        )

    def page_image(job, number=None, item="", *, crop=False):
        import pymupdf

        root = directory(job)
        if not (root / "program.json").is_file():
            raise HTTPException(404)
        model = verified(root)
        record = None
        if item:
            record = next((r for r in model["items"] if r["id"] == item), None)
            if not record or (number is not None and record["page"] != number):
                raise HTTPException(404, "该页没有对应的原文条目。")
            number = record["page"]
        with _pdf_lock, pymupdf.open(root / "original.pdf") as pdf:
            if number is None or not 1 <= number <= len(pdf):
                raise HTTPException(404)
            page = pdf[number - 1]
            clip = page.rect
            if record:
                rect = pymupdf.Rect(record["box"]) & (
                    page.rect * page.derotation_matrix
                )
                if rect.is_empty:
                    raise HTTPException(404, "原文框不在可见页内。")
                if crop:
                    # Source anchors are unrotated; PyMuPDF clips rasterization in
                    # display coordinates. Preserve the original unmarked pixels.
                    clip = ((rect * page.rotation_matrix) + (-3, -3, 3, 3)) & page.rect
                else:
                    for box in text_line_boxes(record) or (rect,):
                        part = pymupdf.Rect(box) & rect
                        if not part.is_empty:
                            page.draw_rect(
                                part,
                                color=(0.01, 0.5, 0.4),
                                width=1,
                                fill=(0.1, 0.9, 0.65),
                                fill_opacity=0.17,
                            )
            scale = min(3.0 if crop else 2.5, 1850 / max(clip.width, clip.height))
            return Response(
                page.get_pixmap(
                    matrix=pymupdf.Matrix(scale, scale),
                    clip=clip,
                    annots=render_annotations(page),
                ).tobytes("png"),
                media_type="image/png",
                headers={"Cache-Control": "no-store"},
            )

    @router.get("/tasks/{job}/page/{number}")
    def preview(job: str, number: int, item: str = ""):
        return page_image(job, number, item)

    @router.get("/tasks/{job}/crop/{item}")
    def crop(job: str, item: str):
        return page_image(job, item=item, crop=True)

    def revision(root, version):
        state = read(root / "state.json")
        version = version or state.get("version")
        if not version or version not in state.get("versions", []):
            raise HTTPException(404, "当前尚无可用成果。")
        return version

    def verified(root):
        try:
            return bound_program(root, read(root / "state.json"))
        except SourceChanged:
            raise HTTPException(409, "原件或拆解版本已改变，请重新上传原件。") from None

    def checked_version(root, version, *, workbook=False):
        try:
            return bound_delivery(
                root, read(root / "state.json"), version, workbook=workbook
            )
        except SourceChanged:
            raise HTTPException(
                409, "复核记录或工作簿与所选版本不一致，请核对任务备份。"
            ) from None

    @router.get("/tasks/{job}/tables/{table}")
    def original_table(job: str, table: str):
        root = directory(job)
        revision(root, "")
        grid = verified(root)["tables"].get(table)
        if grid is None:
            raise HTTPException(404, "当前任务没有对应的原表。")
        return table_projection(grid, grid["page"])

    def table_projection(grid, page):
        return {
            "page": page,
            **({"owner": grid["owner"]} if grid.get("owner") else {}),
            **(
                {"children": [table_projection(c, page) for c in grid["children"]]}
                if grid.get("children")
                else {}
            ),
            "cols": grid["cols"],
            "rows": grid["rows"],
            "continues": bool(grid.get("continues")),
            **{
                k: grid[k]
                for k in (
                    "caption",
                    "caption_ids",
                    "logical_table",
                    "previous_table",
                    "header_from",
                    "header_rows",
                    "header_bands",
                    "shared_notes",
                    "shared_context",
                )
                if k in grid
            },
            "cells": [
                {
                    k: c[k]
                    for k in (
                        "row",
                        "col",
                        "rs",
                        "cs",
                        "text",
                        "script",
                        "scripts",
                        "source_text",
                        "deviation",
                        "review_reason",
                        "order_basis",
                    )
                    if k in c
                }
                for c in grid["cells"]
            ],
        }

    def view(root, doc, delivery, version):
        import pymupdf

        with _pdf_lock, pymupdf.open(root / "original.pdf") as pdf:
            regions = display_regions(pdf, doc["items"])
        return {
            "regions": regions,
            "accuracy": accuracy_for(root, doc),
            "version": version,
            "extraction_version": doc["version"],
            "outdated_extraction": doc["version"] != VERSION,
            "items": with_list_hierarchy(doc["items"]),
            "excluded": doc.get("excluded", []),
            "warnings": doc["warnings"],
            "results": delivery["results"],
            "meta": delivery["meta"],
            "reviews": delivery.get("reviews", {}),
        }

    @router.get("/tasks/{job}/items")
    def items(job: str, version: str = ""):
        root = directory(job)
        v = revision(root, version)
        doc = verified(root)
        return view(root, doc, checked_version(root, v), v)

    @router.post("/tasks/{job}/review")
    def review(job: str, change: ReviewChange):
        root = directory(job)
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", change.note):
            raise HTTPException(422, "备注包含无效控制字符。")
        with _mutex:
            if root in _active or root in _reviewing:
                raise HTTPException(409, "任务正在执行，请稍后重试。")
            state = read(root / "state.json")
            if change.version != state.get("version"):
                raise HTTPException(409, "该版本只读，请刷新并切换到最新版后复核。")
            _reviewing.add(root)
        try:
            doc = bound_program(root, state)
            if not any(
                r["id"] == change.id and not r.get("continuation_of")
                for r in doc["items"]
            ):
                raise HTTPException(404, "请选择当前版本中的主项。")
            delivery = checked_version(root, change.version)
            before = delivery.get("reviews", {})
            after = dict(before)
            if change.decision or change.note.strip():
                after[change.id] = {
                    "decision": change.decision,
                    "note": change.note.strip(),
                }
            else:
                after.pop(change.id, None)
            delivery["reviews"] = after
            version = change.version
            if after != before:
                version = publish(root, state, doc, delivery)
            return view(root, doc, delivery, version)
        except SourceChanged:
            raise HTTPException(409, "原件或拆解版本已改变，请重新上传原件。") from None
        except (OSError, ValueError, zipfile.BadZipFile, RuntimeError):
            raise HTTPException(
                500, "复核保存失败，已保留之前版本。请检查磁盘空间及文件权限。"
            ) from None
        finally:
            with _mutex:
                _reviewing.discard(root)

    @router.get("/tasks/{job}/excel")
    def excel(job: str, version: str = ""):
        root = directory(job)
        v = revision(root, version)
        verified(root)
        checked_version(root, v, workbook=True)
        workbook = root / (v + ".xlsx")
        return FileResponse(
            workbook,
            filename=Path(read(root / "state.json")["name"]).stem + "-需求矩阵.xlsx",
            headers={"Cache-Control": "no-store"},
        )

    return router
