"""Dispatch independent persistent Codex CLI sessions for the V3 integration lead."""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import uuid

ROOT = Path(__file__).resolve().parents[1]
MODEL = "gpt-6.2-sol"
EFFORT = "xhigh"
BRANCH = "codex/reqpilotx-v3-product-convergence-specs"
BASE = "8d545da8ea4fc6e6930631eb3f5d55d3a81fd653"
ENGINE = "packages/engine/src/reqpilotx/application/extraction/"
COMMON = """
你是 ReqPilotX V3 的独立 Codex 会话。主控负责最终验收、合并与发布。不得派子 agent，不得操控其它会话。
从当前仓库根目录读取 AGENTS.md、docs/agents/domain.md、docs/active-context.md、
docs/specs-v3/07-r2-acceptance-and-next-steps.md。先核对 HEAD、分支和已有变更。其它并行会话各有自己的写入范围。
仅在分配的文件中工作，不暂存、不提交、不回滚、不切分支、不推送。需要公共接口时给出签名和接入点供主控集成。
不连接外部模型，不上传客户资料，不读取凭据或其它工程。使用自行创作的合成数据。严禁将现场原文、图像或文件名写入版本库。
程序负责原文、条目与定位，模型只分类和按授权材料分析。保留物理顺序、原文和锚点，冲突标待核。
绝不能按文件名、页码、案例编号、专用词或预期答案硬编码。先复现，补最小失败用例与反例，再修复并复跑。
结束时中文报告范围、文件、复现、验证命令和实际结果、未决风险，列出文档需要主控同步的事项。
"""
ROLES = {
    "A-clauses": """负责复合义务边界。仅可编辑 engine 提取目录下 program_text.py、program_items.py、
新增 program_obligations.py 和 tests/v3_gate/test_program_obligations.py。
优先处理同一句中的并列技术约束和流程决定、时限和独立禁令、条件说明内嵌的独立动作。
只有原字形和边界能互证才能拆分，并保留独立框、原有引用和条件。逗号、并列名词、单位、引文和单个动作的多个条件不可误拆。
与同版已有参数链接、表注对照，检验限制条件不会扩散。不能证实的保留原句并标待核。""",
    "B-scope": """负责状态与条件的引用关系。仅可编辑 engine 提取目录下 program_list_context.py、
program_clause_links.py 和 tests/v3_gate/test_program_branch_scope.py。
检查启动条件、状态定义、正文参数和跨页表行是否能双向回原文，特别是定义在上一页、动作在下一页的情况。
正文、图示、表格存在不同电源条件时保持原文冲突，不把更宽泛的条件自动写进另一条。
跨章节同名、近似前缀、两条同名表行、反向引用丢失均应有反例。已有引用应幂等且不重复。""",
    "C-workbench": """负责 /v3 工程审阅。只改 packages/workbench-ui/src/features/program/ 下源文件和测试。
实测上传后停在原文核对、跨页条件返回、待核定位、同版导出、按条目而非整表跳转，修复发现的真实缺陷。
重点看 1366×768 下的遮挡和滚动、长表、未决条件、键盘可用性。勿改离线 HTML。
运行 npm run typecheck 和 npm test -- packages/workbench-ui/src/features/program。
能在获准环境真实渲染时检查实际页面，不可用时必须说明。不得以 DOM 单测代替 Win11 实机。""",
    "D-acceptance": """独立验收。只读，不改代码、测试或 Git。核对本轮所有 diff 和新增文件；自行构造开发者没有提供的反例。
检查义务粒度、条件误挂、同节同名引用、跨页次序、程序与 UI / Excel 是否同源，不接受开发自证。
用 PYTHONPATH=apps/server/src:packages/engine/src:prototype python3 -B -m unittest discover -s tests/v3_gate -p 'test_program*.py'
以及 npm test -- packages/workbench-ui/src/features/program、npm run typecheck 实测。检查路径和现有未提交改动。
给出可复现缺陷与严重程度、退回项和可接收项，不能将局部覆盖当作整文 95%。不得审批合并、发布或提交。""",
}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def find_cli():
    options = [
        shutil.which("codex"),
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
        "/Applications/Codex.app/Contents/Resources/codex",
    ]
    return next(
        (x for x in options if x and Path(x).is_file() and os.access(x, os.X_OK)), None
    )


def command(cli, role, out):
    scope = "read-only" if role == "D-acceptance" else "workspace-write"
    return [
        cli,
        "exec",
        "--cd",
        str(ROOT),
        "--sandbox",
        scope,
        "--model",
        MODEL,
        "-c",
        f'model_reasoning_effort="{EFFORT}"',
        "--json",
        "--output-last-message",
        str(out),
        "-",
    ]


def execute(cli, role, folder, go, head):
    target = folder / role
    target.mkdir()
    out = target / "report.md"
    request = f"{role}。基线 {head}。提取目录为 {ENGINE}\n{COMMON}\n{ROLES[role]}"
    (target / "task.md").write_text(request, encoding="utf-8")
    receipt = dict(
        role=role,
        head=head,
        requested_model=MODEL,
        requested_effort=EFFORT,
        thread_id=None,
        phase="starting",
    )

    def update(**fields):
        receipt.update(fields)
        temp = target / "receipt.tmp"
        temp.write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temp.replace(target / "receipt.json")

    update()
    print(f"{role} 正在请求独立会话", flush=True)
    started = False
    with (target / "diagnostics.log").open("wb") as err:
        with subprocess.Popen(
            command(cli, role, out),
            cwd=ROOT,
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=err,
        ) as proc:
            proc.stdin.write(request)
            proc.stdin.close()
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("type") == "thread.started" and event.get("thread_id"):
                    tid = event["thread_id"]
                    update(thread_id=tid, phase="created")
                    print(f"{role} 会话 ID {tid}", flush=True)
                if event.get("type") == "turn.started" and receipt["thread_id"]:
                    started = True
                    update(phase="running")
                    if go is not None:
                        go.set()
            code = proc.wait()
    success = bool(started and code == 0 and out.is_file() and out.read_text().strip())
    update(phase="reported" if success else "failed", exit_code=code)
    print(
        role,
        "已交回报告，等待主控验收"
        if success
        else f"未成功，查看 {target}/diagnostics.log",
        flush=True,
    )
    return success


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", action="store_true", help="只检查基线并显示分工")
    parser.add_argument("--qa-only", action="store_true", help="仅运行只读验收")
    args = parser.parse_args()
    os.umask(0o077)
    cli = find_cli()
    if not cli:
        raise SystemExit("没有找到本机 Codex CLI。")
    if git("branch", "--show-current") != BRANCH or subprocess.call(
        ["git", "merge-base", "--is-ancestor", BASE, "HEAD"], cwd=ROOT
    ):
        raise SystemExit("当前分支与 PR #25 接续基线不一致，请由主控核对。")
    head = git("rev-parse", "HEAD")
    roles = list(ROLES)
    print(
        f"项目 {ROOT}\n基线 {head}\n指定 {MODEL} / {EFFORT}\n分工 "
        + ", ".join(roles[-1:] if args.qa_only else roles),
        flush=True,
    )
    if args.plan:
        for role in roles[-1:] if args.qa_only else roles:
            print(ROLES[role])
        return 0
    if subprocess.call([cli, "login", "status"], cwd=ROOT) != 0:
        raise SystemExit("Codex 当前未登录，未发送任务。")
    if not args.qa_only and git("status", "--porcelain", "--untracked-files=normal"):
        raise SystemExit("检测到未集成变更。先由主控核对，避免重复派工。")
    root = ROOT.parent / "V3-Session-Runs"
    root.mkdir(exist_ok=True)
    import fcntl

    with (root / "run.lock").open("a") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("本项目已有调度运行，未重复启动。") from None
        run = root / (
            dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        )
        run.mkdir()
        print(f"任务与回执 {run}", flush=True)
        if not args.qa_only:
            go = threading.Event()
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                first = pool.submit(execute, cli, roles[0], run, go, head)
                while not first.done() and not go.wait(0.3):
                    pass
                if not go.is_set() or (first.done() and not first.result()):
                    print("首个会话未能启动，后续开发没有发出。")
                    return 1
                rest = [
                    pool.submit(execute, cli, k, run, None, head) for k in roles[1:3]
                ]
                results = [x.result() for x in [first, *rest]]
            if not all(results) or git("rev-parse", "HEAD") != head:
                print("存在未交回任务或基线变化，请主控检查。")
                return 1
        return 0 if execute(cli, roles[-1], run, None, head) else 1


if __name__ == "__main__":
    sys.exit(main())
