import importlib.util
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import audit_recent_usage as audit


def put(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))


def row(kind, payload, at='2026-11-16T00:00:00Z'):
    return {'timestamp': at, 'type': kind, 'payload': payload}


def tokens():
    return {'input_tokens': 100, 'cached_input_tokens': 40, 'output_tokens': 10, 'reasoning_output_tokens': 4, 'total_tokens': 110}


class UsageAuditTests(unittest.TestCase):
    def test_calendar_dates_are_inclusive_in_requested_timezone(self):
        lower, upper = audit.date_window('2026-11-16', '2026-11-29', 'Asia/Shanghai')
        self.assertEqual(lower.isoformat(), '2026-11-15T16:00:00+00:00')
        self.assertEqual(upper.isoformat(), '2026-11-29T16:00:00+00:00')
        self.assertIsNone(audit.timestamp('2026-11-16T00:00:00'))
        with self.assertRaises(ValueError):
            audit.date_window('2026-11-29', '2026-11-16', 'Asia/Shanghai')

    def test_discovery_includes_resumed_old_thread_and_resolves_compressed_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            database = root / 'state.sqlite'
            con = sqlite3.connect(database)
            con.execute('CREATE TABLE threads(id,rollout_path,updated_at,created_at,source,cwd,title)')
            lower, upper = audit.date_window('2026-11-16', '2026-11-29', 'Asia/Shanghai')
            source = root / 'old.jsonl'
            Path(str(source) + '.zst').write_bytes(b'compressed placeholder; discovery only')
            con.execute('INSERT INTO threads VALUES(?,?,?,?,?,?,?)', ('old', str(source), lower.timestamp()+1, 1, 'vscode', '/', 'old chat'))
            con.execute('INSERT INTO threads VALUES(?,?,?,?,?,?,?)', ('inactive', str(root/'unused'), 1, 1, 'vscode', '/', 'inactive'))
            con.commit(); con.close()
            result = audit.discover(database, lower, upper)
            self.assertEqual(result['candidate_count'], 1)
            self.assertEqual(result['missing_paths'], [])
            self.assertEqual(result['sources'][0]['rollout_path'], str(source)+'.zst')

    def test_preprocessing_preserves_usage_identity_without_copying_large_content(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); source=root/'raw.jsonl'
            rows=[row('event_msg', {'type':'task_started','turn_id':'t'}),
                  row('turn_context', {'turn_id':'t','model':'gpt-6.2-sol','effort':'medium','developer_instructions':'SECRET-CONTEXT'}),
                  row('response_item', {'type':'custom_tool_call_output','output':'x'*20000}),
                  row('token_usage_record', {'turn_id':'t','thread_id':'thread','root_turn_id':'root-turn','response_id':'resp','usage':tokens()}),
                  row('event_msg', {'type':'task_complete','turn_id':'t'})]
            put(source, rows)
            lower, upper=audit.date_window('2026-11-16','2026-11-29','Asia/Shanghai')
            result=audit.prepare_rollout({'id':'thread','rollout_path':str(source),'source':'vscode'},root,lower,upper)
            text=Path(result['canonical_path']).read_text()
            self.assertNotIn('SECRET-CONTEXT',text)
            self.assertNotIn('x'*100,text)
            self.assertIn('root-turn',text)
            self.assertIn('original_line',text)
            self.assertEqual(result['turns']['t']['large_tool_outputs'],1)
            self.assertEqual(result['turns']['t']['root_turn_ids'],['root-turn'])

    @unittest.skipUnless(shutil.which('zstd'), 'optional installed zstd command')
    def test_existing_zstd_tool_streams_log_without_changing_original(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'raw.jsonl';put(source,[row('event_msg',{'type':'task_started','turn_id':'t'})])
            compressed=root/'raw.jsonl.zst'
            with compressed.open('wb') as out:
                subprocess.run([shutil.which('zstd'),'-q','-c',str(source)],stdout=out,check=True)
            before=compressed.read_bytes()
            with audit.open_rollout(compressed) as stream:
                self.assertEqual(stream.read(),source.read_text())
            self.assertEqual(compressed.read_bytes(),before)

    def test_auxiliary_sources_are_not_inferred_from_model(self):
        self.assertTrue(audit.is_auxiliary({'source':{'subagent':{'other':'guardian'}}}))
        worker={'source':{'subagent':{'thread_spawn':{}}},'agent_role':'codex_luna_max_worker'}
        self.assertFalse(audit.is_auxiliary(worker))
        self.assertEqual(audit.source_role(worker),'worker')
        self.assertEqual(audit.source_role({'source':{}}),'coordinator')

    def test_standard_valuation_counts_cached_as_input_subset(self):
        event={'model':'gpt-6-luna','usage':tokens()}
        self.assertAlmostEqual(audit.cost_of_event(event,{'gpt-6-luna':[2.5,.25,12.5]}),.000285)
        self.assertIsNone(audit.cost_of_event(event,{}))
        self.assertIsNone(audit.cost_of_event({'model':'unknown','usage':tokens()},{'unknown':[1,1,1]}))

    def test_invalid_rates_are_not_silently_priced(self):
        for values in [[-1,1,1], [1,2], [True,1,1], [float('inf'),1,1]]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                audit.validate_rates({'rates':{'model':values}})
        self.assertEqual(audit.validate_rates({'rates':{'model':[0,0,0]}})['rates']['model'],[0,0,0])

    def audit_logs(self, logs):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        lower, upper = audit.date_window('2026-11-16', '2026-11-16', 'Asia/Shanghai')
        prepared = []
        for thread, rows in logs.items():
            path = root / (thread + '.jsonl')
            put(path, rows)
            prepared.append(audit.prepare_rollout({'id': thread, 'rollout_path': str(path)}, root, lower, upper))
        inventory = dict(candidate_count=len(logs), missing_paths=[], start_inclusive_utc=lower.isoformat(),
                         end_exclusive_utc=upper.isoformat())
        report = audit.aggregate(dict(sources=prepared, failures=[]), inventory, root, lower, upper,
                                 {'rates': {}}, 'Asia/Shanghai')
        return report, list(map(json.loads, (root / 'turns.jsonl').read_text().splitlines()))

    def test_reference_and_failed_spawn_are_not_dispatches(self):
        report, turns = self.audit_logs({'parent': [
            row('event_msg', dict(type='task_started', turn_id='read')),
            row('response_item', dict(type='custom_tool_call', name='exec', input='cat codex-crew/SKILL.md')),
            row('event_msg', dict(type='task_started', turn_id='attempt')),
            row('response_item', dict(type='function_call', name='spawn_agent', call_id='try1', arguments='{}')),
            row('response_item', dict(type='function_call_output', call_id='try1', output=json.dumps({'error':'failed'}))),
        ]})
        self.assertEqual(report['collaboration']['parent_turns'], 0)
        self.assertEqual(report['collaboration']['spawn_attempts'], 1)
        self.assertEqual(report['collaboration']['failed_spawns'], 1)
        self.assertEqual(report['scopes']['crew_linked_parent_turns']['turn_count'], 0)
        self.assertEqual(report['scopes']['crew_related_union']['turn_count'], 1)
        self.assertEqual(len(turns), 2)

    def test_custom_worker_and_same_name_unrelated_worker_are_distinct(self):
        version = json.dumps({'brief_version': 'sha256:' + 'a'*64})
        logs = {'p': [row('event_msg', dict(type='task_started', turn_id='root')),
                      row('response_item', dict(type='function_call_output', output=version))]}
        for thread, parent, role, evidence in [('custom','p',None,version),
                                               ('unrelated','p','codex_luna_max_worker',''),
                                               ('mismatch','wrong',None,version)]:
            spawn = dict(parent_thread_id=parent,agent_role=role)
            logs[thread] = [row('session_meta', dict(id=thread,source={'subagent':{'thread_spawn':spawn}})),
                            row('event_msg', dict(type='task_started', turn_id=thread, root_turn_id='root')),
                            row('response_item', dict(type='function_call_output', output=evidence))]
        report, turns = self.audit_logs(logs)
        self.assertEqual(report['collaboration']['crew_worker_turns'], 1)
        self.assertEqual(report['collaboration']['roots_not_observed'], 1)
        self.assertEqual(report['collaboration']['unknown_worker_turns'], 2)
        self.assertEqual(report['scopes']['crew_exact_task_members']['unmetered_turns'], 2)
        self.assertEqual({t['thread_id'] for t in turns if 'crew_exact_task_members' in t['cohorts']}, {'p','custom'})
        self.assertEqual({t['acceptance'] for t in turns}, {'unknown'})

    def test_old_and_new_auditors_are_historical_hints_not_proof(self):
        for role in ("codex_sol_xhigh_worker", "codex_astra_high_auditor"):
            spawn = dict(parent_thread_id="p", agent_role=role)
            report, _ = self.audit_logs({
                "p": [row("event_msg", dict(type="task_started", turn_id="root"))],
                "a": [row("session_meta", dict(id="a", source={"subagent":{"thread_spawn":spawn}})),
                      row("event_msg", dict(type="task_started", turn_id="check", root_turn_id="root"))],
            })
            self.assertEqual(report["scopes"]["crew_related_union"]["turn_count"], 2)
            self.assertEqual(report["collaboration"]["crew_worker_turns"], 0)

    def test_continuation_does_not_recount_parent_or_new_spawn(self):
        before = '2026-11-12T00:00:00Z'
        spawn = {'subagent':{'thread_spawn':dict(parent_thread_id='p')}}
        proof = dict(type='function_call_output', output=json.dumps({'brief_version':'sha256:'+'a'*64}))
        logs = {'p': [row('event_msg', dict(type='task_started', turn_id='root'), before),
                      row('response_item', proof, before)],
                'w': [row('session_meta', dict(id='w',source=spawn), before)]}
        for tid in ['follow1','follow2']:
            logs['w'].extend([row('event_msg',dict(type='task_started',turn_id=tid,root_turn_id='root')),
                              row('response_item',proof)])
        report, turns = self.audit_logs(logs)
        self.assertEqual(report['collaboration']['roots_outside_window'], 1)
        self.assertEqual(report['collaboration']['parent_turns'], 0)
        self.assertEqual(report['collaboration']['worker_threads'], 1)
        self.assertEqual(report['collaboration']['crew_worker_turns'], 2)
        self.assertEqual(report['collaboration']['spawn_attempts'], 0)
        self.assertEqual([t['parent_in_window'] for t in turns], [False, False])

    def test_window_filter_parent_link_and_system_exclusion_in_real_aggregation(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);lower,upper=audit.date_window('2026-11-16','2026-11-29','Asia/Shanghai')
            prepared=[]
            for ident,source,model,role in [
                ('parent',{},'gpt-6.2-sol',None),
                ('child',{'subagent':{'thread_spawn':{'parent_thread_id':'parent','agent_role':'codex_luna_max_worker'}}},'gpt-6-luna','codex_luna_max_worker'),
                ('custom',{'subagent':{'thread_spawn':{'parent_thread_id':'parent'}}},'gpt-6.2-astra',None),
                ('safety',{'subagent':{'other':'guardian'}},'gpt-6.2-sol',None),
            ]:
                path=root/(ident+'.jsonl');turn='root-turn' if ident=='parent' else ident+'-turn'
                rows=[row('session_meta',{'id':ident,'source':source,'agent_role':role}),
                      row('event_msg',{'type':'task_started','turn_id':turn}),
                      row('turn_context',{'turn_id':turn,'model':model,'effort':'medium'}),
                      row('token_usage_record',{'turn_id':turn,'root_turn_id':'root-turn' if ident in ['child','custom'] else turn,'response_id':ident+'-in','usage':tokens()}),
                      row('token_usage_record',{'turn_id':turn,'response_id':ident+'-after','usage':tokens()},'2026-11-29T16:00:00Z'),
                      row('event_msg',{'type':'task_complete','turn_id':turn})]
                put(path,rows)
                prepared.append(audit.prepare_rollout({'id':ident,'rollout_path':str(path),'source':source},root,lower,upper))
            result=audit.aggregate({'sources':prepared,'failures':[]},{'candidate_count':4,'missing_paths':[],'start_inclusive_utc':lower.isoformat(),'end_exclusive_utc':upper.isoformat()},root,lower,upper,{'rates':{}},'Asia/Shanghai')
            self.assertEqual(result['scopes']['all_user_work']['summary']['event_count'],3)
            self.assertEqual(result['scopes']['system_auxiliary_observed']['summary']['event_count'],1)
            self.assertEqual(result['scopes']['crew_related_union']['summary']['event_count'],3)
            self.assertEqual(result['crew_root_tasks']['root-turn']['event_count'],3)
            self.assertEqual(result['scopes']['crew_named_workers']['models']['gpt-6-luna']['usage']['total_tokens'],110)


if __name__=='__main__':
    unittest.main()
