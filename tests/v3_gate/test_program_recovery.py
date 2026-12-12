"""Provider contracts and recovery use synthetic documents and no network."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from reqpilotx_server.api.routers import program
from reqpilotx_server.application import program_analysis as ai
from reqpilotx_server.adapters.models import program_provider as provider

GO = {"provider": "go", "key": "test-only-key", "model": "deepseek-v4.1-flash"}


def response(data):
    return httpx.Response(
        200,
        json={
            "choices": [
                {"message": {"content": json.dumps(data)}, "finish_reason": "stop"}
            ]
        },
    )


def records(n):
    return {
        "items": [
            dict(id=str(i), page=1, kind="正文", text="传感器响应应低于 8 ms。")
            for i in range(n)
        ]
    }


def classified(start, stop):
    return response(
        {
            "rows": [
                dict(id=str(i), category="质量", reason="性能")
                for i in range(start, stop)
            ]
        }
    )


class RecoveryTest(TestCase):
    def setUp(self):
        self.enterContext(patch.object(provider, "pair_installed", return_value=False))
        self.cfg = ai.ModelConfig(**GO)
        self.saved = []
        self.results = {}
        self.progress = Mock()

    def execute(self, n=1):
        ai.run_analysis(
            records(n),
            self.cfg,
            [],
            self.results,
            lambda data: self.saved.append(set(data)),
            self.progress,
        )

    def test_go_headers_on_test_and_each_batch(self):
        with patch.object(
            provider.httpx,
            "post",
            side_effect=[response({"ok": True}), classified(0, 14), classified(14, 15)],
        ) as post:
            ai.invoke(ai.ModelConfig(**GO), "test", {})
            self.execute(15)
        headers = [c.kwargs["headers"] for c in post.call_args_list]
        self.assertEqual(headers[0].get("User-Agent"), "ReqPilotX/3.0")
        ids = [h.get("x-opencode-session") for h in headers]
        self.assertTrue(all(ids))
        self.assertNotEqual(ids[0], ids[1])
        self.assertEqual(ids[1], ids[2])
        self.assertNotIn(GO["key"], str(ids))

    @patch("time.sleep")
    def test_retries_only_failed_batch_without_partial_writes(self, sleep):
        replies = [
            classified(0, 14),
            httpx.ReadTimeout("private"),
            httpx.Response(503),
            classified(14, 15),
        ]
        with patch.object(provider.httpx, "post", side_effect=replies) as post:
            self.execute(15)
        self.assertEqual(len(self.results), 15)
        self.assertEqual(post.call_count, 4)
        self.assertEqual(post.call_args_list[1], post.call_args_list[3])
        self.assertEqual([len(x) for x in self.saved], [14, 15, 15])
        self.assertIn("自动重试", str(self.progress.call_args_list))
        self.assertNotIn("private", str(self.progress.call_args_list))
        self.assertGreaterEqual(sleep.call_count, 2)

    @patch("time.sleep")
    def test_timeout_budget_and_non_retryable_http(self, sleep):
        for err, count in [
            (httpx.ReadTimeout("private"), 3),
            (401, 1),
            (403, 1),
            (400, 1),
            (404, 1),
        ]:
            with self.subTest(err=err):
                reply = (
                    httpx.Response(err, text="private") if isinstance(err, int) else err
                )
                with (
                    patch.object(
                        provider.httpx, "post", side_effect=[reply] * 5
                    ) as post,
                    self.assertRaises(RuntimeError) as raised,
                ):
                    self.execute()
                self.assertEqual(post.call_count, count)
                self.assertNotIn("private", str(raised.exception))
                self.assertEqual(self.saved, [])

    def test_stop_during_retry_prevents_resubmission(self):
        def on_progress(title, done):
            if "自动重试" in title:
                raise program.Stopped

        self.progress.side_effect = on_progress
        with (
            patch.object(
                provider.httpx, "post", side_effect=httpx.ReadTimeout("timeout")
            ) as post,
            self.assertRaises(program.Stopped),
        ):
            self.execute()
        self.assertEqual(post.call_count, 1)
        self.assertFalse(self.saved)

    @patch("time.sleep")
    def test_model_test_recovers_from_timeout_and_uses_no_customer_data(self, sleep):
        with (
            TemporaryDirectory() as tmp,
            patch.object(
                provider.httpx,
                "post",
                side_effect=[httpx.ReadTimeout("private"), response({"ok": True})],
            ) as post,
        ):
            app = FastAPI()
            app.include_router(program.build(Path(tmp)))
            result = TestClient(app).post("/api/v3/test", json=GO)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(post.call_count, 2)
            self.assertEqual(post.call_args_list[0], post.call_args_list[1])
            self.assertEqual(
                json.loads(post.call_args.kwargs["json"]["messages"][1]["content"]),
                {"check": "ReqPilotX"},
            )
            self.assertNotIn(GO["key"], result.text)


class PairBoundary(TestCase):
    def test_local_pipe_preserves_session_and_retry_after_without_http_fallback(self):
        replies = [
            dict(error="http", status=429, retryAfter="7"),
            dict(content='{"rows":[{"id":"0","category":"质量","reason":"test"}]}'),
        ]
        with (
            patch.object(provider, "pair_installed", return_value=True),
            patch.object(provider.shutil, "which", return_value="/usr/bin/node"),
            patch.object(
                provider.subprocess,
                "run",
                side_effect=[Mock(stdout=json.dumps(r).encode()) for r in replies],
            ) as run,
            patch.object(
                provider.httpx,
                "post",
                side_effect=AssertionError("no provider fallback"),
            ),
            patch("time.sleep") as sleep,
        ):
            cfg = ai.ModelConfig(**GO)
            cfg.bind_task("job-synthetic")
            output = {}
            ai.run_analysis(
                records(1), cfg, [], output, lambda data: None, lambda *x: None
            )
            self.assertEqual(output["0"]["category"], "质量")
            self.assertIn("@pair/llm-provider", cfg.runtime)
            sleep.assert_called_once_with(7)
            self.assertEqual(run.call_count, 2)
            for call in run.call_args_list:
                self.assertNotIn(GO["key"], str(call.args))
                req = json.loads(call.kwargs["input"])
                self.assertEqual(req["session"], "job-synthetic")
                self.assertEqual(req["provider"], "go")
                self.assertEqual(req["key"], GO["key"])
                self.assertEqual(req["model"], GO["model"])
                self.assertNotIn(GO["key"], str(req["messages"]))

    def test_quota_retry_larger_than_budget_and_auth_errors_do_not_replay(self):
        for code in (401, 403, 429):
            with (
                self.subTest(code=code),
                patch.object(provider, "pair_installed", return_value=True),
                patch.object(provider.shutil, "which", return_value="/usr/bin/node"),
                patch.object(
                    provider.subprocess,
                    "run",
                    return_value=Mock(
                        stdout=json.dumps(
                            dict(
                                error="http",
                                status=code,
                                retryAfter="900",
                                message="secret",
                            )
                        ).encode()
                    ),
                ) as run,
                patch.object(
                    provider.httpx,
                    "post",
                    side_effect=AssertionError("no provider fallback"),
                ),
                self.assertRaises(RuntimeError) as raised,
            ):
                ai.run_analysis(
                    records(1),
                    ai.ModelConfig(**GO),
                    [],
                    {},
                    lambda data: None,
                    lambda *x: None,
                )
            self.assertEqual(run.call_count, 1)
            self.assertNotIn("secret", str(raised.exception))

    def test_installed_pair_from_multipart_upload_to_verified_excel(self):
        """Exercise Python → Node → installed PAIR → Pi, replacing only outbound fetch."""
        if not provider.pair_installed():
            self.skipTest("private PAIR archive is not staged in this checkout")
        import subprocess
        import pymupdf
        from io import BytesIO
        import openpyxl

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            trace = root / "calls.txt"
            preload = root / "loopback.mjs"
            preload.write_text(
                """
import { appendFileSync, existsSync } from 'node:fs';
const log = new URL('./calls.txt', import.meta.url);
globalThis.fetch = async (url, init) => {
  const input = JSON.parse(init.body);
  const session = new Headers(init.headers).get('x-opencode-session');
  if (!String(url).endsWith('/go/openai/v1/chat/completions') || !session) throw Error('unexpected route');
  const group = JSON.parse(input.messages.at(-1).content[0].text);
  const stage = group.check ? 'test' : group[0].evidence ? 'analysis' : 'classify';
  const first = !existsSync(log);
  appendFileSync(log, stage + ' ' + session + '\\n');
  if (first) throw new DOMException('timeout', 'TimeoutError');
  const content = stage === 'test' ? {ok:true} : {rows: group.map(x => stage === 'classify'
    ? {id:x.id, category:'质量',reason:'test'}
    : {id:x.id, status:'符合',reason:'test',ref:'K1',quote:'Output delay 30 ms'})};
  const frames = [{delta:{content:JSON.stringify(content)}},{delta:{},finish_reason:'stop'}];
  return new Response(frames.map(frame=>'data: '+JSON.stringify({choices:[{index:0,...frame}]})+'\\n\\n').join('')+'data: [DONE]\\n\\n',
      {headers:{'content-type':'text/event-stream'}});
};
""",
                encoding="utf-8",
            )
            real_run = subprocess.run

            def offline(command, **kwargs):
                self.assertEqual(command[1], str(provider.BRIDGE))
                return real_run(
                    [command[0], "--import", preload.as_uri(), command[1]], **kwargs
                )

            with pymupdf.open() as doc:
                doc.new_page().insert_text(
                    (42, 83), "Output delay shall not exceed 50 ms."
                )
                pdf = doc.tobytes()
            app = FastAPI()
            app.include_router(program.build(root))
            client = TestClient(app)
            with (
                patch.object(provider.subprocess, "run", side_effect=offline),
                patch("time.sleep"),
                patch.object(
                    provider.httpx, "post", side_effect=AssertionError("no fallback")
                ),
            ):
                self.assertEqual(
                    client.get("/api/v3/model-runtime").json()["pair"],
                    provider.PAIR_VERSION,
                )
                self.assertEqual(
                    client.post("/api/v3/test", json=GO).json(), {"ok": True}
                )
                job = client.post(
                    "/api/v3/tasks",
                    files={
                        "pdf": ("temp.pdf", pdf),
                        "knowledge": ("kb.txt", b"Output delay 30 ms"),
                    },
                ).json()
                base = "/api/v3/tasks/" + job["id"]
                client.post(base + "/run", json=GO)
                state = client.get("/api/v3/tasks").json()[0]
                self.assertEqual(state["phase"], "done", state["message"])
                result = client.get(base + "/items").json()
                self.assertIn("@pair/llm-provider", result["meta"]["runtime"])
                self.assertEqual(
                    next(iter(result["results"].values()))["status"], "符合"
                )
                wb = openpyxl.load_workbook(
                    BytesIO(client.get(base + "/excel").content)
                )
                self.assertEqual(wb["原文台账"]["H5"].value, "符合")
                client.post(base + "/run", json=GO)
            stages, sessions = zip(
                *(line.split() for line in trace.read_text().splitlines())
            )
            self.assertEqual(stages, ("test", "test", "classify", "analysis"))
            self.assertEqual(sessions[0], sessions[1])
            self.assertEqual(sessions[2], sessions[3])
            self.assertNotEqual(sessions[0], sessions[2])
            self.assertFalse(
                any(
                    GO["key"].encode() in p.read_bytes()
                    for p in (root / job["id"]).glob("*.json")
                )
            )
