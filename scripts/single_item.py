#!/usr/bin/env python3
"""Start one explicitly approved command or inspect its existing managed job."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time


MAX_PREVIEW_ITEMS = 3
MAX_PREVIEW_FIELDS = 8
MAX_PREVIEW_TEXT_CHARS = 80
MAX_SUMMARY_TEXT_CHARS = 1200
MAX_FIELD_PREVIEW_CHARS = 2400
MAX_RESULT_VIEW_CHARS = 12000
PRIORITY_RESULT_FIELDS = (
    "status", "summary", "task_id", "revision", "brief_version",
    "validation", "unfinished", "error", "errors", "artifact_index",
    "actual_changes", "verification", "artifacts",
)
PRIORITY_PREVIEW_FIELDS = (
    "status", "criterion", "id", "code", "message", "reason", "path",
    "name", "evidence", "summary",
)
FAILED_VALIDATION_STATUSES = {"FAIL", "FAILED", "BLOCKED", "NOT_RUN", "NOT-RUN", "NOT RUN"}


def manager_path(value: str | None) -> Path:
    codex_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    path = Path(value or os.environ.get(
        "CODEX_PROCESS_MANAGER",
        codex_home / "process_manager" / "task_process.py",
    )).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"process manager not found: {path}")
    return path


def read_index(path: Path) -> dict:
    if not path.exists():
        return {"version": 1, "jobs": {}}
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("jobs"), dict):
        raise ValueError(f"unsupported job index: {path}")
    return data


def update_index(path: Path, job_id: str, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = read_index(path)
        if data["jobs"].get(job_id) == record:
            return
        data["jobs"][job_id] = record
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        temporary.replace(path)


def manager_call(manager: Path, *args: str) -> dict:
    run = subprocess.run(
        [sys.executable, str(manager), *args],
        capture_output=True, text=True, timeout=15,
    )
    if run.returncode:
        detail = run.stderr.strip() or run.stdout.strip() or f"exit {run.returncode}"
        raise RuntimeError(f"process manager {args[0]} failed: {detail}")
    try:
        value = json.loads(run.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"process manager returned non-JSON output: {run.stdout[:500]}") from exc
    if not isinstance(value, dict):
        raise RuntimeError("process manager returned a non-object result")
    return value


def _record_truncation(truncations: list[dict], field: str, kind: str, total: int, included: int) -> None:
    truncations.append({
        "field": field,
        "kind": kind,
        "total": total,
        "included": included,
        "truncated": True,
    })


def _marker(value: object, field: str, truncations: list[dict]) -> dict:
    if isinstance(value, list):
        kind, total = "list", len(value)
        marker = {"json_type": "array", "total_items": total, "truncated": True}
    elif isinstance(value, dict):
        kind, total = "object", len(value)
        marker = {"json_type": "object", "total_fields": total, "truncated": True}
    elif isinstance(value, str):
        kind, total = "string", len(value)
        marker = {"json_type": "string", "total_chars": total, "truncated": True}
    else:
        kind, total = "value", 1
        marker = {"json_type": type(value).__name__, "truncated": True}
    _record_truncation(truncations, field, kind, total, 0)
    return marker


def _short_text(value: str, field: str, truncations: list[dict], limit: int) -> str:
    if len(value) <= limit:
        return value
    _record_truncation(truncations, field, "string", len(value), limit)
    return value[:limit] + f"… [truncated {len(value) - limit} chars]"


def _compact_scalar(value: object, field: str, truncations: list[dict], *, message_limit: int = MAX_PREVIEW_TEXT_CHARS) -> object:
    if isinstance(value, str):
        return _short_text(value, field, truncations, message_limit)
    if isinstance(value, list) and len(value) <= MAX_PREVIEW_ITEMS and not any(isinstance(item, (list, dict)) for item in value):
        return [
            _short_text(item, f"{field}[{index}]", truncations, MAX_PREVIEW_TEXT_CHARS)
            if isinstance(item, str) else item
            for index, item in enumerate(value)
        ]
    if isinstance(value, (list, dict)):
        return _marker(value, field, truncations)
    return value


def _compact_object(value: dict, field: str, truncations: list[dict]) -> dict:
    keys = list(value)
    selected = [key for key in PRIORITY_PREVIEW_FIELDS if key in value]
    selected.extend(key for key in keys if key not in selected)
    selected = selected[:MAX_PREVIEW_FIELDS]
    preview = {}
    for key in selected:
        path = f'{field}[{json.dumps(key, ensure_ascii=False)}]'
        text_limit = 240 if key in {"message", "reason", "summary"} else MAX_PREVIEW_TEXT_CHARS
        preview[key] = _compact_scalar(value[key], path, truncations, message_limit=text_limit)
    if len(keys) > len(selected):
        _record_truncation(truncations, field, "object", len(keys), len(selected))
    return preview


def _compact_value(value: object, field: str, truncations: list[dict], *, summary_text: bool = False) -> object:
    if isinstance(value, str):
        return _short_text(value, field, truncations, MAX_SUMMARY_TEXT_CHARS if summary_text else 240)
    if isinstance(value, dict):
        return _compact_object(value, field, truncations)
    if isinstance(value, list):
        indices = list(range(len(value)))
        if field == '$["validation"]':
            failed = [
                index for index, item in enumerate(value)
                if isinstance(item, dict) and str(item.get("status", "")).upper() in FAILED_VALIDATION_STATUSES
            ]
            failed_set = set(failed)
            indices = failed + [index for index in indices if index not in failed_set]
        selected = indices[:MAX_PREVIEW_ITEMS]
        items = []
        for index in selected:
            item = value[index]
            path = f"{field}[{index}]"
            if isinstance(item, dict):
                items.append(_compact_object(item, path, truncations))
            else:
                items.append(_compact_scalar(item, path, truncations))
        if len(value) > len(selected):
            _record_truncation(truncations, field, "list", len(value), len(selected))
        return items
    return value


def _json_chars(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _validation_status_counts(value: object) -> dict | None:
    if not isinstance(value, list):
        return None
    counts: dict[str, int] = {}
    for item in value:
        status = item.get("status") if isinstance(item, dict) else None
        label = str(status).upper() if status is not None else "UNKNOWN"
        counts[label] = counts.get(label, 0) + 1
    return {"total": len(value), "by_status": counts}


def result_summary(path: Path) -> dict:
    if not path.is_file():
        return {"state": "missing", "path": str(path)}
    try:
        raw = path.read_bytes()
        value = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {"state": "invalid_json", "path": str(path), "detail": str(exc)}
    truncations: list[dict] = []
    if isinstance(value, dict):
        keys = list(value)
        priority = [key for key in PRIORITY_RESULT_FIELDS if key in value]
        remaining = [key for key in keys if key not in priority]
        selected = (priority + remaining)[:MAX_PREVIEW_FIELDS + len(priority)]
        summary = {"keys": [_short_text(key, f"$[{json.dumps(key, ensure_ascii=False)}]", truncations, 120) for key in keys[:32]],
                   "keys_total": len(keys), "keys_truncated": len(keys) > 32}
        if len(keys) > 32:
            _record_truncation(truncations, "$", "object", len(keys), 32)
        validation_counts = _validation_status_counts(value.get("validation"))
        if validation_counts is not None:
            summary["validation_status_counts"] = validation_counts
        for key in selected:
            field = f'$[{json.dumps(key, ensure_ascii=False)}]'
            field_truncations: list[dict] = []
            preview = _compact_value(value[key], field, field_truncations, summary_text=key == "summary")
            if _json_chars(preview) > MAX_FIELD_PREVIEW_CHARS:
                field_truncations = []
                preview = _marker(value[key], field, field_truncations)
            trial_summary = {**summary, key: preview}
            trial_truncations = truncations + field_truncations
            if _json_chars({"summary": trial_summary, "truncations": trial_truncations}) > MAX_RESULT_VIEW_CHARS:
                field_truncations = []
                preview = _marker(value[key], field, field_truncations)
                trial_summary = {**summary, key: preview}
                trial_truncations = truncations + field_truncations
                if _json_chars({"summary": trial_summary, "truncations": trial_truncations}) > MAX_RESULT_VIEW_CHARS:
                    break
            summary[key] = preview
            truncations.extend(field_truncations)
    else:
        field_truncations = []
        summary = {
            "json_type": type(value).__name__,
            "preview": _compact_value(value, "$", field_truncations),
        }
        if isinstance(value, (list, dict)):
            summary["total_items"] = len(value)
        truncations.extend(field_truncations)
    view_chars = _json_chars({"summary": summary, "truncations": truncations})
    return {
        "state": "available",
        "path": str(path),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
        "summary": summary,
        "truncations": truncations,
        "preview_budget": {"max_chars": MAX_RESULT_VIEW_CHARS, "used_chars": view_chars},
    }


def refresh_job(manager: Path, index: Path, job_id: str) -> tuple[dict, dict]:
    record = read_index(index)["jobs"].get(job_id)
    if record is None:
        raise ValueError(f"job id is not present in this index: {job_id}")
    job = manager_call(manager, "status", job_id)
    if job.get("id", job_id) != job_id or any(job.get(k) != record[k] for k in ("task", "turn")):
        raise ValueError("manager job identity differs from index")
    metadata_path = Path(job["metadata_path"])
    metadata = json.loads(metadata_path.read_text()) if metadata_path.is_file() else {}
    log_path = Path(job["log_path"])
    current = {
        "id": job.get("id", job_id),
        "task": job.get("task"),
        "turn": job.get("turn"),
        "name": job.get("name"),
        "status": job.get("status"),
        "pid": job.get("pid"),
        "exit_code": job.get("exit_code"),
        "group_remaining": metadata.get("group_remaining"),
        "started_at": metadata.get("started_at"),
        "ended_at": metadata.get("ended_at"),
        "timeout_s": job.get("timeout_s"),
        "error": job.get("error"),
        "log_path": str(log_path),
    }
    record["metadata_path"] = str(metadata_path)
    record.update(current)
    update_index(index, job_id, record)
    return current, record


def _format_snapshot(index: Path, job_id: str, current: dict, record: dict, *, wait: dict | None = None) -> dict:
    status = current["status"]
    assessment = "RUNNING" if status not in {"SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT", "OWNER_EXITED", "START_FAILED", "CLEANUP_FAILED"} else (
        "PROCESS_SUCCEEDED" if status == "SUCCEEDED" and current["exit_code"] == 0 else "PROCESS_FAILED"
    )
    log_path = Path(current["log_path"])
    log_bytes = log_path.stat().st_size if log_path.is_file() else 0
    result = {
        "job_id": job_id,
        "status": status,
        "assessment": assessment,
        "exit_code": current["exit_code"],
        "job": current,
        "log_index": {"path": str(log_path), "bytes": log_bytes},
        "job_index": str(index),
        "result": (result_summary(Path(record["result_path"])) if record.get("result_path")
                   else {"state": "not_requested"}),
    }
    if wait is not None:
        result["wait"] = wait
    return result


def validate_wait(wait: float) -> None:
    if not math.isfinite(wait) or wait < 0:
        raise ValueError("--wait must be a finite non-negative number")


def wait_for_job(manager: Path, index: Path, job_id: str, wait_seconds: float) -> dict:
    validate_wait(wait_seconds)
    started = time.monotonic()
    deadline = started + wait_seconds
    current, record = refresh_job(manager, index, job_id)
    samples = queries = 1
    # The manager owns the job. Its local file only signals when to ask again.
    while current["status"] in ("STARTING", "RUNNING") and time.monotonic() < deadline:
        next_check = min(deadline, time.monotonic() + 5)
        while time.monotonic() < next_check:
            time.sleep(max(0, min(0.2, next_check - time.monotonic())))
            samples += 1
            try:
                hint = json.loads(Path(record["metadata_path"]).read_text())
            except (OSError, ValueError, TypeError, KeyError):
                break
            if not isinstance(hint, dict) or hint.get("id") != job_id or hint.get("status") != "RUNNING":
                break
        current, record = refresh_job(manager, index, job_id)
        queries += 1
    elapsed = time.monotonic() - started
    wait = {
        "limit_seconds": wait_seconds,
        "samples": samples,
        "manager_queries": queries,
        "elapsed_seconds": round(elapsed, 3),
        "exhausted": current["status"] in ("STARTING", "RUNNING") and elapsed >= wait_seconds,
    }
    return _format_snapshot(index, job_id, current, record, wait=wait)


def start(args: argparse.Namespace) -> dict:
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise ValueError("--timeout must be a finite positive number")
    validate_wait(args.wait)
    current_task = os.environ.get("CODEX_THREAD_ID")
    if current_task and current_task != args.task:
        raise ValueError("--task must match CODEX_THREAD_ID for this managed job")
    command = args.command[1:] if args.command and args.command[0] == "--" else args.command
    if not command:
        raise ValueError("a command after -- is required")
    cwd = Path(args.cwd).expanduser().resolve()
    if not cwd.is_dir():
        raise NotADirectoryError(cwd)
    index = Path(args.job_index).expanduser().resolve()
    manager = manager_path(args.manager)
    check_inputs = {}
    if args.check_input:
        from policy_contract import file_version

        for key, path in args.check_input:
            if not key or key in check_inputs:
                raise ValueError("--check-input requires distinct nonempty IDs")
            input_path = (cwd / path).resolve()
            check_inputs[key] = {"path": str(input_path), "version": file_version(input_path)}
    started = manager_call(
        manager, "start", "--task", args.task, "--turn", args.turn,
        "--name", args.name, "--timeout", str(args.timeout), "--cwd", str(cwd),
        "--", *command,
    )
    job_id = started.get("id")
    if not isinstance(job_id, str) or not job_id:
        raise RuntimeError("process manager did not return a job id")
    record = {
        "id": job_id,
        "task": args.task,
        "turn": args.turn,
        "name": args.name,
        "cwd": str(cwd),
        "command": command,
        "timeout_s": args.timeout,
        "result_path": str(Path(args.result).expanduser().resolve()) if args.result else None,
        "created_at": started.get("created_at"),
        "log_path": started.get("log_path"),
        "metadata_path": started.get("metadata_path"),
    }
    if check_inputs:
        record["check_inputs"] = check_inputs
    update_index(index, job_id, record)
    return wait_for_job(manager, index, job_id, args.wait)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run", help="launch exactly one explicit command")
    run.add_argument("--cwd", required=True)
    run.add_argument("--task", required=True, help="process manager chat/thread id")
    run.add_argument("--turn", required=True)
    run.add_argument("--name", required=True, help="human-readable managed job name")
    run.add_argument("--timeout", required=True, type=float, help="maximum process runtime in seconds")
    run.add_argument("--wait", type=float, default=0, help="maximum time to wait before returning a snapshot")
    run.add_argument("--result", help="expected JSON result path; omit for log-only commands")
    run.add_argument("--check-input", nargs=2, action="append", metavar=("ID", "PATH"),
                     help="record a check input file version before launch; repeat as needed")
    run.add_argument("--job-index", required=True)
    run.add_argument("--manager", help="task_process.py path; defaults to CODEX_PROCESS_MANAGER or ~/.codex/process_manager/task_process.py")
    run.add_argument("command", nargs=argparse.REMAINDER)
    status = sub.add_parser("status", help="query an existing job without starting another")
    status.add_argument("--job-id", required=True)
    status.add_argument("--job-index", required=True)
    status.add_argument("--wait", type=float, default=0, help="maximum time to wait for a terminal state")
    status.add_argument("--manager")
    args = parser.parse_args()
    try:
        manager = manager_path(args.manager)
        if args.action == "run":
            result = start(args)
        else:
            result = wait_for_job(manager, Path(args.job_index).expanduser().resolve(), args.job_id, args.wait)
        print(json.dumps(result, ensure_ascii=False))
        return 1 if result["assessment"] == "PROCESS_FAILED" else 0
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
