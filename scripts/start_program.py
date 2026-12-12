"""Bootstrap and run the local V3 workbench. No provider is called at startup."""

import argparse
import errno
import hashlib
import importlib
import os
import re
import socket
import subprocess
import sys
import threading
import webbrowser
from contextlib import contextmanager
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"


def settings(project):
    port = os.environ.get("REQPILOT_V3_PORT", "8263").strip()
    if not (
        port.isascii()
        and port.isdecimal()
        and len(port) <= 5
        and 1 <= int(port) <= 65535
    ):
        raise SystemExit("REQPILOT_V3_PORT 必须是 1 到 65535 之间的端口号。")
    bundled = project / "local-data"
    default = (
        bundled
        if (bundled / "program-v3").is_dir()
        else Path.home() / "ReqPilotX-Local"
    )
    root = Path(
        os.environ.get("REQPILOT_STORAGE_DIR", str(default)).strip()
    ).expanduser()
    if not root.is_absolute():
        raise SystemExit("REQPILOT_STORAGE_DIR 必须是可写的绝对路径。")
    frontend = project / "apps/web/dist"
    index = frontend / "index.html"
    html = index.read_text(encoding="utf-8") if index.is_file() else ""
    assets = re.findall(
        r"""(?:src|href)=["']/(assets/[^"'?#]+\.(?:css|js))["'?#]""", html
    )
    if not any(name.endswith(".js") for name in assets) or any(
        not (frontend / name).is_file() for name in assets
    ):
        raise SystemExit(
            "前端文件不完整。请完整解压预构建包。源码版请先运行 npm ci 和 npm run build。"
        )
    os.environ["REQPILOT_FRONTEND_DIR"] = str(frontend)
    os.environ["REQPILOT_STORAGE_DIR"] = str(root)
    return root / "program-v3", int(port)


@contextmanager
def exclusive(path, message):
    """An OS lock is released even on abrupt termination. Never remove the lock file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit(message) from None
        yield


def prepare(project):
    import tomllib

    env = project / ".v3-env"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    requirements = project / "apps/server/requirements-program.txt"
    manifest = (project / "packages/engine/pyproject.toml").read_bytes()
    dependencies = tomllib.loads(manifest.decode())["project"]["dependencies"]
    stamp = hashlib.sha256(requirements.read_bytes() + manifest).hexdigest()
    ready = env / "ready"
    with exclusive(
        env / "install.lock", "另一个启动窗口正在准备依赖，请等待该窗口完成。"
    ):
        if not python.is_file():
            ready.unlink(missing_ok=True)
            subprocess.run([sys.executable, "-m", "venv", str(env)], check=True)
        if not ready.is_file() or ready.read_text(encoding="utf-8").strip() != stamp:
            ready.unlink(missing_ok=True)
            args = [str(python), "-m", "pip", "install", "--disable-pip-version-check"]
            wheels = project / "wheelhouse"
            if wheels.is_dir():
                print("正在用 wheelhouse 离线安装依赖和 OCR。", flush=True)
                args.extend(["--no-index", "--find-links", str(wheels)])
            else:
                print(
                    "正在准备运行环境和本地 OCR，首次安装或更新依赖需要联网。",
                    flush=True,
                )
            # Engine code is loaded from this distribution, without an extra wheel build.
            subprocess.run([*args, "-r", str(requirements), *dependencies], check=True)
            ready.write_text(stamp, encoding="utf-8")
    return str(python)


def dependencies(check, use_system):
    sys.path[:0] = [
        str(PROJECT / directory)
        for directory in ("packages/engine/src", "apps/server/src", "prototype")
    ]
    try:
        import uvicorn
        from reqpilotx_server.program_app import create_app

        # These optional upload decoders are imported lazily by the application.
        if check:
            for name in ("docx", "openpyxl", "pdfplumber", "pypdf"):
                importlib.import_module(name)
    except ImportError as exc:
        raise SystemExit(
            f"无法加载 {exc.name}，请检查解压内容或重新运行启动器安装依赖。"
        ) from None
    try:
        from rapidocr_onnxruntime import RapidOCR  # noqa: F401

        if check:
            from reqpilotx.application.extraction.program_ocr import _reader

            _reader()
    except Exception as exc:
        if not use_system:
            raise SystemExit(
                f"本地 OCR 初始化失败（{type(exc).__name__}），请检查依赖及系统运行库。"
            ) from None
        print(
            "警告：本地 OCR 不可用。请仅试用含可选文字的 PDF，扫描件需安装完整依赖。",
            flush=True,
        )
    return uvicorn, create_app


def serve(storage, port, args):
    with (
        exclusive(
            storage / ".v3.lock",
            "该数据目录已有工作台运行。请使用原窗口，或先按 Ctrl+C 停止原服务。",
        ),
        socket.socket() as listener,
    ):
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((HOST, port))
            listener.listen()
        except PermissionError:
            raise SystemExit(
                f"当前环境无权监听本机端口 {port}。完整版未启动。如有离线工作台，可直接打开 HTML 审阅。"
            ) from None
        except OSError as error:
            if error.errno == errno.EADDRINUSE:
                raise SystemExit(
                    f"本机端口 {port} 已被占用。请检查现有窗口，或更改 REQPILOT_V3_PORT。"
                ) from None
            raise SystemExit(
                f"本机端口 {port} 无法监听（系统错误 {error.errno}）。完整版未启动。"
            ) from None
        uvicorn, create_app = dependencies(args.check, args.use_system)
        app = create_app()
        print(f"本地数据目录  {storage}", flush=True)
        if args.check:
            print(
                f"启动检查完成。前端、核心依赖、数据目录和端口 {port} 可用。未启动服务。"
            )
            return

        class LocalServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                if self.started:
                    url = f"http://{HOST}:{port}/v3"
                    print(
                        f"ReqPilotX V3  {url}   保留此窗口，按 Ctrl+C 停止。",
                        flush=True,
                    )
                    if not args.no_browser:
                        threading.Thread(
                            target=webbrowser.open, args=(url,), daemon=True
                        ).start()

        config = uvicorn.Config(app, host=HOST, port=port, access_log=False, workers=1)
        server = LocalServer(config)
        server.run(sockets=[listener])
        if not server.started:
            raise SystemExit("工作台未能启动，请检查上方错误信息。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bootstrap", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    parser.add_argument(
        "--use-system", action="store_true", help="复用现有 Python 和依赖，允许缺少 OCR"
    )
    parser.add_argument("--check", action="store_true", help="自检后退出")
    args = parser.parse_args()
    if not (3, 11) <= sys.version_info[:2] <= (3, 13):
        raise SystemExit("请使用 Python 3.11–3.13，旧版虚拟环境请先移走 .v3-env。")
    try:
        storage, port = settings(PROJECT)
        if args.bootstrap and not args.use_system:
            python = prepare(PROJECT)
            command = [
                python,
                str(Path(__file__).resolve()),
                *(a for a in sys.argv[1:] if a != "--bootstrap"),
            ]
            if os.name == "nt":
                return subprocess.call(command)
            os.execv(python, command)
        serve(storage, port, args)
    except subprocess.CalledProcessError:
        raise SystemExit(
            "安装失败。请检查上方错误、Python 包源或离线 wheelhouse 后重新启动。"
        ) from None
    except OSError as exc:
        raise SystemExit(
            f"启动失败，请检查目录权限、解压内容和 Python 环境。{exc}"
        ) from None
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
