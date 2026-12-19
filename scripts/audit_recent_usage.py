#!/usr/bin/env python3
"""Audit existing local Codex rollouts within a calendar-date window; never run tasks."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import io
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
from copy import deepcopy
from zoneinfo import ZoneInfo

from policy_contract import WORKER_MODELS


def date_window(start: str, end: str, zone: str) -> tuple[datetime, datetime]:
    tz = ZoneInfo(zone)
    lower = datetime.strptime(start, '%Y-%m-%d').replace(tzinfo=tz)
    upper = datetime.strptime(end, '%Y-%m-%d').replace(tzinfo=tz) + timedelta(days=1)
    if lower >= upper:
        raise ValueError('start date must not follow end date')
    return lower.astimezone(timezone.utc), upper.astimezone(timezone.utc)


def discover(database: Path, lower: datetime, upper: datetime) -> dict:
    connection = sqlite3.connect(database.expanduser().resolve().as_uri() + '?mode=ro', uri=True)
    connection.row_factory = sqlite3.Row
    try:
        columns = {row[1] for row in connection.execute('PRAGMA table_info(threads)')}
        required = {'id', 'rollout_path', 'updated_at', 'created_at', 'source', 'cwd', 'title'}
        if not required <= columns:
            raise ValueError('unsupported threads index schema')
        optional = ['agent_role', 'agent_path', 'model', 'reasoning_effort', 'archived']
        chosen = sorted(required) + [name for name in optional if name in columns]
        # Old chats can resume during the window; creation date is not the activity date.
        rows = connection.execute('SELECT ' + ','.join(chosen) + ' FROM threads WHERE updated_at >= ? ORDER BY id', (int(lower.timestamp()),)).fetchall()
        sources = []
        for row in rows:
            item = dict(row)
            original = Path(item['rollout_path'])
            path = original if original.is_file() else Path(str(original) + '.zst')
            if not path.is_file():
                alternatives = list((database.parent / 'archived_sessions').glob('*' + item['id'] + '*.jsonl*'))
                path = alternatives[0] if len(alternatives) == 1 else original
            item['indexed_rollout_path'] = str(original)
            item['rollout_path'] = str(path)
            item.update(path_exists=path.is_file(), bytes=path.stat().st_size if path.is_file() else None)
            sources.append(item)
        return {'database': str(database.resolve()), 'start_inclusive_utc': lower.isoformat(), 'end_exclusive_utc': upper.isoformat(), 'selection': 'index updated_at >= window start; response timestamps select actual activity', 'sources': sources, 'candidate_count': len(sources), 'missing_paths': [r['rollout_path'] for r in sources if not r['path_exists']], 'candidate_bytes': sum(r['bytes'] or 0 for r in sources)}
    finally:
        connection.close()


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')


def timestamp(value) -> datetime | None:
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return result.astimezone(timezone.utc) if result.tzinfo else None
    except (TypeError, ValueError, AttributeError):
        return None


@contextmanager
def open_rollout(path: Path):
    if path.suffix != '.zst':
        with path.open(encoding='utf-8') as stream:
            yield stream
        return
    executable = shutil.which('zstd')
    if not executable:
        raise ValueError('zstd executable is required to audit compressed rollouts; no dependency is installed automatically')
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen([executable, '-q', '-dc', str(path)], stdout=subprocess.PIPE, stderr=errors)
        try:
            with io.TextIOWrapper(process.stdout, encoding='utf-8') as stream:
                yield stream
            code = process.wait(timeout=10)
            if code:
                errors.seek(0)
                raise ValueError('zstd decompression failed: ' + errors.read(1000).decode(errors='replace'))
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill(); process.wait()


def parse_source(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def prepare_rollout(entry: dict, output: Path, lower: datetime, upper: datetime) -> dict:
    """Retain usage and context identity, never copy raw chat/tool payloads to the meter."""
    path = Path(entry['rollout_path'])
    canonical = output / 'normalized' / (entry['id'] + '.jsonl')
    canonical.parent.mkdir(parents=True, exist_ok=True)
    active = None
    pending_spawns = {}
    turns = {}
    source = parse_source(entry.get('source'))
    spawn = source.get('subagent', {}).get('thread_spawn', {})
    session = {'thread_id': entry['id'], 'agent_role': entry.get('agent_role') or spawn.get('agent_role'),
               'parent_thread_id': spawn.get('parent_thread_id'), 'source': source}
    errors = 0
    bytes_read = 0
    prefix_limit = path.stat().st_size if path.suffix != '.zst' else None

    def get_turn(turn):
        return turns.setdefault(turn, {'turn_id': turn, 'started_at': None, 'ended_at': None, 'completion': None, 'first_user_text': None, 'tool_calls': 0, 'tool_output_characters': 0, 'large_tool_outputs': 0, 'tool_names': {}, 'crew_tool_references': [], 'root_turn_ids': [], 'fork_modes': {}})

    with open_rollout(path) as stream, canonical.open('w') as dest:
        for number, line in enumerate(stream, 1):
            bytes_read += len(line.encode('utf-8'))
            if prefix_limit is not None and bytes_read > prefix_limit:
                break
            try:
                row = json.loads(line)
            except ValueError:
                errors += 1; continue
            if not isinstance(row, dict):
                errors += 1; continue
            d = row.get('payload', {})
            if not isinstance(d, dict):
                continue
            kind = row.get('type')
            if kind == 'session_meta':
                source = parse_source(d.get('source', source))
                spawn = source.get('subagent', {}).get('thread_spawn', {})
                session.update(source=source, agent_role=d.get('agent_role') or spawn.get('agent_role') or session['agent_role'], parent_thread_id=spawn.get('parent_thread_id'), agent_path=spawn.get('agent_path'), cwd=d.get('cwd') or entry.get('cwd'))
            event = d.get('type') if kind == 'event_msg' else None
            turn = d.get('turn_id') or row.get('turn_id') or active
            if kind == 'turn_context' or event == 'task_started':
                active = turn
            meta = get_turn(turn) if turn else None
            if meta and event == 'task_started':
                meta['started_at'] = meta['started_at'] or row.get('timestamp')
            if meta and event in {'task_complete', 'turn_complete', 'turn_completed', 'turn_aborted', 'task_failed', 'turn_failed', 'task_cancelled', 'turn_cancelled'}:
                meta.update(ended_at=row.get('timestamp'), completion=event)
            if meta and kind == 'response_item' and d.get('type') == 'message' and d.get('role') == 'user' and not meta['first_user_text']:
                text = '\n'.join(item.get('text', '') for item in d.get('content', []) if isinstance(item, dict) and item.get('type') in ['input_text', 'text'])
                if text and not text.lstrip().startswith(('# AGENTS.md instructions', '<environment_context>', '<INSTRUCTIONS>')):
                    meta['first_user_text'] = text[:400]
            when = timestamp(row.get('timestamp'))
            in_window = when is not None and lower <= when < upper
            # Prior dispatch evidence can identify a continuation. Never read future
            # evidence into this window or save raw messages in the usage index.
            if meta and when and when < upper and kind == 'response_item' and 'brief_version' in line:
                if d.get('type') in ('function_call_output', 'custom_tool_call_output') or d.get('role') == 'assistant':
                    for digest in re.findall(r'brief_version[^\w]{1,24}sha256:([0-9a-f]{64})\b', line):
                        versions = meta.setdefault('brief_versions', [])
                        if digest not in versions:
                            versions.append(digest)
            if meta and in_window and kind == 'response_item':
                if d.get('type') in {'function_call', 'custom_tool_call'}:
                    name = d.get('name', 'unknown')
                    meta['tool_calls'] += 1
                    meta['tool_names'][name] = meta['tool_names'].get(name, 0) + 1
                    args = d.get('arguments') or d.get('input') or ''
                    args = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
                    if re.search(r'codex-crew[/\\].{0,100}(?:SKILL\.md|policy_contract\.py|single_item\.py|templates[/\\])', args):
                        if len(meta['crew_tool_references']) < 5:
                            meta['crew_tool_references'].append({'line': number, 'tool': name})
                    if name.rsplit('__', 1)[-1].split('.')[-1] == 'spawn_agent':
                        if d.get('call_id'):
                            pending_spawns[d['call_id']] = meta
                        try:
                            call = json.loads(args)
                        except ValueError:
                            call = {}
                        mode = str(call.get('fork_turns', 'unspecified')) if isinstance(call, dict) else 'unspecified'
                        meta['fork_modes'][mode] = meta['fork_modes'].get(mode, 0) + 1
                elif d.get('type') in {'function_call_output', 'custom_tool_call_output'}:
                    raw = d.get('output')
                    attempt = pending_spawns.pop(d.get('call_id'), None)
                    if attempt is not None:
                        outcome = parse_source(raw)
                        if outcome.get('error') or outcome.get('status') in ('failed', 'error') or d.get('is_error') is True:
                            attempt['failed_spawns'] = attempt.get('failed_spawns', 0) + 1
                    length = len(raw) if isinstance(raw, str) else len(json.dumps(raw, ensure_ascii=False))
                    meta['tool_output_characters'] += length
                    meta['large_tool_outputs'] += length > 10000
            native = kind == 'token_usage_record' or any(isinstance(owner, dict) and ('usage' in owner or 'last_token_usage' in owner) for owner in [row, d, d.get('info'), d.get('response')])
            keep = kind in {'session_meta', 'turn_context'} or native or event in {'task_started', 'token_count', 'task_complete', 'turn_complete', 'turn_completed', 'turn_aborted', 'task_failed', 'turn_failed', 'task_cancelled', 'turn_cancelled'}
            if keep:
                keys = {'type', 'turn_id', 'thread_id', 'root_turn_id', 'response_id', 'id', 'model', 'effort', 'reasoning_effort', 'reasoning', 'usage', 'info', 'response', 'source', 'agent_role'}
                small = {key: value for key, value in d.items() if key in keys}
                if isinstance(small.get('response'), dict):
                    small['response'] = {key: value for key, value in small['response'].items() if key in keys}
                compact = {'timestamp': row.get('timestamp'), 'type': kind, 'original_line': number, 'payload': small}
                for key in ['turn_id', 'response_id', 'usage', 'model', 'effort', 'reasoning_effort']:
                    if key in row:
                        compact[key] = row[key]
                dest.write(json.dumps(compact, ensure_ascii=False) + '\n')
            root = d.get('root_turn_id') or row.get('root_turn_id')
            if meta and isinstance(root, str) and root and when and when < upper and root not in meta['root_turn_ids']:
                meta['root_turn_ids'].append(root)
    return {'index': entry, 'session': session, 'canonical_path': str(canonical), 'turns': turns, 'parse_errors': errors, 'source_bytes_at_start': prefix_limit, 'canonical_bytes': canonical.stat().st_size}


def prepare(inventory: dict, output: Path, lower: datetime, upper: datetime) -> dict:
    result = []
    failures = []
    for index, entry in enumerate(inventory['sources']):
        if not entry['path_exists']:
            continue
        try:
            result.append(prepare_rollout(entry, output, lower, upper))
        except (OSError, ValueError) as error:
            failures.append({'path': entry['rollout_path'], 'error': str(error)})
        if (index + 1) % 20 == 0:
            print(json.dumps({'prepared': len(result), 'candidates': inventory['candidate_count']}, ensure_ascii=False), flush=True)
    data = {'sources': result, 'failures': failures, 'brief_fingerprints_collected': True}
    write_json(output / 'prepared-index.json', data)
    return data


CREW_ROLES = frozenset(WORKER_MODELS) | {"codex_sol_xhigh_worker"}  # historical usage only


def is_auxiliary(session: dict) -> bool:
    subagent = session.get('source', {}).get('subagent', {})
    return isinstance(subagent, dict) and 'other' in subagent and 'thread_spawn' not in subagent


def source_role(session: dict) -> str:
    subagent = session.get('source', {}).get('subagent', {})
    return 'worker' if session.get('agent_role') or session.get('parent_thread_id') or isinstance(subagent, dict) and 'thread_spawn' in subagent else 'coordinator'


def cost_of_event(event: dict, rates: dict) -> float | None:
    if event.get('model') in (None, 'unknown'):
        return None
    rate = rates.get(event.get('model'))
    values = event['usage']
    if not rate or any(values.get(k) is None for k in ['input_tokens', 'cached_input_tokens', 'output_tokens']):
        return None
    return ((values['input_tokens'] - values['cached_input_tokens']) * rate[0] + values['cached_input_tokens'] * rate[1] + values['output_tokens'] * rate[2]) / 1_000_000


def validate_rates(document: dict) -> dict:
    rates = document.get('rates', {})
    if not isinstance(rates, dict):
        raise ValueError('rates must be an object keyed by model name')
    for model, values in rates.items():
        if not isinstance(model, str) or not isinstance(values, list) or len(values) != 3 or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in values):
            raise ValueError('each model rate requires three finite nonnegative numbers')
    return document


def event_summary(events: list, rates: dict) -> dict:
    from measure_usage import add_usage
    prices = [cost_of_event(event, rates) for event in events]
    fields = ['input_tokens', 'cached_input_tokens', 'output_tokens', 'reasoning_output_tokens', 'total_tokens']
    return {'event_count': len(events), 'usage': add_usage(events), 'known_usage_subtotal': {field: sum(e['usage'][field] for e in events if e['usage'].get(field) is not None) for field in fields}, 'events_with_incomplete_usage': sum(any(e['usage'].get(field) is None for field in ['input_tokens', 'cached_input_tokens', 'output_tokens']) for e in events), 'standard_credits_known_subtotal': sum(price for price in prices if price is not None), 'unpriced_events': sum(price is None for price in prices), 'unknown_model_events': sum(not e.get('model') or e['model'] == 'unknown' for e in events), 'unknown_effort_events': sum(not e.get('effort') or e['effort'] == 'unknown' for e in events)}


def group_events(events: list, key, rates: dict) -> dict:
    buckets = defaultdict(list)
    for event in events:
        buckets[key(event)].append(event)
    return {name: event_summary(items, rates) for name, items in sorted(buckets.items())}


def aggregate(prepared: dict, inventory: dict, output: Path, lower: datetime, upper: datetime, rates_doc: dict, zone: str) -> dict:
    from measure_usage import extract_rollout, build_report_from_extracted, add_usage
    sources = []
    metadata = {}
    undated = 0
    meter_failures = []
    for prepared_source in prepared['sources']:
        session = prepared_source['session']
        entry = prepared_source['index']
        try:
            extracted = extract_rollout(prepared_source['canonical_path'], thread_id=entry['id'], role=source_role(session))
        except (OSError, ValueError) as error:
            meter_failures.append({'path': entry['rollout_path'], 'error': str(error)})
            continue
        for source in extracted:
            chosen = []
            for event in source['events']:
                when = timestamp(event.get('timestamp'))
                if when is None:
                    undated += 1
                elif lower <= when < upper:
                    chosen.append(event)
            meta = prepared_source['turns'].get(source['turn_id'], {})
            started = timestamp(meta.get('started_at'))
            if not chosen and not (started and lower <= started < upper) and not meta.get('tool_calls'):
                continue
            filtered = dict(source, events=chosen, event_count=len(chosen), usage=add_usage(chosen))
            filtered['original_path'] = entry['rollout_path']
            sources.append(filtered)
            metadata[(entry['id'], source['turn_id'])] = {'index': entry, 'session': session, 'turn': meta}
    report = build_report_from_extracted(deepcopy(sources))
    write_json(output / 'usage.json', report)
    rates = rates_doc.get('rates', {})
    all_events, turns = [], []
    # Match the thread as well as the turn. Neither proves business acceptance.
    parents = {(p['index']['id'], tid): turn for p in prepared['sources']
               if source_role(p['session']) == 'coordinator' and not is_auxiliary(p['session'])
               for tid, turn in p['turns'].items()}
    links = {}
    crew_workers = set()
    broad_roots = set()
    for key, meta in metadata.items():
        session, turn = meta['session'], meta['turn']
        if is_auxiliary(session):
            continue
        if key in parents and turn.get('crew_tool_references'):
            broad_roots.add(key)
        roots = turn.get('root_turn_ids', [])
        if not session.get('parent_thread_id') or len(roots) != 1:
            continue
        parent = (session['parent_thread_id'], roots[0])
        links[key] = parent
        if set(turn.get('brief_versions', ())).intersection(parents.get(parent, {}).get('brief_versions', ())):
            crew_workers.add(key)
        if key in crew_workers or session.get('agent_role') in CREW_ROLES or turn.get('crew_tool_references'):
            broad_roots.add(parent)
    linked_parents = set(links.values()) & parents.keys()
    crew_parents = {links[key] for key in crew_workers}
    for source in report['sources']:
        meta = metadata[(source['thread_id'], source['turn_id'])]
        session, turn, entry = meta['session'], meta['turn'], meta['index']
        auxiliary = is_auxiliary(session)
        named_worker = session.get('agent_role') in CREW_ROLES
        key = (source['thread_id'], source['turn_id'])
        parent_linked = key in crew_parents
        tool_reference = bool(turn.get('crew_tool_references'))
        exact_member = parent_linked or key in crew_workers
        related = key in broad_roots or links.get(key) in broad_roots
        hint = (turn.get('first_user_text') or '')
        agent_path = session.get('agent_path') or ''
        purpose_review = source['role'] == 'worker' and bool(re.search(r'(?:review|audit|审查|审计)', agent_path, re.I) or re.search(r'(?:独立|只读|负责|职责|你是).{0,40}(?:审查|审计)|(?:review|audit).{0,30}(?:only|read)', hint, re.I))
        cohorts = ['system_auxiliary_observed'] if auxiliary else ['all_user_work']
        if key in linked_parents:
            cohorts.append('collaboration_parent_turns')
        if key in links:
            cohorts.append('collaboration_worker_turns')
            cohorts.append('crew_confirmed_workers' if key in crew_workers else 'crew_unknown_workers')
        if named_worker and not auxiliary:
            cohorts.append('crew_named_workers')
        if parent_linked and not auxiliary:
            cohorts.append('crew_linked_parent_turns')
        if tool_reference and not auxiliary:
            cohorts.append('crew_tool_path_turns')
        if exact_member and not auxiliary:
            cohorts.append('crew_exact_task_members')
        if not auxiliary and (named_worker or related or tool_reference):
            cohorts.append('crew_related_union')
        start, end = timestamp(turn.get('started_at')), timestamp(turn.get('ended_at'))
        clipped = max(0, (min(end, upper) - max(start, lower)).total_seconds()) if start and end else None
        record = {'thread_id': source['thread_id'], 'turn_id': source['turn_id'], 'title': entry.get('title'), 'first_user_text': hint, 'agent_role': session.get('agent_role'), 'agent_path': agent_path, 'parent_thread_id': session.get('parent_thread_id'), 'role': source['role'], 'purpose': 'review_text_hint' if purpose_review else 'unclassified', 'purpose_evidence': 'agent path or first user request text; not inferred from model', 'cohorts': cohorts, 'turn_state': source['turn_state'], 'completion': turn.get('completion'), 'started_at': turn.get('started_at'), 'ended_at': turn.get('ended_at'), 'clipped_turn_seconds': clipped, 'tool_calls': turn.get('tool_calls', 0), 'large_tool_outputs': turn.get('large_tool_outputs', 0), 'tool_output_characters': turn.get('tool_output_characters', 0), 'crew_tool_references': turn.get('crew_tool_references', []), 'fork_modes': turn.get('fork_modes', {}), 'original_path': entry['rollout_path'], 'canonical_path': source['path'], **event_summary(source['events'], rates)}
        record['spawn_attempts'] = sum(record['fork_modes'].values())
        record['failed_spawns'] = turn.get('failed_spawns', 0)
        record['acceptance'] = 'unknown'
        if key in links:
            record['linked_root_turn_id'] = links[key][1]
            record['parent_in_window'] = links[key] in metadata if links[key] in parents else None
        turns.append(record)
        roots = turn.get('root_turn_ids', [])
        for event in source['events']:
            e = dict(event, role=source['role'], purpose=record['purpose'], cohorts=cohorts, thread_id=source['thread_id'], turn_id=source['turn_id'], original_path=entry['rollout_path'])
            e['root_group_id'] = event.get('root_turn_id') or (source['turn_id'] if source['role'] == 'coordinator' else roots[0] if len(roots) == 1 else 'unlinked:' + source['turn_id'])
            all_events.append(e)
    scopes = {}
    for cohort in ['collaboration_parent_turns', 'collaboration_worker_turns', 'crew_confirmed_workers',
                   'crew_unknown_workers', 'all_user_work', 'crew_related_union', 'crew_named_workers',
                   'crew_linked_parent_turns', 'crew_tool_path_turns', 'crew_exact_task_members',
                   'system_auxiliary_observed']:
        events = [e for e in all_events if cohort in e['cohorts']]
        rows = [t for t in turns if cohort in t['cohorts']]
        scopes[cohort] = {'summary': event_summary(events, rates), 'turn_count': len(rows), 'thread_count': len({t['thread_id'] for t in rows}), 'unmetered_turns': sum(not t['event_count'] for t in rows), 'turn_states': dict(Counter(t['turn_state'] for t in rows)), 'models': group_events(events, lambda e: e.get('model') or 'unknown', rates), 'model_efforts': group_events(events, lambda e: (e.get('model') or 'unknown') + '/' + (e.get('effort') or 'unknown'), rates), 'roles': group_events(events, lambda e: e['role'], rates), 'purposes': group_events(events, lambda e: e['purpose'], rates), 'daily': group_events(events, lambda e: timestamp(e['timestamp']).astimezone(ZoneInfo(zone)).date().isoformat(), rates)}
    tasks = group_events([e for e in all_events if 'crew_related_union' in e['cohorts']], lambda e: e['root_group_id'], rates)
    for root, task in tasks.items():
        members = [e for e in all_events if 'crew_related_union' in e['cohorts'] and e['root_group_id'] == root]
        task['roles'] = group_events(members, lambda e: e['role'], rates)
        task['turns'] = sorted({(e['thread_id'], e['turn_id']) for e in members})
    findings = {'window': {key: inventory[key] for key in ['start_inclusive_utc', 'end_exclusive_utc']}, 'timezone': zone, 'coverage': {'candidate_threads': inventory['candidate_count'], 'available_sources': len(prepared['sources']), 'missing_paths': inventory['missing_paths'], 'preparation_failures': prepared['failures'], 'meter_failures': meter_failures, 'parse_errors': sum(p['parse_errors'] for p in prepared['sources']), 'undated_usage_records_excluded': undated, 'included_turns': len(turns), 'native_deduplication': report.get('deduplication'), 'empty_usage_turns': sum(not t['event_count'] for t in turns)}, 'cohort_definitions': {'all_user_work': 'root chats and spawned workers; system auxiliary sources separately observed', 'crew_named_workers': 'session/index explicitly names one of shipped crew roles; does not prove skill workflow acceptance', 'crew_linked_parent_turns': 'in-window coordinators of fingerprint-matched workers', 'crew_tool_path_turns': 'actual tool-call text references a crew skill/contract/executor path; reference is not proof of call success', 'crew_exact_task_members': 'confirmed crew workers and their in-window parent turns', 'crew_related_union': 'broad reference set incl. named roles, path hits and their linked tasks, not a dispatch count', 'system_auxiliary_observed': 'subagent.other source, including safety helpers; excluded from user-task cost estimates'}, 'cost_basis': rates_doc, 'scopes': scopes, 'crew_root_tasks': tasks}
    findings['cohort_definitions'].update(
        collaboration_parent_turns='active parent turns linked by thread and native root turn, regardless of crew',
        collaboration_worker_turns='active worker turns with a parent thread and one native root ID, including continuations',
        crew_confirmed_workers='linked workers sharing a brief fingerprint with the parent, not proof of acceptance',
        crew_unknown_workers='linked workers without a matching fingerprint')
    findings['coverage']['brief_fingerprints_collected'] = prepared.get('brief_fingerprints_collected', False)
    findings['collaboration'] = {
        'parent_turns': len(linked_parents & metadata.keys()),
        'roots_outside_window': len(linked_parents - metadata.keys()),
        'roots_not_observed': len(set(links.values()) - parents.keys()),
        'worker_threads': len({thread for thread, turn in links}),
        'worker_turns': len(links),
        'crew_worker_turns': len(crew_workers),
        'unknown_worker_turns': len(links) - len(crew_workers),
        'failed_spawns': sum(t['failed_spawns'] for t in turns if 'all_user_work' in t['cohorts']),
        'spawn_attempts': sum(t['spawn_attempts'] for t in turns if 'all_user_work' in t['cohorts']),
    }
    write_json(output / 'audit-summary.json', findings)
    with (output / 'turns.jsonl').open('w') as stream:
        for record in turns:
            stream.write(json.dumps(record, ensure_ascii=False) + '\n')
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-db', type=Path, default=Path.home() / '.codex/state_5.sqlite')
    parser.add_argument('--start-date', required=True)
    parser.add_argument('--end-date', required=True, help='inclusive calendar end date')
    parser.add_argument('--timezone', default='Asia/Shanghai')
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--discover-only', action='store_true')
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--reuse-prepared', action='store_true')
    parser.add_argument('--rates-json', type=Path)
    args = parser.parse_args()
    lower, upper = date_window(args.start_date, args.end_date, args.timezone)
    inventory_path = args.output_dir / 'inventory.json'
    inventory = json.loads(inventory_path.read_text()) if args.reuse_prepared else discover(args.state_db, lower, upper)
    if args.reuse_prepared and (inventory['start_inclusive_utc'] != lower.isoformat() or inventory['end_exclusive_utc'] != upper.isoformat()):
        raise ValueError('prepared metadata belongs to a different date window; prepare again')
    if not args.reuse_prepared:
        write_json(inventory_path, inventory)
    if args.discover_only:
        print(json.dumps({'candidate_count': inventory['candidate_count'], 'candidate_bytes': inventory['candidate_bytes'], 'missing_count': len(inventory['missing_paths'])}, ensure_ascii=False))
        return 0
    prepared = json.loads((args.output_dir / 'prepared-index.json').read_text()) if args.reuse_prepared else prepare(inventory, args.output_dir, lower, upper)
    if args.prepare_only:
        print(json.dumps({'prepared_sources': len(prepared['sources']), 'failures': len(prepared['failures']), 'missing': len(inventory['missing_paths'])}, ensure_ascii=False))
        return 0
    rates_doc = validate_rates(json.loads(args.rates_json.read_text())) if args.rates_json else {'rates': {}, 'note': 'no rates supplied; token attribution only'}
    findings = aggregate(prepared, inventory, args.output_dir, lower, upper, rates_doc, args.timezone)
    print(json.dumps({'output_dir': str(args.output_dir), 'coverage': {key: value for key, value in findings['coverage'].items() if key not in ['native_deduplication', 'missing_paths']}, 'collaboration': findings['collaboration'], 'crew_models': findings['scopes']['crew_related_union']['models']}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
