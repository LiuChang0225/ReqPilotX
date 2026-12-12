"""Build the same V3 React review, with explicitly selected local extraction tasks only."""

import argparse
import base64
import json
from pathlib import Path
import subprocess
from urllib.parse import quote

from fastapi import FastAPI
from fastapi.testclient import TestClient

from reqpilotx_server.api.routers import program

ROOT = Path(__file__).resolve().parents[1]
TASKS = "/api/v3/tasks"


def snapshot(storage, task_ids):
    app = FastAPI()
    app.include_router(program.build(storage))
    tasks = []
    result = {"records": {TASKS: tasks}, "assets": {}}

    with TestClient(app) as client:

        def get(url):
            response = client.get(url)
            response.raise_for_status()
            return response

        def asset(url):
            response = get(url)
            result["assets"][url] = [
                response.headers["content-type"],
                base64.b64encode(response.content).decode("ascii"),
            ]

        index = {task["id"]: task for task in get(TASKS).json()}
        for job in dict.fromkeys(task_ids):
            state = index[job]
            if state["phase"] != "ready" or state.get("knowledge"):
                raise ValueError(
                    "Only use local, unassessed extraction tasks without knowledge files."
                )
            task = {
                key: state[key]
                for key in ("id", "name", "version", "items", "pages", "phase")
            }
            version = task["version"]
            base = f"{TASKS}/{job}"
            items = base + "/items?version=" + version
            data = get(items).json()
            if data["reviews"] or data["results"] or data["outdated_extraction"]:
                raise ValueError(
                    "Expected a fresh extraction, without analysis or review data."
                )
            tasks.append(
                dict(
                    task,
                    offline=True,
                    knowledge=[],
                    versions=[version],
                    message="",
                    done=1,
                    total=1,
                )
            )
            result["records"][items] = data
            asset(base + "/source")
            asset(base + "/excel?version=" + version)
            for page in range(1, task["pages"] + 1):
                asset(f"{base}/page/{page}")
            for row in data["items"]:
                role = row.get("table_role")
                if (
                    row["kind"] in ("图", "公式")
                    or role == "section_figure"
                    or (role in ("section", "section_content") and "|" in row["text"])
                ):
                    asset(base + "/crop/" + quote(row["id"], safe=""))
            for table in program.read(storage / job / "program.json")["tables"]:
                url = base + "/tables/" + quote(table, safe="")
                result["records"][url] = get(url).json()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--storage", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("ids", nargs="+")
    args = parser.parse_args()
    path = args.out.resolve()
    if path.suffix.lower() != ".html":
        parser.error("Use a private .html output path.")
    payload = snapshot(args.storage, args.ids)
    subprocess.run(
        ["node", "scripts/build_program_snapshot.mjs", str(path)],
        input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        cwd=ROOT,
        check=True,
    )


if __name__ == "__main__":
    main()
