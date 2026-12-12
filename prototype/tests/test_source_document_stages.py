import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from .runtime_isolation import activate_test_runtime
activate_test_runtime()
from app.application.agent_workflow import source_document_stages as stages
from app.application.agent_workflow.source_document_loop_jobs import SourceDocumentToolHost

ROOT = Path(__file__).resolve().parents[2]

class SourceDocumentStageTests(unittest.TestCase):
    def test_resume_route_accepts_flat_workbench_request(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api.routers import source_item_delivery
        from app.application.agent_workflow import source_document_loop_jobs as api

        app = FastAPI()
        app.include_router(source_item_delivery.build())
        path = source_item_delivery.ROOT.format(project_id='p', document_id='d') + '/extraction-loop/t/resume'
        with patch.object(api, '_resume_source_document_loop', return_value={'task_id': 't'}) as resume, TestClient(app) as client:
            response = client.post(path, json={'command_id': 'retry', 'goal': 'Continue the saved draft.'})
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(resume.call_args.args[:3], ('p', 'd', 't'))
        self.assertEqual(resume.call_args.args[3].command_id, 'retry')
        self.assertEqual(resume.call_args.kwargs, {})

    def setup_host(self, root, confirmed=False):
        workspace=root/'workspace';(workspace/'map').mkdir(parents=True)
        from .test_source_front_matter import FrontMatterTests
        mapping,_,_=FrontMatterTests().prepare()
        (workspace/'map/document-map.json').write_text(mapping.model_dump_json())
        meta={'source_sha256':mapping.source_sha256,'workflow_version':1,
              'request':{'require_map_confirmation':True},'analysis_policy':{'status':'SKIPPED','reason':'NO_INTERNAL_EVIDENCE'},
              'plugin_bundle_sha256':'a'*64}
        host=SourceDocumentToolHost(task_root=root,meta=meta,workspace=workspace,plugin_root=ROOT/'plugins/reqpilot',project_root=ROOT)
        pointer=stages.publish_stage(root,workspace,'compile-map',{'output_dir':'map'},mapping.source_sha256)
        if confirmed:(root/'map-confirmation.json').write_text(json.dumps({'map_sha256':mapping.artifact_sha256}))
        return host,pointer,mapping

    def test_map_is_readable_before_any_source_item_or_final_review(self):
        with TemporaryDirectory() as tmp:
            host,pointer,mapping=self.setup_host(Path(tmp))
            saved,artifact=stages.read_stage(Path(tmp),'MAP')
            self.assertEqual(saved['artifact_sha256'],mapping.artifact_sha256)
            self.assertEqual(artifact['nodes'][-1]['source_content'][0]['text'],mapping.nodes[-1].source_content[0].text)
            self.assertFalse((host.workspace/'review').exists())
            self.assertEqual(list(stages.stage_index(Path(tmp))),['MAP'])

    def test_scoped_feedback_accepts_current_items_before_review_is_open(self):
        from fastapi import Response
        from app.application.agent_workflow import source_document_loop_jobs as api

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            controls = root / "controls.json"
            controls.write_text('{"steering":[]}')
            job = SimpleNamespace(status=SimpleNamespace(value="RUNNING"), progress={})
            container = SimpleNamespace(jobs=SimpleNamespace(get=lambda _: job))
            stage = ({}, {"records": [{"source_record_id": "item-1"}]})
            with (
                patch.object(api, "_raw_existing", return_value=(container, root, {"latest_job_id": "job"})),
                patch.object(api, "_read", side_effect=lambda p: json.loads(p.read_text()) if p.exists() else {}),
                patch.object(api, "provider_task_supported", return_value=True),
                patch.object(api, "_public", return_value={}),
                patch.object(stages, "read_stage", return_value=stage),
            ):
                payload = api.LoopSteerRequestV1(command_id="feedback", feedback="Check the saved item.", source_item_ids=("item-1",))
                api.steer_source_document_loop("p", "d", "t", payload, Response())
                stale = payload.model_copy(update={"command_id": "stale", "source_item_ids": ("old-item",)})
                with self.assertRaisesRegex(api.ApplicationError, "所选条目已改变"):
                    api.steer_source_document_loop("p", "d", "t", stale, Response())
            self.assertEqual([entry["source_item_ids"] for entry in json.loads(controls.read_text())["steering"]], [["item-1"]])

    def test_continuation_allows_local_map_edit_before_items_exist(self):
        from app.application.agent_workflow.native_loop_tools import NativeLoopToolHost

        with TemporaryDirectory() as tmp:
            host, _, _ = self.setup_host(Path(tmp))
            host.meta["workflow_continuation"] = True
            path = host.workspace / "edit.json"
            path.write_text(json.dumps({"schema_version": "reqpilot-map-edit/v1", "nodes": [{"node_id": "main"}]}))
            request = {"operation": "compile-map", "arguments": {"map_dir": "map", "input": path.name}}
            with patch.object(NativeLoopToolHost, "invoke", return_value={"success": False}) as compile_map:
                host.invoke("reqpilot_run", request)
                compile_map.assert_called_once_with("reqpilot_run", request)
                compile_map.reset_mock()
                path.write_text(json.dumps({"schema_version": "reqpilot-map-decisions/v2", "nodes": []}))
                result = host.invoke("reqpilot_run", request)
                self.assertEqual(json.loads(result["content_items"][0]["text"])["status"], "SAVED_MAP_ALREADY_AVAILABLE")
                compile_map.assert_not_called()

    def test_next_item_batch_points_to_only_uncovered_map_requests(self):
        with TemporaryDirectory() as tmp:
            host, pointer, _ = self.setup_host(Path(tmp))
            (host.workspace / "map/scope-requests.json").write_text(json.dumps({
                "text_requests": [
                    {"scope_id": "text:done"},
                    {"scope_id": "text:pending", "source_content": [
                        {"page": 4, "is_title": True, "text": "1. 原文标题"},
                        {"page": 4, "text": "完整正文与其条件。"},
                    ]},
                ],
                "table_requests": [{"logical_table_scope_id": "active-table"}],
            }))
            (host.workspace / "baseline.json").write_text('{"covered_scope_ids":["text:done"]}')
            host._record_artifacts()
            self.assertEqual(host._next_item_batch({"MAP": pointer, "ITEMS": {"path": "baseline.json"}}), {
                "path": "map/scope-requests.json",
                "reads": [
                    {"scope_id": "text:pending", "json_pointer": "/text_requests/1", "records": [
                        {"content_ref": 0, "page": 4, "is_title": True, "text": "1. 原文标题"},
                        {"content_ref": 1, "page": 4, "is_title": False, "text": "完整正文与其条件。"},
                    ]},
                    {"scope_id": "active-table", "json_pointer": "/table_requests/0"},
                ],
            })

    def test_next_item_batch_keeps_large_scope_as_a_read_pointer(self):
        with TemporaryDirectory() as tmp:
            host, pointer, _ = self.setup_host(Path(tmp))
            (host.workspace / "map/scope-requests.json").write_text(json.dumps({
                "text_requests": [{"scope_id": "text:large", "source_content": [{"text": "原" * 15_000}]}],
                "table_requests": [],
            }))
            host._record_artifacts()
            self.assertEqual(host._next_item_batch({"MAP": pointer}), {
                "path": "map/scope-requests.json",
                "reads": [{"scope_id": "text:large", "json_pointer": "/text_requests/0"}],
            })

    def test_large_capture_returns_the_next_source_ir_without_an_artifact_read(self):
        with TemporaryDirectory() as tmp:
            host, _, _ = self.setup_host(Path(tmp))
            capture = {'status': 'CAPTURED', 'source_ir': 'ocr/source_ir.json',
                       'appended_node_count': 12, 'refs': [{'text': 'a' * 81000}]}
            response = json.loads(host._text(capture)['content_items'][0]['text'])
            self.assertEqual(response['result_status'], 'CAPTURED')
            self.assertEqual(response['source_ir'], 'ocr/source_ir.json')
            self.assertEqual(response['appended_node_count'], 12)
            self.assertIn('source_ir', response['top_level_keys'])
            self.assertEqual(json.loads((host.workspace / response['path']).read_text()), capture)

    def test_authoring_packet_that_fits_compact_json_stays_in_tool_response(self):
        with TemporaryDirectory() as tmp:
            host, _, _ = self.setup_host(Path(tmp))
            evidence = {"nodes": [{"ref": index, "text": "exact source", "page": 2}
                                  for index in range(1100)]}
            self.assertGreater(len(json.dumps(evidence, indent=2)), 80000)
            response = host._text(evidence)
            self.assertEqual(json.loads(response["content_items"][0]["text"]), evidence)

    def test_visual_repair_uses_the_pinned_original_when_source_is_omitted(self):
        from app.application.agent_workflow.native_loop_tools import NativeLoopToolHost

        with TemporaryDirectory() as tmp:
            host, _, _ = self.setup_host(Path(tmp))
            host.meta['source_path'] = 'source/original.pdf'
            arguments = {'source_ir': 'ocr/source_ir.json', 'input': 'inputs/repair.json', 'output_dir': 'fixed'}
            result = {'success': True, 'content_items': [{'type': 'inputText', 'text': '{}'}]}
            with patch.object(NativeLoopToolHost, 'invoke', return_value=result) as call:
                host.invoke('reqpilot_run', {'operation': 'revise-visual-text', 'arguments': arguments})
            self.assertEqual(call.call_args.args[1]['arguments'], {**arguments, 'source': 'source/original.pdf'})
            self.assertNotIn('source', arguments)

    def test_visual_repair_materializes_inline_changes_for_replay(self):
        from app.application.agent_workflow.native_loop_tools import NativeLoopToolHost

        with TemporaryDirectory() as tmp:
            host, _, _ = self.setup_host(Path(tmp))
            host.meta['source_path'] = 'source/original.pdf'
            changes = [{'ref': 3, 'text': '30 ms', 'reason': 'Checked original PDF.'}]
            result = {'success': True, 'content_items': [{'type': 'inputText', 'text': '{}'}]}
            with patch.object(NativeLoopToolHost, 'invoke', return_value=result) as call:
                host.invoke('reqpilot_run', {'operation': 'revise-visual-text', 'arguments': {
                    'source_ir': 'ocr/source_ir.json', 'changes': changes,
                }})
            arguments = call.call_args.args[1]['arguments']
            self.assertNotIn('changes', arguments)
            self.assertEqual(arguments['source'], 'source/original.pdf')
            self.assertEqual(json.loads((host.workspace / arguments['input']).read_bytes()), {'changes': changes})
            self.assertTrue(arguments['output_dir'].startswith('revise-visual-text-'))

    def test_unconfirmed_map_and_empty_knowledge_do_not_run_dependent_tools(self):
        with TemporaryDirectory() as tmp:
            host,_,_=self.setup_host(Path(tmp))
            with patch('app.application.agent_workflow.native_loop_tools.subprocess.run') as run:
                blocked=host.invoke('reqpilot_run',{'operation':'compile-items','arguments':{'map_dir':'map'}})
                skipped=host.invoke('reqpilot_run',{'operation':'analysis-packet','arguments':{}})
            self.assertEqual(json.loads(blocked['content_items'][0]['text'])['status'],'WAITING_FOR_MAP_CONFIRMATION')
            self.assertEqual(json.loads(skipped['content_items'][0]['text'])['status'],'SKIPPED')
            run.assert_not_called()

    def test_confirmation_must_match_the_map_actually_used(self):
        with TemporaryDirectory() as tmp:
            host,_,mapping=self.setup_host(Path(tmp),confirmed=True)
            changed=host.workspace/'old';changed.mkdir()
            value=mapping.model_dump(mode='json');value['artifact_sha256']='b'*64
            (changed/'document-map.json').write_text(json.dumps(value))
            with patch('app.application.agent_workflow.native_loop_tools.subprocess.run') as run:
                result=host.invoke('reqpilot_run',{'operation':'compile-items','arguments':{'map_dir':'old'}})
            self.assertEqual(json.loads(result['content_items'][0]['text'])['status'],'WAITING_FOR_MAP_CONFIRMATION')
            run.assert_not_called()

    def test_stage_content_tampering_and_cross_source_publication_are_rejected(self):
        with TemporaryDirectory() as tmp:
            host,pointer,mapping=self.setup_host(Path(tmp))
            with self.assertRaisesRegex(ValueError,'another original'):
                stages.publish_stage(Path(tmp),host.workspace,'compile-map',{'output_dir':'map'},'b'*64)
            (host.workspace/'map/document-map.json').write_text('{}')
            # The producer can reuse its output directory without changing a
            # saved stage. Only mutation of the registered snapshot is tampering.
            self.assertEqual(stages.read_stage(Path(tmp),'MAP')[0]['artifact_sha256'],mapping.artifact_sha256)
            (host.workspace/pointer['path']).write_text('{}')
            with self.assertRaisesRegex(ValueError,'changed after publication'):
                stages.read_stage(Path(tmp),'MAP')

    def test_analysis_branch_is_explicit_and_does_not_invent_an_attempt(self):
        self.assertEqual(stages.analysis_policy({})['status'],'SKIPPED')
        self.assertEqual(stages.analysis_policy({'evidence_catalog':{'e1':{}}})['status'],'AVAILABLE')
        self.assertEqual(stages.analysis_policy({'documents':[{}]},'SKIP')['reason'],'USER_SKIPPED')


class CompiledStagePairTests(unittest.TestCase):
    """Exercise production compilers, stage reads/API and briefs with a real PDF."""
    def setUp(self):
        from argparse import Namespace
        from copy import deepcopy
        from .test_plugin_workbench import make_fixture, item_decisions, artifact_tools, write
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root/'workspace'
        self.workspace.mkdir()
        self.source, capture, decisions = make_fixture(self.workspace/'fixture')
        self.maps, self.items = {}, {}
        for suffix in ('a', 'b'):
            chosen = deepcopy(decisions)
            if suffix == 'b':
                # Same source, independently compiled valid Map with different
                # structure identities; do not forge an artifact hash.
                chosen['nodes'][0]['node_id'] = 'main-b'
                for node in chosen['nodes'][1:]:
                    node['parent_id'] = 'main-b'
            inputs = self.workspace/f'map-{suffix}-input.json'
            write(inputs, chosen)
            output = self.workspace/f'map-{suffix}'
            artifact_tools.compile_map(Namespace(source=self.source, source_ir=capture/'source_ir.json', input=inputs, output_dir=output))
            self.maps[suffix] = json.loads((output/'document-map.json').read_text())
            inputs = self.workspace/f'items-{suffix}-input.json'
            write(inputs, item_decisions(output))
            result = self.workspace/f'items-{suffix}'
            artifact_tools.compile_items(Namespace(map_dir=output, input=inputs, baseline_dir=None, output_dir=result))
            self.items[suffix] = json.loads((result/'source-requirement-baseline.json').read_text())
        self.sha = self.maps['a']['source_sha256']
        self.assertEqual(len(self.items['a']['records']), 8)
        self.assertNotEqual(self.maps['a']['artifact_sha256'], self.maps['b']['artifact_sha256'])
        self.meta = {'source_sha256': self.sha, 'workflow_version': 1,
            'task_id': 'loop-'+'a'*32, 'origin': 'USER_REQUEST',
            'project_id': 'p', 'document_id': 'd',
            'request': {'require_map_confirmation': False, 'goal': 'Prepare source-faithful items.'},
            'plugin_bundle_sha256': 'a'*64}
        (self.root/'task.json').write_text(json.dumps(self.meta))
        self.host = SourceDocumentToolHost(task_root=self.root, meta=self.meta,
            workspace=self.workspace, plugin_root=ROOT/'plugins/reqpilot', project_root=ROOT)
        self.host.set_task_context(goal=self.meta['request']['goal'], origin='USER_REQUEST', mode='SOURCE')

    def publish(self, stage, suffix):
        return stages.publish_stage(self.root, self.workspace, 'compile-'+stage,
            {'output_dir': f'{stage}-{suffix}'}, self.sha)

    def test_full_workflow_runs_batches_from_committed_coverage_after_interruption(self):
        from unittest.mock import Mock
        from reqpilotx_server.adapters.agents.provider_tool_loop import ProviderToolLoopDriver, TRANSPORT_KIND
        from reqpilotx_server.application.agent_workflow import source_document_item_batches
        from app.application.agent_workflow import source_document_loop_jobs as jobs
        from reqpilotx_server.ports.job_queue import NonRetryableJobError
        from tests.test_provider_tool_loop import FakeCompletions, final_choice, tool_choice

        self.meta.update(runtime_kind=TRANSPORT_KIND, latest_job_id="batch-job",
                         source_path=str(self.source.relative_to(self.workspace)))
        self.meta["request"]["full_workflow"] = True
        (self.root/"task.json").write_text(json.dumps(self.meta))
        (self.root/"controls.json").write_text('{"steering":[]}')
        decisions = json.loads((self.workspace/"items-a-input.json").read_bytes())
        calls = []
        control = {"cancelled": False, "interrupt_after_save": True, "invalid": False, "needs_map": True}
        context = Mock()
        context.cancellation_requested.side_effect = lambda: control["cancelled"]

        def heartbeat(*, progress):
            if control["interrupt_after_save"] and progress["message"].startswith("已保存"):
                control["cancelled"] = True

        context.heartbeat.side_effect = heartbeat
        fake = FakeCompletions([])

        def complete(**kwargs):
            messages = kwargs["messages"]
            packet = json.loads(messages[1]["content"]) if messages[1]["content"].startswith("{") else {}
            if packet.get("execution_mode") != "SOURCE_DOCUMENT_ITEM_BATCH":
                if control["needs_map"]:
                    control["needs_map"] = False
                    arguments = {"operation": "compile-map", "arguments": {
                        "source_ir": "fixture/capture/source_ir.json",
                        "input": "map-a-input.json", "output_dir": "initial-model-map",
                    }}
                    return {"model": kwargs["model"], **tool_choice("map", "reqpilot_run", json.dumps(arguments))}
                return {"model": kwargs["model"], **final_choice("Continue to decomposition")}
            self.assertEqual([message["role"] for message in messages], ["system", "user"])
            scope_ids = packet["files"]["batch.json"]["scope_ids"]
            calls.append(scope_ids)
            selected = {
                "schema_version": decisions["schema_version"],
                "text_decisions": [item for item in decisions["text_decisions"] if item["scope_id"] in scope_ids],
                "table_decisions": [item for item in decisions["table_decisions"] if item["logical_table_scope_id"] in scope_ids],
            }
            if "technical-test" in scope_ids:
                self.assertIn("text:s6", scope_ids)
                self.assertIn("## Choose the business unit", messages[0]["content"])
                self.assertTrue(any("cells" in scope["fragments"][0] for name, evidence in packet["files"].items()
                                    if name.startswith("node-") for scope in evidence["scopes"] if "fragments" in scope))
            if control["invalid"]:
                from copy import deepcopy
                selected = deepcopy(selected)
                span = next(item["items"][0]["text_spans"][0] for item in selected["text_decisions"] if item["items"])
                span["end_offset"] -= 3
            return {"model": kwargs["model"], **final_choice(json.dumps(selected))}

        fake.create = complete
        driver = ProviderToolLoopDriver("opencode-go", "synthetic-model", fake.client)
        job = SimpleNamespace(job_id="batch-job", aggregate_id="d", payload={
            "project_id": "p", "task_id": self.meta["task_id"], "application_entrypoint": jobs.ENTRYPOINT,
            "phase": "INITIAL_SOURCE", "goal": "Read the invented PDF", "origin": "USER_REQUEST",
        })
        with (
            patch.object(jobs, "_raw_existing", return_value=(SimpleNamespace(settings=SimpleNamespace()), self.root, self.meta)),
            patch("app.application.agent_workflow.native_loop_capabilities.native_loop_plugin_for_job", return_value=self.host.plugin_root),
            patch.object(jobs, "SourceDocumentToolHost", return_value=self.host),
            patch.object(jobs, "build_provider_tool_loop_driver", return_value=driver),
            patch.object(source_document_item_batches, "_MAX_BATCH_NODES", 4),
            patch.object(source_document_item_batches, "_MAX_PARALLEL_BATCHES", 1),
        ):
            interrupted = jobs.run_durable_source_document_loop(job, context)
            self.assertEqual(interrupted["status"], "INTERRUPTED")
            self.assertEqual(len(calls), 1)
            first, first_output = stages.read_stage(self.root, "ITEMS")
            self.assertEqual(set(first_output["covered_scope_ids"]), set(calls[0]))

            control.update(cancelled=False, interrupt_after_save=False, invalid=True)
            with self.assertRaises(NonRetryableJobError) as failed:
                jobs.run_durable_source_document_loop(job, context)
            self.assertEqual(failed.exception.error_code, "source_item_batch_validation_failed")
            self.assertEqual(stages.read_stage(self.root, "ITEMS")[0], first)
            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[1], calls[2])
            self.assertTrue(set(calls[0]).isdisjoint(calls[1]))

            control["invalid"] = False
            resumed = jobs.run_durable_source_document_loop(job, context)

        self.assertEqual(resumed["status"], "NEEDS_CONTINUATION")
        self.assertEqual(calls[3:], [calls[1]])
        _, final = stages.read_stage(self.root, "ITEMS")
        self.assertEqual(len(final["records"]), 8)
        self.assertEqual(set(final["covered_scope_ids"]), set(calls[0] + calls[1]))
        self.assertEqual(final["predecessor_artifact_sha256"], first["artifact_sha256"])
        producers = [json.loads(line) for line in (self.root/"producer-events.jsonl").read_text().splitlines()]
        self.assertEqual([event["operation"] for event in producers], ["compile-map", "compile-items", "compile-items"])
        self.assertEqual([event["structured_stage"]["scope_ids"] for event in producers[1:]], calls[:2])

    def test_batch_compiler_expands_single_bom_ownership_decision(self):
        from argparse import Namespace
        from jsonschema import Draft202012Validator
        from reqpilotx_server.application.agent_workflow import source_document_item_batches as batches
        from .test_plugin_workbench import artifact_tools, item_decisions, make_fixture, write

        source, capture, mapping = make_fixture(self.workspace / "mixed-fixture", mixed_bom=True)
        map_dir = self.workspace / "mixed-map"
        map_input = self.workspace / "mixed-map-input.json"
        write(map_input, mapping)
        artifact_tools.compile_map(Namespace(source=source, source_ir=capture / "source_ir.json",
            input=map_input, output_dir=map_dir))
        self.meta["source_sha256"] = mapping["source_sha256"]
        write(self.root / "task.json", self.meta)
        self.host._record_artifacts()
        stages.publish_stage(self.root, self.workspace, "compile-map", {"output_dir": "mixed-map"}, mapping["source_sha256"])
        batch = batches.next_source_item_batch(self.host, stages.stage_index(self.root))
        table_scope = next(item for _, packet in batch.files for item in packet["scopes"]
                           if "logical_table_scope_id" in item)
        self.assertEqual(table_scope["source_content_from"], "text:s6")
        self.assertNotIn("source_content", table_scope)

        candidate = item_decisions(map_dir)
        candidate.pop("source_sha256")
        candidate.pop("document_map_artifact_sha256")
        text = next(item for item in candidate["text_decisions"] if item["scope_id"] == "text:s6")
        lead = text["items"].pop()["text_spans"][0]
        table = candidate["table_decisions"][0]
        table["records"] = [{
            "record_key": "complete-bom", "source_form": "TABLE_BRANCH", "label": "Product BOM",
            "row_groups": [{"fragment_ref": 0, "row_start": 1, "row_end": 3}],
            "owning_text_spans": [lead], "requirementness": "REQUIREMENT",
            "requirement_kinds": ["CONSTRAINT"], "confidence": 0.95,
            "decision_summary": "The lead governs both component rows.", "reason_codes": ["whole_bom"],
        }]
        schema = self.host._run("schemas", {})["ItemDecisionsRequest"]
        Draft202012Validator(batches._batch_schema(schema, batch)).validate(candidate)
        decisions = batches._validate_batch_decisions(candidate, batch)
        self.assertNotIn("table_owned_spans", text)
        expanded = next(item for item in decisions["text_decisions"] if item["scope_id"] == "text:s6")
        self.assertEqual(expanded["table_owned_spans"], [
            {"logical_table_scope_id": "technical-test", "record_key": "complete-bom", "text_span": lead},
        ])
        path = self.workspace / "mixed-items-input.json"
        output = self.workspace / "mixed-items"
        write(path, decisions)
        artifact_tools.compile_items(Namespace(map_dir=map_dir, input=path, baseline_dir=None, output_dir=output))
        baseline = json.loads((output / "source-requirement-baseline.json").read_bytes())
        mixed, = [record for record in baseline["records"] if record["node_id"] == "s6"]
        self.assertEqual(mixed["text_bindings"][0]["text"], "The valve module shall contain the following parts.")
        self.assertEqual([(part["row_start"], part["row_end"]) for part in mixed["table_fragments"]], [(1, 3)])

    def get(self, stage, **kwargs):
        from app.application.agent_workflow import source_document_loop_jobs as api
        with patch.object(api, '_raw_existing', return_value=(None, self.root, self.meta)):
            return api.get_source_document_stage('p', 'd', self.meta['task_id'], stage,
                SimpleNamespace(headers={}), **kwargs)

    def test_items_before_map_are_saved_then_uniquely_paired_when_map_arrives(self):
        saved = self.publish('items', 'a')
        self.assertFalse(saved['current'])
        self.assertEqual(saved['retention_reason'], 'MAP_NOT_REGISTERED')
        self.assertEqual(stages.stage_index(self.root), {})
        self.assertEqual(self.host.task_brief()['work_state'], 'SOURCE_TO_MAP')
        brief = self.host.task_brief()
        self.assertEqual(brief['retained_stage_artifacts'][0]['artifact_sha256'], saved['artifact_sha256'])
        self.assertEqual(brief['retained_stage_artifacts'][0]['retention_reason'], 'MAP_NOT_REGISTERED')
        from app.application.agent_workflow.native_task_brief import render_task_goal
        self.assertIn('非当前阶段', render_task_goal(brief['current_request'], origin='USER_REQUEST', brief=brief))
        explicit = self.get('ITEMS', artifact_sha256=saved['artifact_sha256'])
        self.assertEqual(explicit['total'], 8)
        self.assertFalse(explicit['current'])
        self.publish('map', 'a')
        self.assertEqual(self.get('ITEMS')['pairing_status'], 'PAIRED')
        self.assertEqual(self.host.task_brief()['work_state'], 'ITEMS_SAVED')

    def test_old_map_items_cannot_replace_current_map_pair_but_remain_readable(self):
        from app.application.errors import ApplicationError
        self.publish('map', 'a'); original = self.publish('items', 'a')
        self.publish('map', 'b')
        late = self.publish('items', 'a')
        self.assertEqual(late['retention_reason'], 'MAP_MISMATCH')
        self.assertFalse(late['current'])
        self.assertEqual(list(stages.stage_index(self.root)), ['MAP'])
        with self.assertRaises(ApplicationError) as caught:
            self.get('ITEMS')
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.host.task_brief()['work_state'], 'MAP_SAVED')
        self.assertEqual([item['stage'] for item in self.host.task_brief()['saved_artifacts']], ['MAP'])
        retained = self.get('ITEMS', artifact_sha256=original['artifact_sha256'])
        self.assertEqual(retained['total'], 8)
        self.assertEqual(retained['map_sha256'], self.maps['a']['artifact_sha256'])
        self.assertEqual(retained['retention_reason'], 'MAP_MISMATCH')
        historical_map = self.get('MAP', artifact_sha256=self.maps['a']['artifact_sha256'])
        self.assertFalse(historical_map['current'])
        self.publish('items', 'b')
        self.publish('items', 'a')
        self.assertEqual(self.get('ITEMS')['artifact_sha256'], self.items['b']['artifact_sha256'])
        from app.application.agent_workflow.source_document_loop_jobs import _public
        public = _public(SimpleNamespace(), self.root, self.meta)
        self.assertEqual([p['stage'] for p in public['stages']], ['MAP', 'ITEMS'])
        self.assertTrue(all(p['current'] for p in public['stages']))
        self.assertEqual(len(public['retained_stages']), 2)

    def test_multiple_items_for_unregistered_map_are_not_arbitrarily_selected(self):
        from argparse import Namespace
        from .test_plugin_workbench import artifact_tools, write
        decisions = json.loads((self.workspace/'items-a-input.json').read_text())
        decisions['text_decisions'][1]['items'][0]['decision_summary'] = 'Independent review retains the complete customer obligation.'
        inputs = self.workspace/'items-alternate-input.json'; write(inputs, decisions)
        output = self.workspace/'items-alternate'
        artifact_tools.compile_items(Namespace(map_dir=self.workspace/'map-a', input=inputs, baseline_dir=None, output_dir=output))
        first = self.publish('items', 'a'); second = self.publish('items', 'alternate')
        self.assertNotEqual(first['artifact_sha256'], second['artifact_sha256'])
        self.publish('map', 'a')
        self.assertEqual(list(stages.stage_index(self.root)), ['MAP'])
        self.assertEqual({p['retention_reason'] for p in stages.stage_inventory(self.root)['retained']}, {'UNSELECTED'})
        chosen = self.publish('items', 'a')
        self.assertTrue(chosen['current'])
        self.assertEqual(self.get('ITEMS')['artifact_sha256'], first['artifact_sha256'])
        self.assertEqual(len(stages.stage_inventory(self.root)['retained']), 1)

    def test_saved_versions_survive_output_reuse_and_exact_retries_do_not_grow_history(self):
        import shutil
        mapping = self.publish('map', 'a'); items = self.publish('items', 'a')
        before = stages.stage_inventory(self.root)
        self.assertEqual(self.publish('items', 'a')['stage_version_id'], items['stage_version_id'])
        self.assertEqual(stages.stage_inventory(self.root), before)
        # Reusing producer directories cannot rewrite published bytes or table cells.
        shutil.rmtree(self.workspace/'map-a'); shutil.rmtree(self.workspace/'items-a')
        self.assertEqual(self.get('MAP')['artifact_sha256'], mapping['artifact_sha256'])
        records = self.get('ITEMS')['rows']
        self.assertEqual([r['source_record_id'] for r in records], [r['source_record_id'] for r in self.items['a']['records']])
        self.assertIn('Apply 12 V', next(r['source_text'] for r in records if r['label'] == 'Response'))

    def test_derived_stages_bind_to_their_inputs_and_preserve_exact_history(self):
        from shutil import rmtree
        from app.application.agent_workflow import source_requirement_baseline as core
        from app.application.agent_workflow.source_item_analysis import build_source_item_analysis_packet, compile_source_item_assessments
        from app.application.agent_workflow.source_item_decomposition import compile_source_item_decomposition
        from .test_source_item_analysis import catalog, decision

        baseline = core.SourceRequirementBaselineArtifactV1.model_validate(self.items['a'])
        mapping = core.DocumentMapArtifactV1.model_validate(self.maps['a'])
        tables = json.loads((self.workspace/'items-a/table-previews.json').read_text())
        parent_id = next(record.source_record_id for record in baseline.records if record.requirement_display_id)

        def decomposition(reason, name):
            artifact = compile_source_item_decomposition(baseline, [
                {'source_item_id': parent_id, 'action': 'KEEP', 'reason': reason},
            ], table_previews=tables, authorized_source_item_ids=[parent_id])
            output = self.workspace/name
            output.mkdir()
            (output/'source-item-decomposition.json').write_text(json.dumps(artifact))
            saved = stages.publish_stage(self.root, self.workspace, 'compile-decomposition',
                {'output_dir': name, 'baseline_dir': 'items-a'}, self.sha)
            return artifact, saved

        original, derivation = decomposition('保留完整义务。', 'decomposition-a')
        self.assertEqual(derivation['retention_reason'], 'MAP_NOT_REGISTERED')
        packet = build_source_item_analysis_packet(mapping, baseline, tables, catalog(),
            decomposition=original, selected_unit_ids=[parent_id])
        artifact = compile_source_item_assessments(packet, {'decisions': [decision(parent_id, 'PENDING_EVIDENCE')]})
        output = self.workspace/'assessment-a'
        inputs = output/'analysis-source'
        inputs.mkdir(parents=True)
        for path, data in ((output/'source-item-assessments.json', artifact), (output/'analysis-packet.json', packet),
            (inputs/'source-requirement-baseline.json', self.items['a']), (inputs/'table-previews.json', tables),
            (inputs/'source-item-decomposition.json', original)):
            path.write_text(json.dumps(data))
        assessed = stages.publish_stage(self.root, self.workspace, 'compile-assessments', {'output_dir': 'assessment-a'}, self.sha)
        self.assertFalse(assessed['current'])
        self.publish('map', 'a'); self.publish('items', 'a')
        self.assertEqual(list(stages.stage_index(self.root)), ['MAP', 'ITEMS', 'DECOMPOSITION', 'ASSESSMENT'])

        split = self.get('DECOMPOSITION')
        self.assertEqual(split['rows'][0]['action'], 'KEEP')
        self.assertTrue(split['rows'][0]['scope_reviewed'])
        result = self.get('ASSESSMENT')
        row = next(row for row in result['rows'] if row['unit_id'] == parent_id)
        self.assertEqual(row['evidence'][0]['quote'], '4 mA at 12 V and 25 C')
        self.assertNotIn('The measured standby current', json.dumps(result))
        self.assertTrue(any(row['decision'] is None for row in result['rows']))

        decomposition('复核后保留整条。', 'decomposition-b')
        self.assertNotIn('ASSESSMENT', stages.stage_index(self.root))
        rmtree(output)
        historical = self.get('ASSESSMENT', stage_version_id=assessed['stage_version_id'])
        self.assertEqual(historical['retention_reason'], 'DECOMPOSITION_MISMATCH')
        self.assertEqual(historical['baseline_sha256'], baseline.artifact_sha256)
        self.assertEqual(historical['rows'], result['rows'])

    def test_legacy_mismatched_index_is_filtered_on_read_and_migrated_without_loss(self):
        import hashlib
        def legacy(stage, suffix):
            filename = stages._FILENAMES[stage]
            directory = ('map-' if stage == 'MAP' else 'items-')+suffix
            path = self.workspace/directory/filename
            data = json.loads(path.read_text())
            pointer = {'stage': stage, 'source_sha256': self.sha,
                'artifact_sha256': data['artifact_sha256'], 'file_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                'path': str(path.relative_to(self.workspace)),
                'map_sha256': data['artifact_sha256'] if stage == 'MAP' else data['document_map_artifact_sha256'],
                'count': len(data['nodes'] if stage == 'MAP' else data['records'])}
            if stage == 'ITEMS':
                tables = path.parent/'table-previews.json'
                pointer['table_previews'] = {'path': str(tables.relative_to(self.workspace)),
                    'sha256': hashlib.sha256(tables.read_bytes()).hexdigest()}
            return pointer
        raw = {'MAP': legacy('MAP', 'b'), 'ITEMS': legacy('ITEMS', 'a')}
        index = self.root/'stage-results.json'; index.write_text(json.dumps(raw))
        untouched = index.read_bytes()
        self.assertEqual(list(stages.stage_index(self.root)), ['MAP'])
        self.assertEqual(self.host.task_brief()['work_state'], 'MAP_SAVED')
        explicit = self.get('ITEMS', artifact_sha256=self.items['a']['artifact_sha256'])
        self.assertFalse(explicit['current'])
        self.assertEqual(index.read_bytes(), untouched)
        self.publish('items', 'b')
        retained = self.get('ITEMS', artifact_sha256=self.items['a']['artifact_sha256'])
        self.assertFalse(retained['current'])
        self.assertEqual(retained['total'], 8)
        pointer = next(p for p in stages.stage_inventory(self.root)['retained'] if p['stage'] == 'ITEMS')
        self.assertTrue(pointer['path'].startswith('.stage-artifacts/'))
        # Both same-source Map mismatch and impossible cross-source legacy pair
        # stay out of current, even when Map hash strings happen to match.
        raw['ITEMS']['map_sha256'] = raw['MAP']['map_sha256']
        raw['ITEMS']['source_sha256'] = 'f'*64
        index.write_text(json.dumps(raw))
        self.assertEqual(list(stages.stage_index(self.root)), ['MAP'])

    def test_source_pinning_rejects_another_real_original_without_changing_saved_stages(self):
        from argparse import Namespace
        from .test_plugin_workbench import make_fixture, artifact_tools, write
        self.publish('map', 'a')
        before = stages.stage_inventory(self.root)
        source, capture, decisions = make_fixture(self.workspace/'other-source')
        inputs = self.workspace/'other-map-input.json'; write(inputs, decisions)
        output = self.workspace/'map-other'
        artifact_tools.compile_map(Namespace(source=source, source_ir=capture/'source_ir.json', input=inputs, output_dir=output))
        foreign = json.loads((output/'document-map.json').read_text())['source_sha256']
        self.assertNotEqual(foreign, self.sha)
        with self.assertRaisesRegex(ValueError, 'bound to another original'):
            stages.publish_stage(self.root, self.workspace, 'compile-map', {'output_dir': 'map-other'}, foreign)
        self.assertEqual(stages.stage_inventory(self.root), before)

    def test_concurrent_stage_registration_retains_all_outputs_and_has_only_a_matching_pair(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        barrier = Barrier(4)
        def publish(pair):
            barrier.wait(timeout=10)
            return self.publish(*pair)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(publish, [('map', 'a'), ('items', 'a'), ('map', 'b'), ('items', 'b')]))
        inventory = stages.stage_inventory(self.root)
        all_versions = [*inventory['current'].values(), *inventory['retained']]
        self.assertEqual(len(all_versions), 4)
        self.assertEqual({p['stage_version_id'] for p in all_versions}, {p['stage_version_id'] for p in results})
        self.assertEqual(inventory['current']['MAP']['map_sha256'], inventory['current']['ITEMS']['map_sha256'])
        self.assertTrue(self.get('ITEMS')['current'])

    def test_failed_current_index_write_keeps_old_pair_and_retry_recovers_saved_candidate(self):
        from reqpilotx_server.adapters.agents import native_task_runtime as native_loop_driver
        self.publish('map', 'a'); self.publish('items', 'a')
        write_json = native_loop_driver._write_json
        def interrupted(path, value):
            if path == self.root/'stage-results.json':
                raise OSError('simulated interruption before current index replacement')
            return write_json(path, value)
        with patch.object(native_loop_driver, '_write_json', side_effect=interrupted):
            with self.assertRaisesRegex(OSError, 'simulated interruption'):
                self.publish('map', 'b')
        self.assertEqual(self.get('ITEMS')['artifact_sha256'], self.items['a']['artifact_sha256'])
        self.assertEqual(len(stages.stage_inventory(self.root)['retained']), 1)
        self.assertFalse(self.get('MAP', artifact_sha256=self.maps['b']['artifact_sha256'])['current'])
        self.publish('map', 'b')
        self.assertEqual(list(stages.stage_index(self.root)), ['MAP'])
        self.assertEqual(len(stages.stage_inventory(self.root)['retained']), 2)
        self.assertFalse(list((self.workspace/'.stage-artifacts').glob('.pending-*')))

    def test_real_native_tool_compiles_and_reports_retained_output_without_failing(self):
        self.publish('map', 'b')
        result = self.host.invoke('reqpilot_run', {'operation': 'compile-items',
            'arguments': {'map_dir': 'map-a', 'input': 'items-a-input.json', 'output_dir': 'host-items-a'}})
        self.assertTrue(result['success'], result)
        compiled = json.loads(result['content_items'][0]['text'])
        self.assertEqual(compiled['stage_result']['retention_reason'], 'MAP_MISMATCH')
        self.assertFalse(compiled['stage_result']['current'])
        self.assertEqual(compiled['source_item_count'], 8)
        self.assertEqual(compiled['stage_artifact_sha256'], self.items['a']['artifact_sha256'])
        retained = next(p for p in stages.stage_inventory(self.root)['retained'] if p['stage'] == 'ITEMS')
        readable = self.host.invoke('reqpilot_read', {'path': retained['path'], 'json_pointer': '/records/0/source_display_id'})
        self.assertTrue(readable['success'], readable)
        self.assertEqual(self.host.task_brief()['work_state'], 'MAP_SAVED')
        brief = self.host.task_brief()
        self.assertEqual(brief['saved_artifacts'][0]['producer_path'], 'map-b/document-map.json')
        self.assertEqual(brief['saved_artifacts'][0]['path_role'], 'READABLE_STAGE_SNAPSHOT')
        from app.application.agent_workflow.native_task_brief import render_task_goal
        self.assertIn('不能把阶段快照目录当成完整编制包', render_task_goal(brief['current_request'], origin='USER_REQUEST', brief=brief))

    def test_real_router_binds_historical_stage_query_and_does_not_change_current(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api.errors import application_error_handler
        from app.api.routers import source_item_delivery
        from app.application.errors import ApplicationError
        from app.application.agent_workflow import source_document_loop_jobs as api
        self.publish('map', 'a'); saved = self.publish('items', 'a'); self.publish('map', 'b')
        app = FastAPI()
        app.add_exception_handler(ApplicationError, application_error_handler)
        app.include_router(source_item_delivery.build())
        route = source_item_delivery.ROOT + '/extraction-loop/{task_id}/stages/{stage}'
        query = app.openapi()['paths'][route]['get']['parameters']
        self.assertTrue({'artifact_sha256', 'stage_version_id'} <= {p['name'] for p in query if p['in'] == 'query'})
        url = route.format(project_id='p', document_id='d', task_id=self.meta['task_id'], stage='ITEMS')
        with patch.object(api, '_raw_existing', return_value=(None, self.root, self.meta)), TestClient(app) as client:
            self.assertEqual(client.get(url).status_code, 409)
            historical = client.get(url, params={'artifact_sha256': saved['artifact_sha256']})
            self.assertEqual(historical.status_code, 200, historical.text)
            self.assertFalse(historical.json()['current'])
            self.assertEqual(historical.json()['retention_reason'], 'MAP_MISMATCH')
            self.assertEqual(historical.json()['total'], 8)
            exact = client.get(url, params={'stage_version_id': saved['stage_version_id'], 'offset': 2, 'limit': 2})
            self.assertEqual(exact.status_code, 200, exact.text)
            self.assertEqual(exact.json()['stage_version_id'], saved['stage_version_id'])
            self.assertEqual(exact.json()['next_offset'], 4)
            self.assertEqual(client.get(url, params={'artifact_sha256': 'f'*64}).status_code, 409)
        self.assertEqual(self.get('MAP')['artifact_sha256'], self.maps['b']['artifact_sha256'])

    def test_stage_reader_reopens_exact_historical_map_and_source_boxes(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api.routers import source_item_delivery
        from reqpilotx_server.api.errors import application_error_handler
        from reqpilotx_server.application.errors import ApplicationError
        from app.application.agent_workflow import source_document_loop_jobs as api
        from reqpilotx_server.application.agent_workflow import source_document_stage_reader as reader

        self.publish('map', 'a')
        items = self.publish('items', 'a')
        self.publish('map', 'b')
        app = FastAPI()
        app.add_exception_handler(ApplicationError, application_error_handler)
        app.include_router(source_item_delivery.build())
        base = source_item_delivery.ROOT.format(project_id='p', document_id='d')
        url = base + f"/extraction-loop/{self.meta['task_id']}/stages/ITEMS"
        with (
            patch.object(api, '_raw_existing', return_value=(None, self.root, self.meta)),
            patch.object(api, '_require_project_document', return_value={'source_sha256': self.sha, 'page_count': 1}),
            patch.object(reader, 'resolve_source_record_path', return_value=self.source),
            TestClient(app) as client,
        ):
            params = {'stage_version_id': items['stage_version_id']}
            response = client.get(url + '/reader', params=params)
            self.assertEqual(response.status_code, 200, response.text)
            draft = response.json()
            self.assertEqual(draft['revision_id'], items['stage_version_id'])
            self.assertEqual(draft['outline']['document_map']['artifact_sha256'], self.maps['a']['artifact_sha256'])
            self.assertEqual(draft['reference']['document_tree']['root_ids'], self.maps['a']['root_node_ids'])
            item = next(record for record in draft['outline']['records'] if record['has_owned_text'])
            detail = client.get(url + '/records/' + item['source_record_id'], params=params)
            self.assertEqual(detail.status_code, 200, detail.text)
            record = detail.json()
            self.assertEqual(record['baseline_artifact_sha256'], items['artifact_sha256'])
            self.assertTrue(all(len(part['bbox']) == 4 and len(part['source_bounds']) == 4
                for part in record['record']['text_bindings']))
            self.assertEqual(client.get(url + '/records/missing', params=params).status_code, 404)

    def test_resumed_host_reads_stage_json_without_promoting_it_to_a_compiler_bundle(self):
        # The fixture host already owns a trust ledger. Simulate interruption
        # after stage registration but before its final _record_artifacts call.
        mapping_a = self.publish('map', 'a')
        items_a = self.publish('items', 'a')
        mapping_b = self.publish('map', 'b')
        (self.workspace/mapping_a['path']).write_text('{}')
        unregistered = self.workspace/'.stage-artifacts/unregistered.json'
        unregistered.write_text('{"unregistered": true}')
        resumed = SourceDocumentToolHost(task_root=self.root, meta=self.meta,
            workspace=self.workspace, plugin_root=ROOT/'plugins/reqpilot', project_root=ROOT)
        for pointer in (mapping_b, items_a):
            result = resumed.invoke('reqpilot_read', {'path': pointer['path'], 'json_pointer': '/artifact_sha256'})
            self.assertTrue(result['success'], result)
            self.assertNotIn(pointer['path'], resumed.trusted)
        self.assertTrue(resumed.invoke('reqpilot_read', {'path': items_a['table_previews']['path'], 'json_pointer': ''})['success'])
        # Generic task JSON remains readable for investigation. Stage/API use
        # still validates persisted hashes and cannot accept the tampered Map.
        self.assertTrue(resumed.invoke('reqpilot_read', {'path': str(unregistered.relative_to(self.workspace)), 'json_pointer': ''})['success'])
        self.assertNotIn(str(unregistered.relative_to(self.workspace)), resumed.trusted)
        with self.assertRaisesRegex(ValueError, 'changed after publication'):
            stages.read_stage(self.root, 'MAP', artifact_sha256=mapping_a['artifact_sha256'])
