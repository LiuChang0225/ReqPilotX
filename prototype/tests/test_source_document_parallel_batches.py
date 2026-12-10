"""Exercise real Map/compiler persistence with synthetic parallel model replies."""

import json
from threading import Barrier, Event, Lock
import time
from unittest import TestCase
from unittest.mock import Mock, patch

from .runtime_isolation import activate_test_runtime

activate_test_runtime()

from reqpilotx_server.adapters.agents.provider_tool_loop import ProviderToolLoopDriver
from reqpilotx_server.application.agent_workflow import source_document_item_batches as batches
from reqpilotx_server.application.agent_workflow import source_document_stages as stages


class ParallelSourceItemBatchTests(TestCase):
    def test_speculative_candidate_is_reused_after_ordered_checkpoint(self):
        from .test_provider_tool_loop import FakeCompletions, final_choice
        from .test_source_document_stages import CompiledStagePairTests

        fixture = CompiledStagePairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.publish("map", "a")
        fixture.meta["source_path"] = str(fixture.source.relative_to(fixture.workspace))
        decisions = json.loads((fixture.workspace / "items-a-input.json").read_bytes())
        first = ["text:main", "text:s1", "text:s2"]
        second = ["text:s3", "text:s4", "text:s5"]
        third = ["text:s6", "technical-test"]
        pair = Barrier(2)
        second_saved = Event()
        paused = Event()
        lock = Lock()
        calls = []
        context = Mock()
        context.cancellation_requested.side_effect = paused.is_set
        context.heartbeat.side_effect = lambda *, progress: (
            paused.set() if progress["message"].startswith("已保存") else None)
        save_proposal = batches._save_batch_proposal

        def save(path, proposal):
            save_proposal(path, proposal)
            if proposal.result.structured_output["text_decisions"][0]["scope_id"] == second[0]:
                second_saved.set()

        def complete(**kwargs):
            messages = kwargs["messages"]
            self.assertEqual([message["role"] for message in messages], ["system", "user"])
            packet = json.loads(messages[1]["content"])
            scope_ids = packet["files"]["batch.json"]["scope_ids"]
            with lock:
                calls.append(scope_ids)
            if scope_ids in (first, second):
                pair.wait(timeout=5)
            if scope_ids == first:
                self.assertTrue(second_saved.wait(timeout=5))
            if scope_ids == third:
                grouped = packet["files"]["node-1.json"]["scopes"]
                self.assertEqual(grouped[1]["source_content_from"], "text:s6")
            selected = {
                "schema_version": decisions["schema_version"],
                "text_decisions": [item for item in decisions["text_decisions"] if item["scope_id"] in scope_ids],
                "table_decisions": [item for item in decisions["table_decisions"] if item["logical_table_scope_id"] in scope_ids],
            }
            return {"model": kwargs["model"], **final_choice(json.dumps(selected))}

        fake = FakeCompletions([])
        fake.create = complete
        driver = ProviderToolLoopDriver("opencode-go", "synthetic-model", fake.client)

        def run():
            current = stages.stage_index(fixture.root)
            pending = batches.next_source_item_batch(fixture.host, current)
            batches.run_source_item_batches(fixture.host, driver, context, pending, goal="Read the invented PDF",
                deadline=time.monotonic() + 20, feedback_pending=lambda: False)

        with patch.object(batches, "_MAX_BATCH_NODES", 3), patch.object(batches, "_save_batch_proposal", save):
            run()
            self.assertCountEqual(calls, [first, second])
            predecessor, baseline = stages.read_stage(fixture.root, "ITEMS")
            self.assertEqual(set(baseline["covered_scope_ids"]), set(first))
            self.assertEqual(len(list((fixture.root / "source-item-proposals").glob("*.json"))), 1)

            context.heartbeat.side_effect = None
            paused.clear()
            run()

        self.assertCountEqual(calls, [first, second, third])
        _, final = stages.read_stage(fixture.root, "ITEMS")
        self.assertEqual(len(final["records"]), 8)
        self.assertEqual(set(final["covered_scope_ids"]), set(first + second + third))
        history = stages.stage_inventory(fixture.root)["retained"]
        items = [entry for entry in history if entry["stage"] == "ITEMS"]
        self.assertIn(predecessor["artifact_sha256"], {entry["artifact_sha256"] for entry in items})
        events = [json.loads(line) for line in (fixture.root / "producer-events.jsonl").read_text().splitlines()]
        self.assertEqual([entry["structured_stage"]["scope_ids"] for entry in events], [first, second, third])
        self.assertFalse(list((fixture.root / "source-item-proposals").glob("*.json")))
