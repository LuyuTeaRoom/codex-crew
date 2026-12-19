import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
SINGLE_ITEM = ROOT / "scripts" / "single_item.py"
MEASURE_USAGE = ROOT / "scripts" / "measure_usage.py"
MANAGER = Path.home() / ".codex" / "process_manager" / "task_process.py"


def event(kind, turn_id=None, *, timestamp="2026-11-17T00:00:00Z", **payload):
    body = {"type": kind, **payload}
    if turn_id is not None:
        body["turn_id"] = turn_id
    return {"timestamp": timestamp, "type": "event_msg", "payload": body}


def usage(input_tokens=0, cached_input_tokens=0, output_tokens=0,
          reasoning_output_tokens=0, total_tokens=None):
    if total_tokens is None:
        total_tokens = input_tokens + output_tokens
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_input_tokens,
        "output_tokens": output_tokens,
        "reasoning_output_tokens": reasoning_output_tokens,
        "total_tokens": total_tokens,
    }


def write_jsonl(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


class ManifestTests(unittest.TestCase):
    def test_accepted_baseline_is_required_and_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "tree"
            root.mkdir()
            (root / "changed").write_text("old")
            (root / "removed").write_text("delete")
            (root / "outside").symlink_to(Path(temp), target_is_directory=True)
            base, diff = Path(temp) / "base.json", Path(temp) / "diff.json"
            command = [sys.executable, "-B", str(ROOT / "scripts/file_manifest.py"), str(root), "--output"]
            receipt = json.loads(subprocess.check_output([*command, base]))
            self.assertEqual(receipt["files"], 2)
            self.assertEqual(receipt["sha256"], hashlib.sha256(base.read_bytes()).hexdigest())
            (root / "changed").write_text("new")
            (root / "removed").unlink()
            (root / "added").write_text("extra")
            compare = [*command, diff, "--baseline", base, "--sha256"]
            self.assertNotEqual(subprocess.run([*compare, "0" * 64], capture_output=True).returncode, 0)
            self.assertFalse(diff.exists())
            subprocess.check_output([*compare, receipt["sha256"]])
            self.assertEqual(json.loads(diff.read_bytes()), {
                "added": ["added"], "removed": ["removed"], "modified": ["changed"]})
            for bad in (base, root / "inside"):
                self.assertNotEqual(subprocess.run([*command, bad], capture_output=True).returncode, 0)
            self.assertEqual(hashlib.sha256(base.read_bytes()).hexdigest(), receipt["sha256"])


class MeasureUsageTests(unittest.TestCase):
    def test_response_ids_dedupe_retries_keep_role_split_and_missing_usage_unknown(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            coordinator = directory / "coordinator.jsonl"
            worker = directory / "worker.jsonl"
            duplicate_only = directory / "duplicate-only.jsonl"
            first = {"input_tokens": 100, "cached_input_tokens": 30, "output_tokens": 20,
                     "reasoning_output_tokens": 8, "total_tokens": 120}
            retry = {"input_tokens": 12, "cached_input_tokens": 2, "output_tokens": 4,
                     "reasoning_output_tokens": 1, "total_tokens": 16}
            write_jsonl(coordinator, [
                event("task_started", "turn-a"),
                *[{"type": "response_item", "payload": {
                    "type": "function_call", "name": "wait_agent", "call_id": call}}
                  for call in ("first", "first", "second", "open")],
                {"type": "response_item", "payload": {
                    "type": "function_call_output", "call_id": "first", "output": '{"timed_out":true}'}},
                {"type": "response_item", "payload": {
                    "type": "function_call_output", "call_id": "second", "output": '{"timed_out":false}'}},
                {"timestamp": "2026-11-17T00:00:01Z", "type": "response_item", "payload": {
                    "type": "message", "turn_id": "turn-a", "response_id": "resp-1", "usage": first}},
                {"timestamp": "2026-11-17T00:00:02Z", "type": "response_item", "payload": {
                    "type": "message", "turn_id": "turn-a", "response_id": "resp-1", "usage": first}},
                {"timestamp": "2026-11-17T00:00:03Z", "type": "response_item", "payload": {
                    "type": "message", "turn_id": "turn-a", "response_id": "resp-retry", "usage": retry}},
                event("task_complete", "turn-a", timestamp="2026-11-17T00:00:04Z"),
            ])
            write_jsonl(worker, [
                event("task_started", "turn-b"),
                {"type": "response_item", "payload": {
                    "type": "function_call", "name": "wait_agent", "call_id": "worker-wait"}},
                {"timestamp": "2026-11-17T00:00:05Z", "type": "response_item", "payload": {
                    "type": "message", "turn_id": "turn-b", "response_id": "resp-1", "usage": first}},
                {"timestamp": "2026-11-17T00:00:06Z", "type": "response_item", "payload": {
                    "type": "message", "turn_id": "turn-b", "response_id": "resp-2"}},
                event("task_complete", "turn-b", timestamp="2026-11-17T00:00:07Z"),
            ])
            write_jsonl(duplicate_only, [
                event("task_started", "turn-c"),
                {"timestamp": "2026-11-17T00:00:08Z", "type": "response_item", "payload": {
                    "type": "message", "turn_id": "turn-c", "response_id": "resp-1"}},
                {"timestamp": "2026-11-17T00:00:08Z", "type": "response_item", "payload": {
                    "type": "message", "turn_id": "turn-c", "response_id": "resp-retry", "usage": retry}},
                event("task_complete", "turn-c", timestamp="2026-11-17T00:00:09Z"),
            ])
            source_file = directory / "sources.json"
            source_file.write_text(json.dumps({"sources": [
                {"path": "coordinator.jsonl", "thread_id": "thread-c", "turn_id": "turn-a", "role": "coordinator"},
                {"path": "worker.jsonl", "thread_id": "thread-w", "turn_id": "turn-b", "role": "worker"},
                {"path": "duplicate-only.jsonl", "thread_id": "thread-d", "turn_id": "turn-c", "role": "coordinator"},
            ]}))
            output = directory / "report.json"
            run = subprocess.run(
                [sys.executable, "-B", str(MEASURE_USAGE), "--source-json", str(source_file),
                 "--output", str(output), "--by-role-model"],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            report = json.loads(output.read_text())
            summary = json.loads(run.stdout)
            self.assertEqual(summary["roles_by_model"], report["roles_by_model"])
            self.assertNotIn("sources", summary)
            self.assertEqual(summary["coordinator_waits"], {"observed": 3, "timed_out": 1, "unknown_outcome": 1})
            self.assertEqual(report["turn_state"], "complete")
            self.assertEqual(report["roles"]["coordinator"]["turn_state"], "complete")
            self.assertEqual(report["roles"]["worker"]["turn_state"], "complete")
            self.assertEqual(report["sources"][0]["event_count"], 2)
            self.assertEqual(report["sources"][0]["usage"]["input_tokens"], 112)
            self.assertEqual(report["sources"][0]["usage"]["cached_input_tokens"], 32)
            self.assertEqual(report["sources"][0]["usage"]["non_cached_input_tokens"], 80)
            self.assertEqual(report["sources"][0]["usage"]["output_tokens"], 24)
            self.assertEqual(report["sources"][0]["usage"]["reasoning_output_tokens"], 9)
            self.assertEqual(report["sources"][1]["event_count"], 1)
            self.assertEqual(report["sources"][1]["raw_event_count"], 2)
            self.assertIsNone(report["sources"][1]["usage"]["input_tokens"])
            self.assertEqual(report["sources"][1]["duplicate_response_ids"], ["resp-1"])
            self.assertIsNone(report["sources"][1]["usage"]["output_tokens"])
            self.assertEqual(report["sources"][2]["event_count"], 0)
            self.assertEqual(report["sources"][2]["usage"]["input_tokens"], 0)
            self.assertEqual(report["sources"][2]["usage"]["cached_input_tokens"], 0)
            self.assertEqual(report["sources"][2]["duplicate_response_ids"], ["resp-1", "resp-retry"])
            self.assertEqual([item["response_id"] for item in report["deduplication"]["native_response_id_duplicates"]], ["resp-1", "resp-1", "resp-retry"])
            self.assertEqual(report["deduplication"]["cumulative_sources_without_response_ids"], 0)

    def test_cumulative_deltas_match_turn_and_do_not_make_up_response_ids(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            rollout = directory / "rollout.jsonl"
            write_jsonl(rollout, [
                event("task_started", "old-turn"),
                event("token_count", "old-turn", info={"total_token_usage": usage(100, 40, 20, 5)}),
                event("task_complete", "old-turn"),
                event("task_started", "target-turn"),
                event("token_count", "target-turn", info={"total_token_usage": usage(125, 50, 28, 7)}),
                event("task_complete", "target-turn", timestamp="2026-11-17T00:00:08Z"),
            ])
            sources = directory / "sources.json"
            sources.write_text(json.dumps({"sources": [{
                "path": "rollout.jsonl", "thread_id": "thread-1", "turn_id": "target-turn", "role": "coordinator",
            }]}))
            output = directory / "report.json"
            run = subprocess.run(
                [sys.executable, "-B", str(MEASURE_USAGE), "--source-json", str(sources), "--output", str(output)],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            report = json.loads(output.read_text())
            source = report["sources"][0]
            self.assertEqual(source["turn_state"], "complete")
            self.assertEqual(source["method"], "cumulative_total_delta")
            self.assertEqual(source["usage"]["input_tokens"], 25)
            self.assertEqual(source["usage"]["cached_input_tokens"], 10)
            self.assertEqual(source["usage"]["output_tokens"], 8)
            self.assertEqual(source["usage"]["reasoning_output_tokens"], 2)
            self.assertEqual(source["usage"]["total_tokens"], 33)
            self.assertNotIn("response_id", source["events"][0])
            self.assertIn("No response id is fabricated", report["accounting"]["cumulative_source_note"])

    def test_unfinished_target_turn_stays_snapshot_when_a_later_turn_finishes(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            rollout = directory / "rollout.jsonl"
            write_jsonl(rollout, [
                event("task_started", "target"),
                event("token_count", "target", info={"total_token_usage": usage(40, 15, 9, 3)}),
                event("task_started", "later"),
                event("token_count", "later", info={"total_token_usage": usage(55, 20, 12, 4)}),
                event("task_complete", "later"),
            ])
            source = directory / "source.json"
            source.write_text(json.dumps({"sources": [{
                "path": "rollout.jsonl", "thread_id": "thread", "turn_id": "target", "role": "coordinator",
            }]}))
            output = directory / "report.json"
            run = subprocess.run(
                [sys.executable, "-B", str(MEASURE_USAGE), "--source-json", str(source), "--output", str(output)],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            report = json.loads(output.read_text())
            target = report["sources"][0]
            self.assertEqual(report["turn_state"], "snapshot")
            self.assertEqual(target["turn_state"], "snapshot")
            self.assertIsNone(target["completion_kind"])
            self.assertEqual(target["usage"]["input_tokens"], 40)
            self.assertEqual(target["usage"]["output_tokens"], 9)

    def test_finished_turn_without_usage_is_unknown_not_zero(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            rollout = directory / "rollout.jsonl"
            write_jsonl(rollout, [event("task_started", "done"), event("task_complete", "done")])
            source = directory / "source.json"
            source.write_text(json.dumps({"sources": [{
                "path": "rollout.jsonl", "thread_id": "thread", "turn_id": "done", "role": "worker",
            }]}))
            output = directory / "report.json"
            run = subprocess.run(
                [sys.executable, "-B", str(MEASURE_USAGE), "--source-json", str(source), "--output", str(output)],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            report = json.loads(output.read_text())
            self.assertEqual(report["turn_state"], "complete")
            self.assertTrue(all(value is None for value in report["sources"][0]["usage"].values()))

    def test_invalid_cached_and_reasoning_subsets_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            cases = (
                ("cached", usage(10, 11, 20, 5), "cached_input_tokens exceeds input_tokens"),
                ("reasoning", usage(10, 5, 20, 21), "reasoning_output_tokens exceeds output_tokens"),
            )
            for label, bad_usage, message in cases:
                with self.subTest(label=label):
                    rollout = directory / f"{label}.jsonl"
                    write_jsonl(rollout, [
                        event("task_started", "bad"),
                        {"timestamp": "2026-11-17T00:00:01Z", "type": "response_item", "payload": {
                            "type": "message", "turn_id": "bad", "response_id": f"bad-{label}", "usage": bad_usage}},
                        event("task_complete", "bad"),
                    ])
                    source = directory / f"{label}-source.json"
                    source.write_text(json.dumps({"sources": [{
                        "path": rollout.name, "thread_id": "thread", "turn_id": "bad", "role": "worker",
                    }]}))
                    run = subprocess.run(
                        [sys.executable, "-B", str(MEASURE_USAGE), "--source-json", str(source),
                         "--output", str(directory / f"{label}-report.json")],
                        capture_output=True, text=True, timeout=10,
                    )
                    self.assertEqual(run.returncode, 2)
                    self.assertIn(message, run.stderr)


@unittest.skipUnless(MANAGER.is_file(), "optional external process manager is not installed")
class SingleItemTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = self.root / "managed-jobs"
        self.env = dict(os.environ, CODEX_TASK_PROCESS_STORE=str(self.store))
        self.task_id = os.environ.get("CODEX_THREAD_ID", "test-thread")

    def invoke_run(self, directory, name, command, *, wait=5, timeout=6):
        directory.mkdir(parents=True, exist_ok=True)
        index = directory / "jobs.json"
        result = directory / "result.json"
        run = subprocess.run(
            [sys.executable, "-B", str(SINGLE_ITEM), "run",
             "--cwd", str(directory), "--task", self.task_id, "--turn", "test-turn",
             "--name", name, "--timeout", str(timeout), "--wait", str(wait),
             "--result", str(result), "--job-index", str(index), "--manager", str(MANAGER), "--", *command],
            capture_output=True, text=True, env=self.env, timeout=15,
        )
        data = json.loads(run.stdout) if run.stdout else {}
        return run, data, index

    def invoke_status(self, index, job_id, *, wait=None):
        command = [sys.executable, "-B", str(SINGLE_ITEM), "status", "--job-id", job_id,
                  "--job-index", str(index), "--manager", str(MANAGER)]
        if wait is not None:
            command.extend(["--wait", str(wait)])
        return subprocess.run(
            command,
            capture_output=True, text=True, env=self.env, timeout=10,
        )

    def test_large_result_is_bounded_and_original_can_be_read_back(self):
        directory = self.root / "large-result"
        result_path = directory / "result.json"
        directory.mkdir()
        original = {
            "status": "PARTIAL",
            "summary": "s" * 5000,
            "task_id": "task-large",
            "artifact_index": [{"id": f"a-{i}", "path": f"files/{i}.json"} for i in range(40)],
            "validation": ([{"criterion": f"A{i}", "status": "PASS", "evidence": [str(i)]} for i in range(9)]
                           + [{"criterion": "A9", "status": "FAIL", "evidence": ["failure evidence"]}]
                           + [{"criterion": f"A{i}", "status": "PASS", "evidence": [str(i)]} for i in range(10, 30)]),
            "unfinished": [f"item-{i}" for i in range(25)],
            "error": {"message": "e" * 3000, "code": "DETAILS_TRUNCATED"},
            "details": {f"section-{i}": {f"field-{j}": ["x" * 80 for _ in range(20)] for j in range(12)} for i in range(12)},
        }
        original.update({
            f"extra-{i}": [{f"field-{j}": "x" * 80 for j in range(8)} for _ in range(30)]
            for i in range(10)
        })
        raw = json.dumps(original, ensure_ascii=False).encode()
        result_path.write_bytes(raw)
        before = result_path.read_bytes()
        helper = (
            "import importlib.util, json; "
            f"spec=importlib.util.spec_from_file_location('single_item', {str(SINGLE_ITEM)!r}); "
            "module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
            f"print(json.dumps(module.result_summary(__import__('pathlib').Path({str(result_path)!r}))))"
        )
        run = subprocess.run([sys.executable, "-B", "-c", helper], capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        summary = json.loads(run.stdout)
        self.assertEqual(summary["state"], "available")
        self.assertEqual(summary["path"], str(result_path))
        self.assertEqual(summary["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(summary["summary"]["status"], "PARTIAL")
        self.assertLess(len(summary["summary"]["summary"]), len(original["summary"]))
        self.assertIn("artifact_index", summary["summary"])
        self.assertIn("validation", summary["summary"])
        self.assertIn("unfinished", summary["summary"])
        self.assertIn("error", summary["summary"])
        self.assertEqual(summary["summary"]["validation"][0]["status"], "FAIL")
        self.assertEqual(summary["summary"]["validation_status_counts"], {
            "total": 30, "by_status": {"PASS": 29, "FAIL": 1},
        })
        truncated_paths = {item["field"] for item in summary["truncations"]}
        self.assertTrue(any("artifact_index" in field for field in truncated_paths))
        self.assertTrue(any("validation" in field for field in truncated_paths))
        self.assertTrue(any("unfinished" in field for field in truncated_paths))
        self.assertTrue(any("error" in field for field in truncated_paths))
        self.assertTrue(any("details" in field for field in truncated_paths))
        self.assertLessEqual(summary["preview_budget"]["used_chars"], summary["preview_budget"]["max_chars"])
        self.assertEqual(result_path.read_bytes(), before)
        self.assertEqual(json.loads(result_path.read_bytes()), original)

    def test_missing_and_invalid_result_remain_distinct(self):
        helper = (
            "import importlib.util, json; "
            f"spec=importlib.util.spec_from_file_location('single_item', {str(SINGLE_ITEM)!r}); "
            "module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
            f"print(json.dumps(module.result_summary(__import__('pathlib').Path({str(self.root / 'missing.json')!r}))))"
        )
        missing = subprocess.run([sys.executable, "-B", "-c", helper], capture_output=True, text=True, timeout=10)
        self.assertEqual(json.loads(missing.stdout)["state"], "missing")
        corrupt_path = self.root / "corrupt.json"
        corrupt_path.write_text("{broken")
        helper = helper.replace(str(self.root / "missing.json"), str(corrupt_path))
        corrupt = subprocess.run([sys.executable, "-B", "-c", helper], capture_output=True, text=True, timeout=10)
        self.assertEqual(json.loads(corrupt.stdout)["state"], "invalid_json")

    def test_status_wait_exhaustion_then_reuses_same_job_and_stable_files(self):
        directory = self.root / "wait-exhaustion"
        run, initial, index = self.invoke_run(
            directory, "bounded", [sys.executable, "-c", "import time; time.sleep(2); open('result.json','w').write('{\"status\":\"DONE\"}')"],
            wait=0, timeout=5,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        job_id = initial["job_id"]
        self.assertEqual(initial["status"], "RUNNING")
        exhausted = self.invoke_status(index, job_id, wait=0.15)
        self.assertEqual(exhausted.returncode, 0, exhausted.stderr)
        waiting = json.loads(exhausted.stdout)
        self.assertEqual(waiting["job_id"], job_id)
        self.assertEqual(waiting["status"], "RUNNING")
        self.assertTrue(waiting["wait"]["exhausted"])
        self.assertGreaterEqual(waiting["wait"]["samples"], 1)
        self.assertLessEqual(waiting["wait"]["elapsed_seconds"], 0.5)
        completed = self.invoke_status(index, job_id, wait=4)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        final = json.loads(completed.stdout)
        self.assertEqual(final["job_id"], job_id)
        self.assertEqual(final["status"], "SUCCEEDED")
        self.assertLess(final["wait"]["manager_queries"], final["wait"]["samples"])
        self.assertEqual(final["wait"]["manager_queries"], 2)
        default_status = self.invoke_status(index, job_id)
        self.assertEqual(default_status.returncode, 0, default_status.stderr)
        self.assertEqual(json.loads(default_status.stdout)["wait"]["limit_seconds"], 0)
        files_before = {path.relative_to(directory) for path in directory.rglob("*") if path.is_file()}
        index_mtime = index.stat().st_mtime_ns
        for _ in range(3):
            repeated = self.invoke_status(index, job_id, wait=0.1)
            self.assertEqual(repeated.returncode, 0, repeated.stderr)
        files_after = {path.relative_to(directory) for path in directory.rglob("*") if path.is_file()}
        self.assertEqual(files_after, files_before)
        self.assertEqual(index.stat().st_mtime_ns, index_mtime)
        self.assertEqual(list(json.loads(index.read_text())["jobs"]), [job_id])

    def test_status_wait_observes_failure_and_execution_timeout(self):
        fail_dir = self.root / "status-failure"
        run, failure, fail_index = self.invoke_run(
            fail_dir, "failure", [sys.executable, "-c", "import time; time.sleep(.15); raise SystemExit(7)"],
            wait=0, timeout=5,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        failed = self.invoke_status(fail_index, failure["job_id"], wait=4)
        self.assertEqual(failed.returncode, 1, failed.stderr)
        failed_data = json.loads(failed.stdout)
        self.assertEqual(failed_data["status"], "FAILED")
        self.assertEqual(failed_data["exit_code"], 7)
        self.assertIsNone(failed_data["job"]["error"])

        timeout_dir = self.root / "status-timeout"
        run, timed, timeout_index = self.invoke_run(
            timeout_dir, "timeout", [sys.executable, "-c", "import time; time.sleep(5)"],
            wait=0, timeout=0.25,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        timed_out = self.invoke_status(timeout_index, timed["job_id"], wait=4)
        self.assertEqual(timed_out.returncode, 1, timed_out.stderr)
        timeout_data = json.loads(timed_out.stdout)
        self.assertEqual(timeout_data["status"], "TIMED_OUT")
        self.assertEqual(timeout_data["job_id"], timed["job_id"])
        self.assertIn("exit_code", timeout_data)
        self.assertIn("error", timeout_data["job"])

    def test_invalid_status_wait_is_rejected(self):
        legacy, _, _ = self.invoke_run(
            self.root / "legacy-wait", "legacy-wait", [sys.executable, "-c", "pass"], wait=61,
        )
        self.assertEqual(legacy.returncode, 0, legacy.stderr)
        directory = self.root / "invalid-wait"
        run, initial, index = self.invoke_run(
            directory, "fast", [sys.executable, "-c", "pass"], wait=5,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        for value in ("nan", "inf", "-0.1"):
            with self.subTest(value=value):
                rejected = self.invoke_status(index, initial["job_id"], wait=value)
                self.assertEqual(rejected.returncode, 2)
                self.assertIn("--wait", rejected.stderr)

    def test_two_isolated_jobs_report_success_and_nonzero_exit(self):
        first_dir = self.root / "isolation-one"
        success, first, first_index = self.invoke_run(
            first_dir, "success", [sys.executable, "-c",
                                   "import json; open('result.json','w').write(json.dumps({'status':'DONE','summary':'ok'}))"],
        )
        self.assertEqual(success.returncode, 0, success.stderr)
        self.assertEqual(first["status"], "SUCCEEDED")
        self.assertEqual(first["exit_code"], 0)
        self.assertFalse(first["job"]["group_remaining"])
        self.assertEqual(first["result"]["state"], "available")
        self.assertEqual(first["result"]["summary"]["status"], "DONE")

        second_dir = self.root / "isolation-two"
        failure, second, second_index = self.invoke_run(
            second_dir, "nonzero", [sys.executable, "-c", "raise SystemExit(7)"],
        )
        self.assertEqual(failure.returncode, 1)
        self.assertEqual(second["status"], "FAILED")
        self.assertEqual(second["exit_code"], 7)
        self.assertEqual(second["assessment"], "PROCESS_FAILED")
        self.assertFalse(second["job"]["group_remaining"])
        self.assertEqual(second["result"]["state"], "missing")
        self.assertEqual(len(json.loads(first_index.read_text())["jobs"]), 1)
        self.assertEqual(len(json.loads(second_index.read_text())["jobs"]), 1)

    def test_bounded_wait_then_status_reuses_the_original_job(self):
        directory = self.root / "polling"
        run, initial, index = self.invoke_run(
            directory, "bounded", [sys.executable, "-c",
                                    "import time; time.sleep(.4); open('result.json','w').write('{\"status\":\"DONE\"}')"],
            wait=0, timeout=5,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        job_id = initial["job_id"]
        self.assertIn(initial["status"], {"RUNNING", "SUCCEEDED"})
        observed = initial
        deadline = time.monotonic() + 5
        while observed["status"] == "RUNNING" and time.monotonic() < deadline:
            status = self.invoke_status(index, job_id)
            self.assertEqual(status.returncode, 0, status.stderr)
            observed = json.loads(status.stdout)
        self.assertEqual(observed["status"], "SUCCEEDED")
        self.assertFalse(observed["job"]["group_remaining"])
        self.assertEqual(observed["job_id"], job_id)
        self.assertEqual(observed["result"]["state"], "available")
        index_data = json.loads(index.read_text())
        self.assertEqual(list(index_data["jobs"]), [job_id])


if __name__ == "__main__":
    unittest.main()
