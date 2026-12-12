"""Run the local-only V3 frontend, optionally opening the browser once ready."""

import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path


def main():
    import uvicorn

    project = Path(__file__).resolve().parents[1]
    sys.path[:0] = [
        str(project / "packages/engine/src"),
        str(project / "apps/server/src"),
    ]
    bundled = project / "local-data"
    destination = (
        bundled
        if (bundled / "program-v3").is_dir()
        else Path.home() / "ReqPilotX-Local"
    )
    os.environ.setdefault("REQPILOT_STORAGE_DIR", str(destination))
    os.environ["REQPILOT_FRONTEND_DIR"] = str(project / "apps/web/dist")
    if not (project / "apps/web/dist/index.html").exists():
        raise SystemExit("未找到前端构建，请先运行 npm ci 和 npm run build。")
    from reqpilotx_server.program_app import create_app

    addr = "127.0.0.1"
    port = int(os.getenv("REQPILOT_V3_PORT", "8263"))
    app = create_app()
    url = f"http://{addr}:{port}/v3"
    print("ReqPilotX V3  " + url, flush=True)

    def open_page():
        for _ in range(80):
            try:
                with socket.create_connection((addr, port), timeout=0.25):
                    webbrowser.open(url)
                    return
            except OSError:
                time.sleep(0.25)

    if "--no-browser" not in sys.argv:
        threading.Thread(target=open_page, daemon=True).start()
    uvicorn.run(app, host=addr, port=port, access_log=False, workers=1)


if __name__ == "__main__":
    main()
