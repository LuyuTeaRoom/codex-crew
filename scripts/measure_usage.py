#!/usr/bin/env python3
"""Measure token usage already present in local Codex rollout JSONL files."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys


FIELDS = (
    "input_tokens", "cached_input_tokens", "output_tokens",
    "reasoning_output_tokens", "total_tokens",
)
END_EVENTS = {
    "task_complete", "turn_complete", "turn_completed", "turn_aborted",
    "task_failed", "turn_failed", "task_cancelled", "turn_cancelled",
}
ROLES = {"coordinator", "worker"}


def valid_count(value):
    return value if type(value) is int and value >= 0 else None


def normalize_usage(data: dict) -> dict:
    result = {field: valid_count(data.get(field)) for field in FIELDS}
    if result["input_tokens"] is not None and result["cached_input_tokens"] is not None:
        if result["cached_input_tokens"] > result["input_tokens"]:
            raise ValueError("cached_input_tokens exceeds input_tokens")
    if result["output_tokens"] is not None and result["reasoning_output_tokens"] is not None:
        if result["reasoning_output_tokens"] > result["output_tokens"]:
            raise ValueError("reasoning_output_tokens exceeds output_tokens")
    return result


def add_usage(events: list[dict]) -> dict:
    result = {}
    for field in FIELDS:
        values = [event["usage"].get(field) for event in events]
        result[field] = sum(values) if values and all(value is not None for value in values) else None
    input_tokens, cached = result["input_tokens"], result["cached_input_tokens"]
    result["non_cached_input_tokens"] = input_tokens - cached if input_tokens is not None and cached is not None else None
    return result


def _payload(row: dict) -> dict:
    value = row.get("payload")
    return value if isinstance(value, dict) else {}


def _info(row: dict) -> dict:
    value = _payload(row).get("info")
    return value if isinstance(value, dict) else {}


def _response(row: dict) -> dict:
    value = _payload(row).get("response")
    return value if isinstance(value, dict) else {}


def _text_id(*values) -> str | None:
    for value in values:
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value):
            return str(value)
    return None


def _thread_id(row: dict) -> str | None:
    payload = _payload(row)
    info = _info(row)
    response = _response(row)
    return _text_id(row.get("thread_id"), payload.get("thread_id"), info.get("thread_id"), response.get("thread_id"))


def _turn_id(row: dict) -> str | None:
    payload = _payload(row)
    info = _info(row)
    response = _response(row)
    return _text_id(row.get("turn_id"), payload.get("turn_id"), info.get("turn_id"), response.get("turn_id"))


def _root_turn_id(row: dict) -> str | None:
    payload = _payload(row)
    info = _info(row)
    response = _response(row)
    return _text_id(row.get("root_turn_id"), payload.get("root_turn_id"), info.get("root_turn_id"), response.get("root_turn_id"))


def _timestamp(row: dict):
    return row.get("timestamp") or _payload(row).get("timestamp")


def _event_kind(row: dict) -> str | None:
    payload = _payload(row)
    row_type = row.get("type")
    if row_type in {"turn_context", "token_usage_record"}:
        return row_type
    if row_type in {"event_msg", "response_item"}:
        value = payload.get("type")
        return value if isinstance(value, str) else None
    value = payload.get("type")
    return value if isinstance(value, str) else (row_type if isinstance(row_type, str) else None)


def _explicit_response_field(row: dict, name: str) -> str | None:
    payload = _payload(row)
    info = _info(row)
    response = _response(row)
    if name == "effort":
        response_reasoning = response.get("reasoning") if isinstance(response.get("reasoning"), dict) else {}
        payload_reasoning = payload.get("reasoning") if isinstance(payload.get("reasoning"), dict) else {}
        info_reasoning = info.get("reasoning") if isinstance(info.get("reasoning"), dict) else {}
        row_reasoning = row.get("reasoning") if isinstance(row.get("reasoning"), dict) else {}
        return _text_id(
            response.get("effort"), response_reasoning.get("effort"), response.get("reasoning_effort"),
            payload.get("effort"), payload_reasoning.get("effort"), payload.get("reasoning_effort"),
            info.get("effort"), info_reasoning.get("effort"), info.get("reasoning_effort"),
            row.get("effort"), row_reasoning.get("effort"), row.get("reasoning_effort"),
        )
    return _text_id(response.get(name), payload.get(name), info.get(name), row.get(name))


def _context_field(row: dict, name: str) -> str | None:
    payload = _payload(row)
    if name == "effort":
        row_reasoning = row.get("reasoning") if isinstance(row.get("reasoning"), dict) else {}
        payload_reasoning = payload.get("reasoning") if isinstance(payload.get("reasoning"), dict) else {}
        return _text_id(payload.get("effort"), payload.get("reasoning_effort"),
                        payload_reasoning.get("effort"), row.get("effort"),
                        row.get("reasoning_effort"), row_reasoning.get("effort"))
    return _text_id(payload.get(name), row.get(name))


def _usage_candidates(row: dict) -> list[tuple[dict, str]]:
    payload = _payload(row)
    info = _info(row)
    response = _response(row)
    candidates = []
    for owner in (row, payload, info, response):
        for key in ("usage", "last_token_usage"):
            value = owner.get(key)
            if isinstance(value, dict):
                candidates.append((value, key))
    return candidates


def _native_response_id(row: dict) -> str | None:
    payload = _payload(row)
    info = _info(row)
    response = _response(row)
    value = _text_id(row.get("response_id"), payload.get("response_id"),
                     info.get("response_id"), response.get("response_id"), response.get("id"))
    if value:
        return value
    if _event_kind(row) in {"response", "response.completed", "response_completed", "token_usage_record"}:
        return _text_id(payload.get("id"), row.get("id"))
    return None


def _end_event(kind: str) -> bool:
    return kind in END_EVENTS


def _base_source(source: dict) -> dict:
    path = Path(source["path"]).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    if source.get("role") not in ROLES:
        raise ValueError("source role must be coordinator or worker")
    if not _text_id(source.get("thread_id")) or not _text_id(source.get("turn_id")):
        raise ValueError("source requires thread_id and turn_id")
    return {
        "path": str(path),
        "thread_id": _text_id(source["thread_id"]),
        "turn_id": _text_id(source["turn_id"]),
        "role": source["role"],
        "root_turn_id": _text_id(source.get("root_turn_id")),
    }


def _new_turn(path: str, thread_id: str | None, turn_id: str, role: str) -> dict:
    return {
        "path": path,
        "thread_id": thread_id,
        "turn_id": turn_id,
        "root_turn_id": None,
        "role": role,
        "started": False,
        "ended_at": None,
        "completion_kind": None,
        "agent_waits": {},
        "native_records": {},
        "native_usage_found": False,
        "cumulative_events": [],
    }


def _turn_source(bucket: dict, parse_errors: int) -> dict:
    events = list(bucket["native_records"].values()) if bucket["native_usage_found"] else bucket["cumulative_events"]
    method = "native_response_usage" if bucket["native_usage_found"] else "cumulative_total_delta"
    turn_state = "complete" if bucket["ended_at"] else ("snapshot" if bucket["started"] else "not_found")
    return {
        "path": bucket["path"],
        "thread_id": bucket["thread_id"],
        "turn_id": bucket["turn_id"],
        "root_turn_id": bucket["root_turn_id"],
        "role": bucket["role"],
        "turn_state": turn_state,
        "completion_kind": bucket["completion_kind"],
        "ended_at": bucket["ended_at"],
        "method": method,
        "agent_waits": bucket["agent_waits"],
        "events": events,
        "event_count": len(events),
        "parse_errors": parse_errors,
        "usage": add_usage(events),
    }


def extract_rollout(path, *, thread_id=None, role="coordinator") -> list[dict]:
    """Stream one JSONL rollout and return per-turn usage events with local attribution."""
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(resolved)
    if role not in ROLES:
        raise ValueError("source role must be coordinator or worker")
    requested_thread = _text_id(thread_id)
    turns = {}
    active_by_thread = {}
    context_by_turn = {}
    thread_context = {}
    last_cumulative = {}
    cumulative_model_changed = {}
    cumulative_effort_changed = {}
    seen_response_identity = {}
    parse_errors = 0
    with resolved.open("r", encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                parse_errors += 1
                continue
            if not isinstance(row, dict):
                continue
            explicit_thread = _thread_id(row)
            if requested_thread is not None and explicit_thread is not None and explicit_thread != requested_thread:
                continue
            current_thread = requested_thread or explicit_thread
            kind = _event_kind(row)
            explicit_turn = _turn_id(row)
            if requested_thread is None and explicit_thread is None and explicit_turn is not None:
                candidates = {thread for thread, known_turn in turns if thread is not None and known_turn == explicit_turn}
                if len(candidates) == 1:
                    current_thread = next(iter(candidates))
            if requested_thread is None and explicit_thread is not None and explicit_turn is not None:
                implicit_key = (None, str(explicit_turn))
                explicit_key = (explicit_thread, str(explicit_turn))
                if implicit_key in turns and explicit_key not in turns:
                    bucket = turns.pop(implicit_key)
                    bucket["thread_id"] = explicit_thread
                    turns[explicit_key] = bucket
                    if active_by_thread.get(None) == str(explicit_turn):
                        active_by_thread.pop(None, None)
                        active_by_thread[explicit_thread] = str(explicit_turn)
                    if implicit_key in context_by_turn:
                        context_by_turn[explicit_key] = context_by_turn.pop(implicit_key)
                    if None in last_cumulative:
                        last_cumulative[explicit_thread] = last_cumulative.pop(None)
                    if None in thread_context:
                        thread_context[explicit_thread] = thread_context.pop(None)
                    if None in cumulative_model_changed:
                        cumulative_model_changed[explicit_thread] = cumulative_model_changed.pop(None)
                    if None in cumulative_effort_changed:
                        cumulative_effort_changed[explicit_thread] = cumulative_effort_changed.pop(None)
                    for response_id, event in bucket["native_records"].items():
                        event["thread_id"] = explicit_thread
                        if isinstance(response_id, str) and response_id in seen_response_identity:
                            seen_response_identity[response_id] = ((explicit_thread, str(explicit_turn)), event)
                    for event in bucket["cumulative_events"]:
                        event["thread_id"] = explicit_thread
            turn = explicit_turn or active_by_thread.get(current_thread)
            if kind == "task_started" and explicit_turn:
                active_by_thread[current_thread] = explicit_turn
                turn = explicit_turn
            if turn is not None:
                turn = str(turn)
                key = (current_thread, turn)
                bucket = turns.setdefault(key, _new_turn(str(resolved), current_thread, turn, role))
                root_id = _root_turn_id(row)
                if root_id is not None:
                    if bucket["root_turn_id"] not in (None, root_id):
                        raise ValueError(f"conflicting root_turn_id for {current_thread}:{turn} at {resolved}:{number}")
                    bucket["root_turn_id"] = root_id
                if kind == "task_started":
                    bucket["started"] = True
                if kind == "turn_context":
                    prior_model, prior_effort = context_by_turn.get(key, (None, None))
                    context_model = _context_field(row, "model")
                    context_effort = _context_field(row, "effort")
                    model = context_model or prior_model
                    if context_model is not None and context_model != prior_model:
                        effort = context_effort
                    else:
                        effort = context_effort or prior_effort
                    context_by_turn[key] = (model, effort)
                    prior_thread_model, prior_thread_effort = thread_context.get(current_thread, (None, None))
                    if model != prior_thread_model and current_thread in last_cumulative:
                        cumulative_model_changed[current_thread] = True
                    if effort != prior_thread_effort and current_thread in last_cumulative:
                        cumulative_effort_changed[current_thread] = True
                    thread_context[current_thread] = (model, effort)
                    bucket["started"] = True
                elif kind != "task_started" and not _end_event(kind or ""):
                    if _native_response_id(row) or kind == "token_count":
                        bucket["started"] = True

                if row.get("type") == "response_item" and kind in ("function_call", "function_call_output"):
                    payload = _payload(row)
                    call_id = _text_id(payload.get("call_id"))
                    waits = bucket["agent_waits"]
                    if call_id and kind == "function_call" and payload.get("name") == "wait_agent":
                        waits.setdefault(call_id, None)
                    elif call_id in waits and kind == "function_call_output":
                        output = payload.get("output")
                        if isinstance(output, str):
                            try:
                                output = json.loads(output)
                            except ValueError:
                                output = None
                        if isinstance(output, dict) and isinstance(output.get("timed_out"), bool):
                            waits[call_id] = output["timed_out"]

                response_id = _native_response_id(row)
                candidates = _usage_candidates(row)
                response_usage = next((usage for usage, _ in candidates), None)
                response_kind = kind in {"token_usage_record", "response", "response.completed", "response_completed"}
                if response_usage is not None and (response_kind or response_id):
                    normalized = normalize_usage(response_usage)
                    explicit_model = _explicit_response_field(row, "model")
                    explicit_effort = _explicit_response_field(row, "effort")
                    context_model, context_effort = context_by_turn.get(key, (None, None))
                    model = explicit_model or context_model
                    model_source = "response" if explicit_model else ("turn_context" if context_model else "unknown")
                    if explicit_effort:
                        effort, effort_source = explicit_effort, "response"
                    elif model and context_model == model and context_effort:
                        effort, effort_source = context_effort, "turn_context"
                    else:
                        effort, effort_source = "unknown", "unknown"
                    original_line = row.get("original_line")
                    evidence_line = original_line if type(original_line) is int and original_line > 0 else number
                    event = {
                        "timestamp": _timestamp(row),
                        "line": evidence_line,
                        "source_line": number,
                        "thread_id": current_thread,
                        "turn_id": turn,
                        "root_turn_id": bucket["root_turn_id"],
                        "response_id": response_id,
                        "model": model or "unknown",
                        "effort": effort,
                        "model_source": model_source,
                        "effort_source": effort_source,
                        "usage": normalized,
                    }
                    if type(original_line) is int and original_line > 0:
                        event["original_line"] = original_line
                    if response_id:
                        previous_identity = seen_response_identity.get(response_id)
                        if previous_identity is not None:
                            previous_key, previous_event = previous_identity
                            if previous_key != (current_thread, turn) or (
                                previous_event.get("root_turn_id") and bucket["root_turn_id"] and
                                previous_event["root_turn_id"] != bucket["root_turn_id"]
                            ):
                                raise ValueError(f"conflicting response identity for {response_id} at {resolved}:{number}")
                            stored = bucket["native_records"][response_id]
                            if stored.get("usage_missing"):
                                bucket["native_records"][response_id] = event
                                seen_response_identity[response_id] = ((current_thread, turn), event)
                                bucket["native_usage_found"] = True
                                continue
                            prior_usage = stored.get("usage")
                            if prior_usage is not None and prior_usage != normalized:
                                raise ValueError(f"conflicting usage for response_id {response_id} at {resolved}:{number}")
                            if stored.get("model") != event["model"] or stored.get("effort") != event["effort"]:
                                raise ValueError(f"conflicting response attribution for {response_id} at {resolved}:{number}")
                            if stored.get("root_turn_id") is None and event["root_turn_id"] is not None:
                                stored["root_turn_id"] = event["root_turn_id"]
                            continue
                        seen_response_identity[response_id] = ((current_thread, turn), event)
                        bucket["native_records"][response_id] = event
                    else:
                        bucket["native_records"][("line", number)] = event
                    bucket["native_usage_found"] = True
                elif response_id:
                    # Preserve the legacy unknown-usage event when another native response
                    # in this turn supplies counts; it is never treated as zero.
                    context_model, context_effort = context_by_turn.get(key, (None, None))
                    event = {
                        "timestamp": _timestamp(row),
                        "line": number,
                        "source_line": number,
                        "thread_id": current_thread,
                        "turn_id": turn,
                        "root_turn_id": bucket["root_turn_id"],
                        "response_id": response_id,
                        "model": context_model or "unknown",
                        "effort": context_effort if context_model else "unknown",
                        "model_source": "turn_context" if context_model else "unknown",
                        "effort_source": "turn_context" if context_model and context_effort else "unknown",
                        "usage": {field: None for field in FIELDS},
                        "usage_missing": True,
                    }
                    previous_identity = seen_response_identity.get(response_id)
                    if previous_identity is None:
                        seen_response_identity[response_id] = ((current_thread, turn), event)
                        bucket["native_records"][response_id] = event
                    else:
                        prior_key, prior_event = previous_identity
                        if prior_key != (current_thread, turn) or (
                            prior_event.get("root_turn_id") and bucket["root_turn_id"] and
                            prior_event["root_turn_id"] != bucket["root_turn_id"]
                        ):
                            raise ValueError(f"conflicting response identity for {response_id} at {resolved}:{number}")
                        stored = bucket["native_records"][response_id]
                        if stored.get("root_turn_id") is None and bucket["root_turn_id"] is not None:
                            stored["root_turn_id"] = bucket["root_turn_id"]

                if kind == "token_count":
                    cumulative = _info(row).get("total_token_usage")
                    if isinstance(cumulative, dict):
                        current = normalize_usage(cumulative)
                        previous = last_cumulative.get(current_thread)
                        delta = {}
                        for field in FIELDS:
                            value = current[field]
                            old_value = previous.get(field) if previous is not None else 0
                            if value is None or old_value is None:
                                delta[field] = None
                            elif value < old_value:
                                raise ValueError(f"cumulative usage reset at {resolved}:{number}; cannot safely difference this source")
                            else:
                                delta[field] = value - old_value
                        if turn is not None:
                            model, effort = context_by_turn.get(key, (None, None))
                            thread_model, thread_effort = thread_context.get(current_thread, (None, None))
                            model_certain = (previous is not None and model and model == thread_model and
                                             not cumulative_model_changed.get(current_thread, False))
                            effort_certain = (model_certain and effort and effort == thread_effort and
                                              not cumulative_effort_changed.get(current_thread, False))
                            original_line = row.get("original_line")
                            evidence_line = original_line if type(original_line) is int and original_line > 0 else number
                            bucket["cumulative_events"].append({
                                "timestamp": _timestamp(row),
                                "line": evidence_line,
                                "source_line": number,
                                "thread_id": current_thread,
                                "turn_id": turn,
                                "root_turn_id": bucket["root_turn_id"],
                                "model": model if model_certain else "unknown",
                                "effort": effort if effort_certain else "unknown",
                                "model_source": "turn_context" if model_certain else "unknown",
                                "effort_source": "turn_context" if effort_certain else "unknown",
                                "usage": delta,
                            })
                        last_cumulative[current_thread] = current
                        cumulative_model_changed[current_thread] = False
                        cumulative_effort_changed[current_thread] = False

            if kind and _end_event(kind) and turn is not None:
                bucket["ended_at"] = _timestamp(row)
                bucket["completion_kind"] = kind
                if active_by_thread.get(current_thread) == turn:
                    active_by_thread.pop(current_thread, None)

    return [_turn_source(bucket, parse_errors) for bucket in turns.values()]


def _empty_source(base: dict) -> dict:
    events = []
    return {
        **base,
        "turn_state": "not_found",
        "completion_kind": None,
        "ended_at": None,
        "method": "cumulative_total_delta",
        "events": events,
        "event_count": 0,
        "parse_errors": 0,
        "usage": add_usage(events),
    }


def extract_source(source: dict) -> dict:
    """Compatibility wrapper that returns one requested turn from a rollout."""
    base = _base_source(source)
    extracted = extract_rollout(base["path"], thread_id=base["thread_id"], role=base["role"])
    for item in extracted:
        if item["thread_id"] == base["thread_id"] and item["turn_id"] == base["turn_id"]:
            if base["root_turn_id"] and item["root_turn_id"] not in (None, base["root_turn_id"]):
                raise ValueError(f"source root_turn_id conflicts with rollout: {base['path']}")
            return item
    return _empty_source(base)
def load_sources(args: argparse.Namespace) -> list[dict]:
    if args.source_json:
        config_path = Path(args.source_json).expanduser().resolve()
        data = json.loads(config_path.read_text())
        raw_sources = data.get("sources") if isinstance(data, dict) else data
        if not isinstance(raw_sources, list):
            raise ValueError("source JSON must be a list or an object with a sources list")
        sources = []
        for entry in raw_sources:
            if not isinstance(entry, dict):
                raise ValueError("each source must be an object")
            resolved = dict(entry)
            source_path = Path(resolved["path"]).expanduser()
            if not source_path.is_absolute():
                resolved["path"] = str(config_path.parent / source_path)
            sources.append(resolved)
    else:
        if not all((args.rollout, args.thread_id, args.turn_id, args.role)):
            raise ValueError("provide --source-json or all of --rollout, --thread-id, --turn-id, and --role")
        sources = [{
            "path": args.rollout,
            "thread_id": args.thread_id,
            "turn_id": args.turn_id,
            "role": args.role,
        }]
    for source in sources:
        if source.get("role") not in ROLES:
            raise ValueError("source role must be coordinator or worker")
        if not all(source.get(key) for key in ("path", "thread_id", "turn_id")):
            raise ValueError("each source requires path, thread_id, turn_id, and role")
    return sources


def _sum_sources(sources: list[dict]) -> dict:
    result = {}
    for field in FIELDS:
        values = [source["usage"].get(field) for source in sources]
        result[field] = sum(values) if values and all(value is not None for value in values) else None
    input_tokens, cached = result["input_tokens"], result["cached_input_tokens"]
    result["non_cached_input_tokens"] = input_tokens - cached if input_tokens is not None and cached is not None else None
    return result


def _state(sources: list[dict]) -> str:
    states = {source["turn_state"] for source in sources}
    if sources and states == {"complete"}:
        return "complete"
    if "snapshot" in states:
        return "snapshot"
    return "not_found" if sources else "no_sources"


def _summary(events: list[dict], source_keys: set) -> dict:
    return {"event_count": len(events), "source_count": len(source_keys), "usage": add_usage(events)}


def build_report_from_extracted(sources: list[dict]) -> dict:
    """Aggregate already-extracted turns, for callers that filter events before reporting."""
    extracted = []
    seen_source_keys = {}
    for raw in sources:
        if not isinstance(raw, dict) or not all(key in raw for key in ("path", "thread_id", "turn_id", "role")):
            raise ValueError("each extracted source requires path, thread_id, turn_id, and role")
        if raw["role"] not in ROLES:
            raise ValueError("source role must be coordinator or worker")
        source = dict(raw)
        source["events"] = [dict(event) for event in raw.get("events", [])]
        key = (str(source["path"]), str(source["thread_id"]), str(source["turn_id"]))
        prior_role = seen_source_keys.get(key)
        if prior_role:
            if prior_role != source["role"]:
                raise ValueError(f"duplicate source is assigned conflicting roles: {source['path']}")
            continue
        seen_source_keys[key] = source["role"]
        extracted.append(source)

    seen_response_ids = {}
    cross_source_duplicates = []
    identity_conflicts = []
    for source in extracted:
        if source.get("method") != "native_response_usage":
            source["event_count"] = len(source["events"])
            source["usage"] = add_usage(source["events"])
            continue
        raw_events = source["events"]
        source["raw_event_count"] = len(raw_events)
        unique = []
        for event in raw_events:
            response_id = event.get("response_id")
            if not response_id:
                unique.append(event)
                continue
            identity = (event.get("thread_id", source["thread_id"]),
                        event.get("turn_id", source["turn_id"]), event.get("root_turn_id"))
            previous = seen_response_ids.get(response_id)
            if previous is not None:
                prior_source, prior_identity, prior_event = previous
                identity_conflict = (
                    prior_identity[0] != identity[0] or prior_identity[1] != identity[1] or
                    (prior_identity[2] is not None and identity[2] is not None and prior_identity[2] != identity[2])
                )
                usage_conflict = prior_event.get("usage") != event.get("usage")
                duplicate = {
                    "response_id": response_id,
                    "source": source["path"],
                    "first_source": prior_source["path"],
                    "source_thread_id": source["thread_id"],
                    "source_turn_id": source["turn_id"],
                    "first_thread_id": prior_source["thread_id"],
                    "first_turn_id": prior_source["turn_id"],
                    "identity_conflict": identity_conflict,
                    "usage_conflict": usage_conflict,
                }
                cross_source_duplicates.append(duplicate)
                if prior_identity[2] is None and identity[2] is not None:
                    prior_identity = (prior_identity[0], prior_identity[1], identity[2])
                    prior_event["root_turn_id"] = identity[2]
                    if prior_source.get("root_turn_id") is None:
                        prior_source["root_turn_id"] = identity[2]
                    seen_response_ids[response_id] = (prior_source, prior_identity, prior_event)
                if identity_conflict:
                    identity_conflicts.append({
                        **duplicate,
                        "first_identity": {"thread_id": prior_identity[0], "turn_id": prior_identity[1],
                                           "root_turn_id": prior_identity[2]},
                        "duplicate_identity": {"thread_id": identity[0], "turn_id": identity[1],
                                                "root_turn_id": identity[2]},
                    })
                continue
            seen_response_ids[response_id] = (source, identity, event)
            unique.append(event)
        source["duplicate_response_ids"] = [
            item["response_id"] for item in cross_source_duplicates
            if item["source"] == source["path"] and item["source_thread_id"] == source["thread_id"]
            and item["source_turn_id"] == source["turn_id"]
        ]
        source["events"] = unique
        source["event_count"] = len(unique)
        if not unique and source["raw_event_count"]:
            # Every observed response ID was already counted in an earlier source.
            source["usage"] = {field: 0 for field in FIELDS}
            source["usage"]["non_cached_input_tokens"] = 0
        else:
            source["usage"] = add_usage(unique)

    roles = {}
    for role in sorted(ROLES):
        rows = [source for source in extracted if source["role"] == role]
        roles[role] = {"source_count": len(rows), "turn_state": _state(rows), "usage": _sum_sources(rows)}

    model_events = {}
    effort_events = {}
    role_model_events = {}
    for source in extracted:
        for event in source["events"]:
            model = event.get("model") or "unknown"
            effort = event.get("effort") or "unknown"
            model_events.setdefault(model, []).append(event)
            effort_events.setdefault(model, {}).setdefault(effort, []).append(event)
            role_model_events.setdefault(source["role"], {}).setdefault(model, []).append(event)
    source_keys_by_model = {}
    source_keys_by_effort = {}
    source_keys_by_role_model = {}
    for source in extracted:
        source_key = (source["path"], source["thread_id"], source["turn_id"])
        for event in source["events"]:
            model = event.get("model") or "unknown"
            effort = event.get("effort") or "unknown"
            source_keys_by_model.setdefault(model, set()).add(source_key)
            source_keys_by_effort.setdefault((model, effort), set()).add(source_key)
            source_keys_by_role_model.setdefault((source["role"], model), set()).add(source_key)
    models = {model: _summary(events, source_keys_by_model[model]) for model, events in model_events.items()}
    model_efforts = {
        model: {effort: _summary(events, source_keys_by_effort[(model, effort)]) for effort, events in efforts.items()}
        for model, efforts in effort_events.items()
    }
    roles_by_model = {
        role: {model: _summary(events, source_keys_by_role_model[(role, model)]) for model, events in models_for_role.items()}
        for role, models_for_role in role_model_events.items()
    }

    cumulative_sources = [source for source in extracted if source.get("method") == "cumulative_total_delta"]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "turn_state": _state(extracted),
        "accounting": {
            "cached_input_tokens": "subset of input_tokens",
            "reasoning_output_tokens": "subset of output_tokens",
            "total_tokens": "reported total; not added to input or output",
            "non_cached_input_tokens": "input_tokens minus cached_input_tokens when both are known",
            "per_source_method": "Each turn uses native response usage if available; otherwise cumulative total deltas. The two methods are never added for the same turn.",
            "unknown_model": "Usage without a response model or same-turn turn_context model is grouped as unknown.",
            "cumulative_source_note": "No response id is fabricated. Cumulative sources have no cross-source response-id deduplication." if cumulative_sources else None,
        },
        "sources": extracted,
        "roles": roles,
        "combined_usage": _sum_sources(extracted),
        "models": models,
        "model_efforts": model_efforts,
        "roles_by_model": roles_by_model,
        "deduplication": {
            "native_response_id_duplicates": cross_source_duplicates,
            "native_response_id_identity_conflicts": identity_conflicts,
            "cumulative_sources_without_response_ids": len(cumulative_sources),
        },
    }


def build_report(raw_sources: list[dict]) -> dict:
    bases = [_base_source(raw) for raw in raw_sources]
    requested_threads = {}
    for base in bases:
        requested_threads.setdefault(base["path"], set()).add(base["thread_id"])
    cache = {}
    extracted_sources = []
    seen_source_keys = {}
    for base in bases:
        key = (base["path"], base["thread_id"], base["turn_id"])
        prior_role = seen_source_keys.get(key)
        if prior_role:
            if prior_role != base["role"]:
                raise ValueError(f"duplicate source is assigned conflicting roles: {base['path']}")
            continue
        seen_source_keys[key] = base["role"]
        if base["path"] not in cache:
            threads = requested_threads[base["path"]]
            default_thread = next(iter(threads)) if len(threads) == 1 else None
            cache[base["path"]] = extract_rollout(base["path"], thread_id=default_thread, role="coordinator")
        match = next((dict(source) for source in cache[base["path"]]
                      if source["thread_id"] == base["thread_id"] and source["turn_id"] == base["turn_id"]), None)
        if match is None:
            match = _empty_source(base)
        elif base["root_turn_id"]:
            if match["root_turn_id"] not in (None, base["root_turn_id"]):
                raise ValueError(f"source root_turn_id conflicts with rollout: {base['path']}")
            match["root_turn_id"] = base["root_turn_id"]
        match["role"] = base["role"]
        extracted_sources.append(match)
    report = build_report_from_extracted(extracted_sources)
    # Count only observed coordinator calls. A retry with a new ID is a new wait.
    waits = {}
    for source in extracted_sources:
        if source["role"] == "coordinator":
            for call_id, outcome in source.get("agent_waits", {}).items():
                key = (source["thread_id"], source["turn_id"], call_id)
                if waits.get(key) is None:
                    waits[key] = outcome
    report["coordinator_waits"] = {
        "observed": len(waits), "timed_out": sum(v is True for v in waits.values()),
        "unknown_outcome": sum(v is None for v in waits.values()),
    }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-json", help="JSON list of rollout sources")
    parser.add_argument("--rollout", help="single local rollout JSONL path")
    parser.add_argument("--thread-id")
    parser.add_argument("--turn-id")
    parser.add_argument("--role", choices=sorted(ROLES))
    parser.add_argument("--by-role-model", action="store_true",
                        help="also print the report's per-role model totals without individual events")
    parser.add_argument("--output", required=True, help="report JSON output path")
    args = parser.parse_args()
    try:
        report = build_report(load_sources(args))
        output = Path(args.output).expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        summary = {"output": str(output), "turn_state": report["turn_state"], "combined_usage": report["combined_usage"]}
        if args.by_role_model:
            summary["roles_by_model"] = report["roles_by_model"]
            summary["coordinator_waits"] = report["coordinator_waits"]
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
