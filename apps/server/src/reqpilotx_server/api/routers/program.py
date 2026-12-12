"""Single-user, loopback-only V3 entry. The native workspace and prior versions stay read-only."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import zipfile
from pathlib import Path
from threading import Lock
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import ValidationError
from reqpilotx.application.extraction.program_items import compile_program, read
from reqpilotx.application.extraction.program_ocr import render_annotations
from reqpilotx.application.fast_source_capture import capture_fast_source
from reqpilotx.services.program_matrix import write_matrix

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
        items=len(program["items"]),
        warnings=len(program["warnings"]),
        pages=program["pages"],
    )


def _run(root, model):
    try:
        if not model:
            with _pdf_lock:
                _extract(root)
        program = read(root / "program.json")
        state = read(root / "state.json")
        meta = {}
        results = {}
        if model:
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
                "provider": model.provider,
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
                    for k in ("provider", "model", "resource", "snapshot")
                ):
                    results = previous["results"]

            def checkpoint(data):
                save(snapshot, data)

            def progress(title, n):
                if (root / "stop").exists():
                    raise Stopped
                total = (
                    sum(1 for r in program["items"] if not r.get("continuation_of"))
                    if title == "判断分类"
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

            run_analysis(program, model, entries, results, checkpoint, progress)
        if (root / "stop").exists():
            raise Stopped
        update(root, message="写入并校验 Excel")
        version = uuid4().hex
        with _pdf_lock:
            write_matrix(
                root / (version + ".xlsx"),
                program,
                root / "original.pdf",
                state["name"],
                results,
                meta,
            )
        with zipfile.ZipFile(root / (version + ".xlsx")) as wb:
            if wb.testzip() or "xl/workbook.xml" not in wb.namelist():
                raise ValueError("Invalid export")
        save(root / (version + ".json"), {"results": results, "meta": meta})
        update(
            root,
            phase="done" if model else "ready",
            version=version,
            done=1,
            total=1,
            message=(
                "已完成分类与分析"
                if state["knowledge"]
                else "分类完成 · 无知识库，跳过分析"
            )
            if model
            else "拆解完成 · 可核对原文",
            versions=state.get("versions", []) + [version],
        )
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

    @router.post("/test")
    def test(value: dict):
        model = config(value)
        try:
            for analysis in (
                [False, True]
                if model.analysis_model and model.analysis_model != model.model
                else [False]
            ):
                reply = invoke(
                    model, '请返回 {"ok":true}', {"check": "ReqPilotX"}, analysis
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
            with _mutex:
                state = update(
                    root,
                    id=root.name,
                    name=Path(pdf.filename).name,
                    sha=file_hash(source),
                    phase="queued",
                    message="等待拆解",
                    knowledge=refs,
                    done=0,
                    total=1,
                )
                _active.add(root)
        except Exception:
            shutil.rmtree(root)
            raise
        background.add_task(_run, root, None)
        return state

    @router.post("/tasks/{job}/knowledge")
    def new_knowledge(job: str, knowledge: Annotated[list[UploadFile], File()]):
        original = directory(job)
        previous = read(original / "state.json")
        if not previous.get("versions"):
            raise HTTPException(409, "请先完成拆解。")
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
            delivery = read(original / (previous["version"] + ".json"))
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
            if root in _active:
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
        return FileResponse(
            directory(job) / "original.pdf",
            media_type="application/pdf",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/tasks/{job}/page/{number}")
    def preview(job: str, number: int, item: str = ""):
        import pymupdf

        root = directory(job)
        if not (root / "program.json").is_file():
            raise HTTPException(404)
        record = next(
            (
                r
                for r in read(root / "program.json")["items"]
                if r["id"] == item and r["page"] == number
            ),
            None,
        )
        with _pdf_lock, pymupdf.open(root / "original.pdf") as doc:
            if not 1 <= number <= len(doc):
                raise HTTPException(404)
            page = doc[number - 1]
            if record:
                rect = pymupdf.Rect(record["box"]) & (
                    page.rect * page.derotation_matrix
                )
                if not rect.is_empty:
                    page.draw_rect(
                        rect,
                        color=(0.01, 0.5, 0.4),
                        width=1,
                        fill=(0.1, 0.9, 0.65),
                        fill_opacity=0.17,
                    )
            scale = min(2.5, 1850 / max(page.rect.width, page.rect.height))
            return Response(
                page.get_pixmap(
                    matrix=pymupdf.Matrix(scale, scale), annots=render_annotations(page)
                ).tobytes("png"),
                media_type="image/png",
                headers={"Cache-Control": "no-store"},
            )

    def revision(root, version):
        state = read(root / "state.json")
        version = version or state.get("version")
        if not version or version not in state.get("versions", []):
            raise HTTPException(404, "当前尚无可用成果。")
        return version

    @router.get("/tasks/{job}/items")
    def items(job: str, version: str = ""):
        root = directory(job)
        v = revision(root, version)
        doc = read(root / "program.json")
        delivery = read(root / (v + ".json"))
        return dict(items=doc["items"], warnings=doc["warnings"], **delivery)

    @router.get("/tasks/{job}/excel")
    def excel(job: str, version: str = ""):
        root = directory(job)
        v = revision(root, version)
        return FileResponse(
            root / (v + ".xlsx"),
            filename=Path(read(root / "state.json")["name"]).stem + "-需求矩阵.xlsx",
            headers={"Cache-Control": "no-store"},
        )

    return router
