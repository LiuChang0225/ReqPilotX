"""Build a local V3 preview from a clean staging area. No customer tasks are read."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("apps/server/src", "packages/engine/src")]

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from reqpilotx_server.api.routers.program import build  # noqa: E402
from build_offline_review import build as offline  # noqa: E402

SAMPLE_HASHES = {
    "Demo-Sensor.pdf": "cd5878387ceb6c0499863cbe7b8afbd83719d5a528cf0feabc2f9535d2fc868b",
    "Demo-Evidence.md": "8f592285ede78d5796260e4cd23170567f05fe0bf24b338f0a013b9f41c010b2",
}
SERVER = (
    "__init__.py",
    "program_app.py",
    "resource_paths.py",
    "runtime_paths.py",
    "infrastructure/__init__.py",
    "infrastructure/http_security.py",
    "api/__init__.py",
    "api/routers/__init__.py",
    "api/routers/program.py",
    "application/__init__.py",
    "application/program_analysis.py",
    "application/program_quantities.py",
    "adapters/models/__init__.py",
    "adapters/models/opencode_go.py",
    "adapters/models/program_provider.py",
)


def copy_file(original, target):
    if original.is_symlink() or not original.is_file():
        raise ValueError(f"Expected a file: {original}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(original, target)


def prepare_app(dst):
    for name in (
        "scripts/start_program.py",
        "apps/server/requirements-program.txt",
        "packages/engine/pyproject.toml",
        "apps/web/dist/index.html",
    ):
        copy_file(ROOT / name, dst / name)
    launcher = (ROOT / "Start-V3.cmd").read_text(encoding="utf-8")
    (dst / "Start-V3.cmd").write_bytes(launcher.replace("\n", "\r\n").encode("utf-8"))
    for name in SERVER:
        file = Path("apps/server/src/reqpilotx_server") / name
        copy_file(ROOT / file, dst / file)
    for file in (ROOT / "packages/engine/src/reqpilotx").rglob("*.py"):
        copy_file(file, dst / file.relative_to(ROOT))
    for file in (ROOT / "apps/web/dist/assets").iterdir():
        if file.suffix in (".js", ".css", ".svg", ".woff", ".woff2", ".png"):
            copy_file(file, dst / file.relative_to(ROOT))
    if not any((dst / "apps/web/dist/assets").glob("ProgramPage-*.js")):
        raise ValueError("Missing V3 assets. Run npm run build before packaging.")
    for module in ("react", "react-dom", "scheduler", "lucide-react", "pdfjs-dist"):
        copy_file(
            ROOT / "node_modules" / module / "LICENSE",
            dst / "licenses" / (module + ".txt"),
        )


def add_sample(dst):
    for name, expected in SAMPLE_HASHES.items():
        if (
            hashlib.sha256(
                (ROOT / "examples/program-v3" / name).read_bytes()
            ).hexdigest()
            != expected
        ):
            raise ValueError(
                "Sample fingerprint mismatch. Only the agreed synthetic example can ship."
            )
    for name in (*SAMPLE_HASHES, "Demo-Guide.html"):
        copy_file(ROOT / "examples/program-v3" / name, dst / "Demo" / name)
    copy_file(ROOT / "docs/deployment/program-windows.html", dst / "00-Start.html")
    # Always create one fresh, local-only task using the application upload API.
    storage = dst / "local-data/program-v3"
    app = FastAPI()
    app.include_router(build(storage))
    pdf = dst / "Demo/Demo-Sensor.pdf"
    kb = dst / "Demo/Demo-Evidence.md"
    with TestClient(app) as client:
        response = client.post(
            "/api/v3/tasks",
            files={
                "pdf": (pdf.name, pdf.read_bytes(), "application/pdf"),
                "knowledge": (kb.name, kb.read_bytes(), "text/markdown"),
            },
        )
        response.raise_for_status()
        (task,) = client.get("/api/v3/tasks").json()
        if task["phase"] != "ready" or task["pages"] != 3 or task["warnings"]:
            raise ValueError("Synthetic task is incomplete")
        root = storage / task["id"]
        program = json.loads((root / "program.json").read_bytes())
        if [i["row_key"] for i in program["items"] if i["kind"] == "表"] != [
            f"T{n:02d}" for n in range(1, 9)
        ]:
            raise ValueError("Sample trial boundaries changed")
        # The sealed draft and PDF suffice for preview, review and model runs.
        shutil.rmtree(root / "capture")
        offline(
            root,
            dst / "01-Review.html",
            examples={"T05": "阶跃响应", "T07": "故障恢复"},
        )
        copy_file(root / (task["version"] + ".xlsx"), dst / "Demo" / "Demo-Matrix.xlsx")


def package(output):
    output.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory() as temp:
        base = Path(temp) / "ReqPilotX-V3"
        prepare_app(base)
        add_sample(base)
        files = sorted(p for p in base.rglob("*") if p.is_file())
        manifest = "".join(
            f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(base).as_posix()}\n"
            for p in files
        )
        checksum = base / "SHA256SUMS.txt"
        checksum.write_bytes(manifest.encode())
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=7) as z:
            for path in [*files, checksum]:
                z.write(path, path.relative_to(base.parent).as_posix())
        with zipfile.ZipFile(output) as z:
            if z.testzip():
                raise ValueError("Damaged archive")
        print(f"{output.name}  {len(files) + 1} files  {output.stat().st_size} bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    package(parser.parse_args().out.resolve())
