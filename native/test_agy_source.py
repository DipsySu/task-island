import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from agy_source import AgySource


class AgyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.id = str(uuid4())
        self.now = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
        self.ts = self.now.astimezone(timezone.utc).isoformat()
        path = self.base / 'conversation_summaries.db'
        self.db = sqlite3.connect(path)
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE conversation_summaries(conversation_id,workspace_uris,title,status,last_modified_time,killed,step_count)')
        self.db.execute('INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?,?)', (
            self.id, '["file:///private/example"]', 'sensitive phrase', 'CASCADE_RUN_STATUS_RUNNING', self.ts, 0, 3))
        self.db.commit()
        self.transcript = self.base / 'brain' / self.id / '.system_generated/logs/transcript.jsonl'
        self.transcript.parent.mkdir(parents=True)
        self.transcript.touch()
        (self.base/'conversations').mkdir()
        self.steps = sqlite3.connect(self.base/'conversations'/(self.id+'.db'))
        self.addCleanup(self.steps.close)
        self.steps.execute('CREATE TABLE steps(idx INTEGER PRIMARY KEY,status INTEGER)')
        self.steps.execute('INSERT INTO steps VALUES(2,9)')
        self.steps.commit()
        self.source = AgySource(self.base, now=self.now.timestamp)

    def event(self, idx, kind, when=None, **attrs):
        entry = dict(step_index=idx, type=kind, created_at=when or self.ts, status="DONE", **attrs)
        with self.transcript.open('a') as f:
            f.write(json.dumps(entry)+'\n')

    def test_real_step_shapes_metered_once_by_day(self):
        yesterday = (self.now-timedelta(days=1)).isoformat()
        self.event(0, 'USER_INPUT', content='My sensitive phrase and further private details')
        self.event(1, 'PLANNER_RESPONSE', yesterday, input_tokens=2294, cache_read_tokens=13032, output_tokens=22)
        self.event(3, 'PLANNER_RESPONSE', input_tokens=240, cache_read_tokens=80, output_tokens=3)
        self.event(3, 'PLANNER_RESPONSE', input_tokens=250, cache_read_tokens=120, output_tokens=4)
        result = self.source.snapshot()
        self.assertEqual(result['today'], {'input': 370, 'cached': 120, 'output': 4, 'total': 374, 'reasoning': None})
        self.assertEqual(result['tasks'][0]['tokens']['total'], 15722)
        self.assertIsNone(result['tasks'][0]['name'])
        self.assertEqual(result, self.source.snapshot())
        self.assertNotIn('sensitive phrase', json.dumps(result))

    def test_history_uses_step_dates_with_replays_and_independent_coverage(self):
        self.now = datetime(2026, 4, 1, 12).astimezone()
        self.source.now = self.now.timestamp
        def stamp(month, day, hour=12):
            return datetime(2026, month, day, hour).astimezone().isoformat()
        old = stamp(3, 25)
        self.db.execute("UPDATE conversation_summaries SET status='CASCADE_RUN_STATUS_IDLE',last_modified_time=?", (old,))
        self.db.commit()
        def meter(idx, when, total):
            self.event(idx, 'PLANNER_RESPONSE', when, input_tokens=total, cache_read_tokens=0, output_tokens=0)
        self.event(0, 'PLANNER_RESPONSE', old)
        meter(1, stamp(3, 29), 5)
        meter(2, stamp(3, 30), 6)
        meter(2, stamp(3, 30), 7)
        first = self.source.snapshot()
        self.assertFalse(first["tasks"])
        self.assertEqual([v["total"] for v in first["periods"].values()], [0, 7, 0, 12])
        self.assertEqual(first["partialPeriods"], ["all"])
        meter(3, stamp(4, 1, 0), 11)
        meter(4, stamp(4, 2, 6), 13)
        updated = self.source.snapshot()
        self.assertEqual([v["total"] for v in updated["periods"].values()], [11, 18, 11, 23])
        self.assertEqual(self.source.snapshot(), updated)
        self.source.now = datetime(2026, 4, 2, 7).timestamp
        self.assertEqual([v["total"] for v in self.source.snapshot()["periods"].values()], [13, 31, 24, 36])

    def test_native_only_and_canceled_planner_steps_have_real_dates(self):
        def varint(n):
            result = bytearray()
            while n > 127:
                result.append((n & 127) | 128)
                n >>= 7
            return bytes(result) + bytes([n])
        seconds = int(self.now.timestamp() - 86400 * 50)
        time_field = b'\x08' + varint(seconds)
        usage = bytes((16, 5, 24, 6, 40, 2, 32, 3, 72, 4))
        metadata = bytes([10, len(time_field)]) + time_field + bytes([74, len(usage)]) + usage
        self.steps.execute("ALTER TABLE steps ADD step_type INTEGER")
        self.steps.execute("ALTER TABLE steps ADD metadata BLOB")
        self.steps.execute("UPDATE steps SET step_type=15,metadata=?,status=6", (metadata,))
        self.steps.commit()
        self.transcript.unlink()
        self.db.execute("UPDATE conversation_summaries SET step_count=1")
        self.db.commit()
        r = self.source.snapshot()
        self.assertEqual(r["periods"]["day"]["total"], 0)
        self.assertEqual(r["periods"]["all"]["total"], 16)
        self.assertEqual(r["periods"]["all"]["reasoning"], 4)
        self.assertFalse(r["partialPeriods"])

    def test_linked_fork_steps_deduplicate_but_independent_conversations_count(self):
        self.db.execute("ALTER TABLE conversation_summaries ADD parent_conversation_id")
        self.event(1, 'PLANNER_RESPONSE', input_tokens=15, cache_read_tokens=0, output_tokens=2)
        for parent in (self.id, None):
            cid = str(uuid4())
            self.db.execute("INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?,?,?)", (
                cid, '[]', '', 'CASCADE_RUN_STATUS_IDLE', self.ts, 0, 2, parent))
            log = self.base/'brain'/cid/'.system_generated/logs/transcript.jsonl'
            log.parent.mkdir(parents=True)
            log.write_bytes(self.transcript.read_bytes())
        self.db.commit()
        r = self.source.snapshot()
        self.assertEqual(r["periods"]["day"]["total"], 34)

    def test_wait_is_bound_to_its_registered_tool_and_step(self):
        self.event(1, 'PLANNER_RESPONSE', tool_calls=[{'name':'run_command','args':{'CommandLine':'private'}}])
        r = self.source.snapshot()['tasks'][0]
        self.assertEqual((r['status'], r['requestId']), ('waiting', self.id+':2'))
        self.assertNotIn('private',json.dumps(r))
        self.steps.execute('UPDATE steps SET status=3'); self.steps.commit()
        self.assertNotEqual(self.source.snapshot()['tasks'][0]['status'], 'waiting')

    def test_parallel_call_names_match_native_step_indices(self):
        self.event(0, 'PLANNER_RESPONSE', tool_calls=[{'name':'unrecognized','args':{}},{'name':'ask_question','args':{}}])
        task = self.source.snapshot()['tasks'][0]
        self.assertEqual(task['activity'], '需要你回答')
        self.steps.execute('UPDATE steps SET idx=1'); self.steps.commit()
        self.assertNotEqual(self.source.snapshot()['tasks'][0]['status'], 'waiting')

    @unittest.skipUnless(sys.platform == 'darwin', 'Darwin native lock observation')
    def test_real_held_lock_survives_other_process_marking_index_idle_overnight(self):
        old = (self.now - timedelta(days=4)).isoformat()
        self.db.execute("UPDATE conversation_summaries SET status='CASCADE_RUN_STATUS_IDLE',last_modified_time=?", (old,))
        self.db.commit()
        self.event(1,'PLANNER_RESPONSE',old,tool_calls=[{'name':'run_command','args':{}}])
        locks = self.base/'presence'; locks.mkdir()
        with (locks/(self.id+'.lock')).open('w') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.assertEqual(self.source.snapshot()['tasks'][0]['status'], 'waiting')
        self.source.owners_at = None
        self.assertFalse(self.source.snapshot()['tasks'])

    def test_incomplete_truncated_and_replaced_transcript(self):
        self.event(1,'PLANNER_RESPONSE')
        self.assertEqual(self.source.snapshot()['status'],'partial')
        self.assertIsNone(self.source.snapshot()['today'])
        payload = dict(step_index=1,type='PLANNER_RESPONSE',created_at=self.ts,status='DONE',
                       input_tokens=5,cache_read_tokens=0,output_tokens=1)
        text = json.dumps(payload)
        with self.transcript.open('a') as f: f.write(text[:11])
        self.assertIsNone(self.source.snapshot()['today'])
        with self.transcript.open('a') as f: f.write(text[11:]+'\n')
        self.assertEqual(self.source.snapshot()['today']['total'],6)
        new=self.transcript.with_suffix('.tmp')
        new.write_text(json.dumps({**payload,'output_tokens':2})+'\n')
        os.replace(new,self.transcript)
        self.assertEqual(self.source.snapshot()['today']['total'],7)

    def test_validated_native_counters_and_unknown_schema(self):
        self.steps.execute('ALTER TABLE steps ADD metadata BLOB')
        self.steps.execute('INSERT INTO steps(idx,status) VALUES(1,3)')
        # Metadata field 9, numeric model fields input=5, output=6, read=2, write=3, reasoning=4.
        usage = bytes((16,5,24,6,40,2,32,3,72,4))
        self.steps.execute('UPDATE steps SET metadata=? WHERE idx=1', (bytes((74,len(usage)))+usage,))
        self.steps.commit()
        self.event(1,'PLANNER_RESPONSE',input_tokens=5,cache_read_tokens=2,output_tokens=6)
        counts = self.source.snapshot()['today']
        self.assertEqual((counts['input'],counts['cached'],counts['total'],counts['reasoning'],counts['cacheWrite']),
                         (10,2,16,4,3))
        self.event(1,'PLANNER_RESPONSE',input_tokens=7,cache_read_tokens=2,output_tokens=6)
        unknown = self.source.snapshot()['today']
        self.assertEqual(unknown['total'],15)
        self.assertIsNone(unknown['reasoning'])

    def test_uninstalled_source(self):
        r=AgySource(self.base/'absent').snapshot()
        self.assertIsNone(r['today'])
        self.assertEqual(r['status'], 'unavailable')


if __name__ == '__main__':
    unittest.main()
