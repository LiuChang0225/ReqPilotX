from .runtime_isolation import activate_test_runtime
activate_test_runtime()
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from app.application.agent_workflow import source_item_loop_jobs as loop
from app.api.routers import source_item_stream as api
from app.application.errors import ApplicationError


class PublicStreamTests(unittest.TestCase):
    def test_public_read_cursor_and_snapshot_are_bound_and_filter_hidden_phases(self):
        with TemporaryDirectory() as directory:
            root=Path(directory);(root/'runtime').mkdir()
            events=[{'type':'agent_message_start','message_id':'m','phase':'commentary','version':0},
                    {'type':'agent_message_delta','message_id':'m','phase':'commentary','version':1,'delta':'实际进展'},
                    {'type':'agent_message','phase':'analysis','text':'private'},
                    {'type':'agent_message','message_id':'m','phase':'final','version':2,'text':'done'}]
            (root/'runtime/events.jsonl').write_text(''.join(json.dumps(event)+'\n' for event in events))
            with patch.object(loop,'_existing',return_value=(None,root,{'source_sha256':'a'*64})),patch.object(loop,'get_source_item_loop',return_value={'job_status':'SUCCEEDED'}):
                first=api.read_batch('p','d','t','a'*64,0,True)
                self.assertEqual(len(first['events']),3);self.assertNotIn('private',json.dumps(first))
                tail=api.read_batch('p','d','t','a'*64,first['next_cursor']);self.assertEqual(tail['events'],[])
                legacy=loop.get_source_item_loop_events('p','d','t',SimpleNamespace(headers={}))
                self.assertEqual(len(legacy['events']),1)
                with self.assertRaises(ApplicationError):api.read_batch('p','d','t','b'*64,0)

class SSETests(unittest.IsolatedAsyncioTestCase):
    async def test_last_event_id_and_terminal_close(self):
        async def connected():return False
        request=SimpleNamespace(headers={'last-event-id':'17'},is_disconnected=connected)
        batch={'events':[],'next_cursor':17,'messages':[],'job_status':'SUCCEEDED'}
        with patch.object(api,'read_batch',return_value=batch) as read:
            result=await api.stream_source_item_events('p','d','t',request,'a'*64,0)
            frames=[frame async for frame in result.body_iterator]
        self.assertEqual(read.call_args.args[4],17)
        self.assertIn('event: activity',frames[0]);self.assertIn('event: complete',frames[-1])
