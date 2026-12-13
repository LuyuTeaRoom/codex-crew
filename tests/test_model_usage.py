import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import measure_usage


def usage(input_tokens, cached_input_tokens, output_tokens,
          reasoning_output_tokens, total_tokens):
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_input_tokens,
        "output_tokens": output_tokens,
        "reasoning_output_tokens": reasoning_output_tokens,
        "total_tokens": total_tokens,
    }


def write_jsonl(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def context(turn_id, model, effort, *, thread_id="thread-1", root_turn_id=None,
            effort_field="effort"):
    payload = {"thread_id": thread_id, "turn_id": turn_id, "model": model, "effort": effort}
    if effort_field != "effort":
        payload.pop("effort")
        if effort is not None:
            payload[effort_field] = effort
    if root_turn_id is not None:
        payload["root_turn_id"] = root_turn_id
    return {"timestamp": "2026-11-30T00:00:00Z", "type": "turn_context", "payload": payload}


def usage_record(response_id, counts, *, turn_id, root_turn_id,
                 thread_id="thread-1", timestamp="2026-11-30T00:00:01Z",
                 response=None, original_line=None):
    payload = {
        "thread_id": thread_id,
        "turn_id": turn_id,
        "root_turn_id": root_turn_id,
        "response_id": response_id,
        "usage": counts,
    }
    if response is not None:
        payload["response"] = response
    row = {"timestamp": timestamp, "type": "token_usage_record", "payload": payload}
    if original_line is not None:
        row["original_line"] = original_line
    return row


class ModelUsageTests(unittest.TestCase):
    def test_streaming_attribution_native_records_roots_and_report_summaries(self):
        with tempfile.TemporaryDirectory() as temporary:
            rollout = Path(temporary) / "rollout.jsonl"
            rows = [
                {"timestamp": "2026-11-30T00:00:00Z", "type": "event_msg",
                 "payload": {"type": "task_started", "thread_id": "thread-1", "turn_id": "turn-a"}},
                context("turn-a", "gpt-6-astra", "medium", root_turn_id="root-a"),
                usage_record("resp-a1", usage(10, 3, 4, 2, 14), turn_id="turn-a",
                             root_turn_id="root-a", original_line=100),
                usage_record("resp-a2", usage(20, 6, 8, 3, 28), turn_id="turn-a",
                             root_turn_id="root-a", response={"model": "gpt-6-luna"}),
                context("turn-a", "gpt-6-sol", "xhigh", root_turn_id="root-a"),
                usage_record("resp-a3", usage(5, 1, 3, 1, 8), turn_id="turn-a",
                             root_turn_id="root-a"),
                usage_record("resp-a3", usage(5, 1, 3, 1, 8), turn_id="turn-a",
                             root_turn_id="root-a"),
                usage_record("resp-retry", usage(2, 0, 1, 0, 3), turn_id="turn-a",
                             root_turn_id="root-a"),
                {"timestamp": "2026-11-30T00:00:04Z", "type": "event_msg",
                 "payload": {"type": "token_count", "thread_id": "thread-1", "turn_id": "turn-a",
                             "info": {"total_token_usage": usage(999, 100, 99, 9, 1098)}}},
                {"timestamp": "2026-11-30T00:00:05Z", "type": "event_msg",
                 "payload": {"type": "task_complete", "thread_id": "thread-1", "turn_id": "turn-a"}},
                {"timestamp": "2026-11-30T00:00:06Z", "type": "event_msg",
                 "payload": {"type": "task_started", "thread_id": "thread-1", "turn_id": "turn-b"}},
                context("turn-b", "gpt-6-astra", "low", root_turn_id="root-b"),
                usage_record("resp-b1", usage(7, 2, 2, 1, 9), turn_id="turn-b",
                             root_turn_id="root-b"),
                {"timestamp": "2026-11-30T00:00:08Z", "type": "event_msg",
                 "payload": {"type": "task_complete", "thread_id": "thread-1", "turn_id": "turn-b"}},
            ]
            write_jsonl(rollout, rows)

            extracted = measure_usage.extract_rollout(rollout, thread_id="thread-1", role="coordinator")
            self.assertEqual([source["turn_id"] for source in extracted], ["turn-a", "turn-b"])
            first = extracted[0]
            self.assertEqual(first["root_turn_id"], "root-a")
            self.assertEqual(first["method"], "native_response_usage")
            self.assertEqual(first["event_count"], 4)
            self.assertEqual(first["usage"]["input_tokens"], 37)
            self.assertEqual(first["usage"]["output_tokens"], 16)
            self.assertEqual(first["events"][0]["line"], 100)
            self.assertEqual(first["events"][0]["source_line"], 3)
            self.assertEqual(first["events"][0]["timestamp"], "2026-11-30T00:00:01Z")
            self.assertEqual(first["events"][0]["model"], "gpt-6-astra")
            self.assertEqual(first["events"][0]["model_source"], "turn_context")
            self.assertEqual(first["events"][0]["effort"], "medium")
            self.assertEqual(first["events"][0]["effort_source"], "turn_context")
            self.assertEqual(first["events"][1]["model"], "gpt-6-luna")
            self.assertEqual(first["events"][1]["model_source"], "response")
            self.assertEqual(first["events"][1]["effort"], "unknown")
            self.assertEqual(first["events"][1]["effort_source"], "unknown")
            self.assertEqual(first["events"][2]["model"], "gpt-6-sol")
            self.assertEqual(first["events"][2]["effort"], "xhigh")
            self.assertEqual(first["events"][2]["response_id"], "resp-a3")

            sources = [
                {"path": str(rollout), "thread_id": "thread-1", "turn_id": "turn-a", "role": "coordinator"},
                {"path": str(rollout), "thread_id": "thread-1", "turn_id": "turn-b", "role": "coordinator"},
            ]
            with patch.object(measure_usage, "extract_rollout", wraps=measure_usage.extract_rollout) as extract:
                report = measure_usage.build_report(sources)
            self.assertEqual(extract.call_count, 1)
            self.assertEqual(report["models"]["gpt-6-astra"]["usage"]["input_tokens"], 17)
            self.assertEqual(report["models"]["gpt-6-luna"]["usage"]["input_tokens"], 20)
            self.assertEqual(report["models"]["gpt-6-sol"]["usage"]["input_tokens"], 7)
            self.assertEqual(report["model_efforts"]["gpt-6-astra"]["medium"]["usage"]["input_tokens"], 10)
            self.assertEqual(report["model_efforts"]["gpt-6-luna"]["unknown"]["usage"]["input_tokens"], 20)
            self.assertEqual(report["roles_by_model"]["coordinator"]["gpt-6-sol"]["event_count"], 2)

            filtered = measure_usage.build_report_from_extracted([extracted[1]])
            self.assertEqual(filtered["combined_usage"]["input_tokens"], 7)
            self.assertEqual(filtered["sources"][0]["root_turn_id"], "root-b")

    def test_missing_context_stays_unknown_and_late_usage_uses_its_own_turn(self):
        with tempfile.TemporaryDirectory() as temporary:
            rollout = Path(temporary) / "late.jsonl"
            rows = [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "old"}},
                context("old", "gpt-6-astra", "low", root_turn_id="root-old"),
                usage_record("old-initial", usage(1, 0, 1, 0, 2), turn_id="old",
                             root_turn_id="root-old"),
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "old"}},
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "new"}},
                context("new", "gpt-6-luna", "max", root_turn_id="root-new"),
                usage_record("new-response", usage(2, 0, 1, 0, 3), turn_id="new",
                             root_turn_id="root-new"),
                usage_record("late-old", usage(3, 1, 1, 0, 4), turn_id="old",
                             root_turn_id="root-old"),
                usage_record("no-context", usage(4, 0, 2, 0, 6), turn_id="unknown-turn",
                             root_turn_id="root-unknown"),
            ]
            write_jsonl(rollout, rows)
            extracted = measure_usage.extract_rollout(rollout)
            by_turn = {source["turn_id"]: source for source in extracted}
            self.assertEqual(by_turn["old"]["usage"]["input_tokens"], 4)
            late = next(event for event in by_turn["old"]["events"] if event["response_id"] == "late-old")
            self.assertEqual(late["root_turn_id"], "root-old")
            self.assertEqual(late["model"], "gpt-6-astra")
            self.assertEqual(late["effort"], "low")
            unknown = by_turn["unknown-turn"]["events"][0]
            self.assertEqual(unknown["model"], "unknown")
            self.assertEqual(unknown["model_source"], "unknown")
            self.assertEqual(unknown["effort"], "unknown")

    def test_effort_aliases_and_model_switch_do_not_reuse_an_old_effort(self):
        with tempfile.TemporaryDirectory() as temporary:
            rollout = Path(temporary) / "efforts.jsonl"
            rows = [
                context("turn-a", "model-a", "medium"),
                usage_record("explicit-flat", usage(1, 0, 1, 0, 2), turn_id="turn-a",
                             root_turn_id="root-a", response={"model": "model-b", "reasoning_effort": "high"}),
                context("turn-a", "model-c", None),
                usage_record("new-model-no-effort", usage(2, 0, 1, 0, 3), turn_id="turn-a",
                             root_turn_id="root-a"),
                context("turn-a", "model-c", "low", effort_field="reasoning_effort"),
                usage_record("context-alias", usage(3, 0, 1, 0, 4), turn_id="turn-a",
                             root_turn_id="root-a"),
                usage_record("explicit-nested", usage(4, 0, 2, 1, 6), turn_id="turn-a",
                             root_turn_id="root-a", response={"model": "model-d", "reasoning": {"effort": "xhigh"}}),
            ]
            write_jsonl(rollout, rows)
            events = measure_usage.extract_rollout(rollout)[0]["events"]
            self.assertEqual(events[0]["effort"], "high")
            self.assertEqual(events[0]["effort_source"], "response")
            self.assertEqual(events[1]["effort"], "unknown")
            self.assertEqual(events[1]["effort_source"], "unknown")
            self.assertEqual(events[2]["effort"], "low")
            self.assertEqual(events[2]["effort_source"], "turn_context")
            self.assertEqual(events[3]["effort"], "xhigh")
            self.assertEqual(events[3]["effort_source"], "response")

    def test_duplicate_identity_conflicts_are_reported_or_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            rollout = Path(temporary) / "conflict.jsonl"
            rows = [
                context("turn-a", "model-a", "low", root_turn_id="root-a"),
                usage_record("reused", usage(1, 0, 1, 0, 2), turn_id="turn-a", root_turn_id="root-a"),
                usage_record("reused", usage(2, 0, 1, 0, 3), turn_id="turn-b", root_turn_id="root-b"),
            ]
            write_jsonl(rollout, rows)
            with self.assertRaisesRegex(ValueError, "conflicting response identity"):
                measure_usage.extract_rollout(rollout)

            rows = [
                usage_record("same", usage(1, 0, 1, 0, 2), turn_id="turn-a", root_turn_id="root-a"),
                usage_record("same", usage(9, 0, 1, 0, 10), turn_id="turn-a", root_turn_id="root-a"),
            ]
            write_jsonl(rollout, rows)
            with self.assertRaisesRegex(ValueError, "conflicting usage"):
                measure_usage.extract_rollout(rollout)

            rows = [
                {"type": "response_item", "payload": {"type": "message", "turn_id": "turn-a",
                 "response_id": "enriched", "thread_id": "thread-1", "root_turn_id": "root-a"}},
                usage_record("enriched", usage(4, 1, 2, 1, 6), turn_id="turn-a", root_turn_id="root-a"),
            ]
            write_jsonl(rollout, rows)
            enriched = measure_usage.extract_rollout(rollout)[0]
            self.assertEqual(enriched["event_count"], 1)
            self.assertEqual(enriched["usage"]["input_tokens"], 4)

            first_path = Path(temporary) / "first.jsonl"
            second_path = Path(temporary) / "second.jsonl"
            write_jsonl(first_path, [usage_record("cross-source", usage(4, 1, 2, 1, 6),
                                                  turn_id="turn-a", root_turn_id="root-a",
                                                  thread_id="thread-a")])
            write_jsonl(second_path, [usage_record("cross-source", usage(4, 1, 2, 1, 6),
                                                   turn_id="turn-b", root_turn_id="root-b",
                                                   thread_id="thread-b")])
            report = measure_usage.build_report_from_extracted(
                measure_usage.extract_rollout(first_path, role="coordinator") +
                measure_usage.extract_rollout(second_path, role="worker")
            )
            conflicts = report["deduplication"]["native_response_id_identity_conflicts"]
            self.assertEqual(len(conflicts), 1)
            self.assertEqual(conflicts[0]["first_identity"]["root_turn_id"], "root-a")
            self.assertEqual(conflicts[0]["duplicate_identity"]["root_turn_id"], "root-b")

    def test_cumulative_deltas_are_safe_across_model_changes_and_missing_values(self):
        with tempfile.TemporaryDirectory() as temporary:
            rollout = Path(temporary) / "cumulative.jsonl"
            rows = [
                context("turn-a", "model-a", "low"),
                {"type": "event_msg", "payload": {"type": "token_count", "turn_id": "turn-a",
                 "info": {"total_token_usage": usage(100, 20, 10, 2, 110)}}},
                {"type": "event_msg", "payload": {"type": "token_count", "turn_id": "turn-a",
                 "info": {"total_token_usage": usage(125, 25, 15, 3, 140)}}},
                context("turn-a", "model-b", "high"),
                {"type": "event_msg", "payload": {"type": "token_count", "turn_id": "turn-a",
                 "info": {"total_token_usage": usage(130, 27, 17, 4, 147)}}},
                {"type": "event_msg", "payload": {"type": "token_count", "turn_id": "turn-a",
                 "info": {"total_token_usage": usage(137, 29, 20, 5, 157)}}},
            ]
            write_jsonl(rollout, rows)
            source = measure_usage.extract_rollout(rollout)[0]
            self.assertEqual(source["method"], "cumulative_total_delta")
            self.assertEqual([event["usage"]["input_tokens"] for event in source["events"]], [100, 25, 5, 7])
            self.assertEqual([event["model"] for event in source["events"]], ["unknown", "model-a", "unknown", "model-b"])
            self.assertEqual(source["events"][1]["model_source"], "turn_context")

            missing = Path(temporary) / "missing.jsonl"
            rows = [
                {"type": "event_msg", "payload": {"type": "token_count", "turn_id": "turn-m",
                 "info": {"total_token_usage": usage(10, 2, 3, 1, 13)}}},
                {"type": "event_msg", "payload": {"type": "token_count", "turn_id": "turn-m",
                 "info": {"total_token_usage": usage(None, None, 4, 1, None)}}},
                {"type": "event_msg", "payload": {"type": "token_count", "turn_id": "turn-m",
                 "info": {"total_token_usage": usage(20, 5, 6, 2, 26)}}},
                {"type": "event_msg", "payload": {"type": "token_count", "turn_id": "turn-m",
                 "info": {"total_token_usage": usage(30, 7, 8, 3, 38)}}},
            ]
            write_jsonl(missing, rows)
            events = measure_usage.extract_rollout(missing)[0]["events"]
            self.assertEqual([event["usage"]["input_tokens"] for event in events], [10, None, None, 10])

            reset = Path(temporary) / "reset.jsonl"
            rows = [
                {"type": "event_msg", "payload": {"type": "token_count", "turn_id": "turn-r",
                 "info": {"total_token_usage": usage(10, 2, 3, 1, 13)}}},
                {"type": "event_msg", "payload": {"type": "token_count", "turn_id": "turn-r",
                 "info": {"total_token_usage": usage(5, 1, 2, 1, 7)}}},
            ]
            write_jsonl(reset, rows)
            with self.assertRaisesRegex(ValueError, "cannot safely difference"):
                measure_usage.extract_rollout(reset)


if __name__ == "__main__":
    unittest.main()
