"""Acceptance-bound return checks, using actual temporary files and CLI calls."""
import copy
import hashlib
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import policy_contract as policy


class ResultTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="crew-result-")
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name)
        for name in ("a", "b", "log"):
            (self.workspace / name).write_text(name + " original")
        self.artifacts = [dict(id=n, path=n, range="all", version=policy.file_version(self.workspace / n)) for n in ("a", "b", "log")]
        self.brief = dict(task_id="repair", revision=2, scope=["a"], do_not_touch=["b"], expected_result="repair a; preserve b",
                          acceptance={"A1": "a repaired", "A2": "b preserved"}, context=dict(goal="repair", verified_facts=[], artifact_index=copy.deepcopy(self.artifacts), decisions=[], open_items=[], validation=[]))
        self.result = dict(task_id="repair", revision=2, brief_version=policy.brief_version(self.brief), status="PASS", summary="repaired", actual_changes=["a"], artifact_index=copy.deepcopy(self.artifacts), validation=[self.record("A1", "a"), self.record("A2", "b")], unfinished=[])
        self.assertEqual(policy.validate_brief(self.brief, base_dir=self.workspace), [])

    def record(self, criterion, source):
        return dict(task_id="repair", revision=2, criterion=criterion, status="PASS", method="read " + source, inputs=[source], input_versions={source: policy.file_version(self.workspace / source)}, evidence=["log"], conditions={"reader": "UTF-8"})

    def errors(self, result=None):
        return policy.validate_result(self.result if result is None else result, brief=self.brief, base_dir=self.workspace)

    def audit_case(self, result):
        brief, source, receipt = (self.workspace / n for n in ("brief", "result", "receipt"))
        brief.write_text(json.dumps(self.brief))
        source.write_text(json.dumps(result))
        cmd = [sys.executable, "-B", policy.__file__, str(brief), "--result", str(source),
               "--base-dir", str(self.workspace)]
        receipt.write_bytes(subprocess.check_output(cmd + ["--audit-summary"]))
        return cmd + ["--audit-note", str(receipt)]

    def note(self, cmd, review, *, valid=True):
        raw = review if isinstance(review, str) else json.dumps(review)
        proc = subprocess.run(cmd, input=raw, capture_output=True, text=True)
        data = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 0 if valid else 1, data)
        self.assertIs(data["result_valid"], valid)
        self.assertIs(data["task_completion_verified"], False)
        self.assertEqual("note" in data, valid)
        return data.get("note")

    def test_audit_note_never_infers_decision_or_skips_criteria(self):
        cmd = self.audit_case(self.result)
        review = dict(auditor="gpt-6.3-astra/high", decision="RETURN", findings={"A1": "a differs, fix line 1", "A2": "b intact"})
        note = self.note(cmd, review)
        self.assertEqual(note["decision"], "RETURN")
        self.assertEqual(note["result_sha256"], hashlib.sha256((self.workspace / "result").read_bytes()).hexdigest())
        self.assertEqual(note["brief_version"], self.result["brief_version"])
        self.assertEqual(self.note(cmd, dict(review, decision="ACCEPT"))["findings"], review["findings"])
        for patch in [dict(auditor=" "), dict(auditor="gpt-6.2-sol/xhigh"), dict(decision="PASS"), dict(findings={"A1":"x"}),
                      dict(findings={"A1":"x","A2":" "}), dict(revision=3)]:
            self.note(cmd, dict(review, **patch), valid=False)
        self.note(cmd, dict(review, findings={"A1": "x" * policy.DEFAULT_MAX_CHARS, "A2": "ok"}), valid=False)
        self.note(cmd, json.dumps(review).replace('"A2":', '"A2":"old","A2":'), valid=False)

    def test_audit_note_cannot_upgrade_partial(self):
        self.result.update(status="PARTIAL", unfinished=["missing b"])
        self.result["validation"][1] = dict(criterion="A2", status="BLOCKED", reason="missing b")
        cmd = self.audit_case(self.result)
        review = dict(auditor="gpt-6.3-astra/high", decision="BLOCKED", findings={"A1":"a ok", "A2":"need b"})
        self.assertEqual(self.note(cmd, review)["status"], "PARTIAL")
        self.note(cmd, dict(review, decision="ACCEPT"), valid=False)

    def test_audit_note_rechecks_receipt_bytes_and_evidence(self):
        review = dict(auditor="gpt-6.3-astra/high", decision="ACCEPT", findings={"A1":"a ok", "A2":"b ok"})
        for name, edit in [("receipt", lambda s: s.replace('"revision":2', '"revision":2.0')),
                           ("receipt", lambda s: s.replace("all", "truncated")),
                           ("result", lambda s: s + " "), ("brief", lambda s: s.replace("repair a", "redo a")),
                           ("log", lambda s: "changed")]:
            cmd = self.audit_case(self.result)
            path = self.workspace / name
            path.write_text(edit(path.read_text()))
            self.note(cmd, review, valid=False)

    def test_documented_pipe_handoff_and_failure_exit(self):
        import re
        doc = (ROOT / "templates/long-horizon-contract.md").read_text()
        commands = re.findall(r'^python3 -B "\$policy" <\(printf .*$', doc, re.M)
        self.assertEqual(len(commands), 2)
        original = {f.name: f.read_bytes() for f in self.workspace.iterdir()}
        blocked = dict(self.result, status="BLOCKED", actual_changes=[], artifact_index=[],
                       validation=[dict(criterion=c, status="BLOCKED", reason="no evidence") for c in self.brief["acceptance"]],
                       unfinished=["no evidence"])
        invalid = copy.deepcopy(self.result)
        invalid["validation"][0].update(inputs=[], evidence=[], conditions="readonly")
        for shell in ("bash", "zsh"):
            if not shutil.which(shell):
                continue
            env = dict(os.environ, policy=policy.__file__, workspace=str(self.workspace),
                       brief_json=json.dumps(self.brief))
            def run(command):
                return subprocess.run([shell, "-c", command], cwd=self.workspace, env=env,
                                      capture_output=True, text=True)
            receipt = json.loads(run(commands[0]).stdout)
            self.assertTrue(receipt["packet_valid"])
            for value in [self.result, blocked, invalid, dict(self.result, brief_version="stale")]:
                env["result_json"] = json.dumps(value)
                check = run(commands[1] + "\necho subsequent-command")
                data = json.loads(check.stdout.splitlines()[0])
                if value is invalid or value["brief_version"] == "stale":
                    self.assertNotEqual(check.returncode, 0)
                    self.assertFalse(data["result_valid"])
                    self.assertNotIn("subsequent-command", check.stdout)
                else:
                    self.assertEqual(check.returncode, 0)
                    self.assertEqual(data["brief_version"], receipt["brief_version"])
                    self.assertEqual(data["audit"]["status"], value["status"])
                    self.assertFalse(data["task_completion_verified"])
            self.assertEqual(original, {f.name: f.read_bytes() for f in self.workspace.iterdir()})

    def test_complete_return_and_content_fingerprint(self):
        self.assertEqual(self.errors(), [])
        self.assertEqual(policy.brief_version(self.brief), policy.brief_version(dict(reversed(list(self.brief.items())))))

    def test_audit_summary_binds_exact_result_and_rejects_stale_evidence(self):
        brief, result = self.workspace / "brief.json", self.workspace / "result.json"
        brief.write_text(json.dumps(self.brief))
        self.result.update(status="PARTIAL", unfinished=["missing input"])
        self.result["validation"][1] = dict(criterion="A2", status="BLOCKED", reason="missing input")
        raw = (json.dumps(self.result) + "\r\n").encode()
        result.write_bytes(raw)
        command = [sys.executable, "-B", policy.__file__, str(brief), "--result", str(result),
                   "--base-dir", str(self.workspace), "--audit-summary"]
        receipt = json.loads(subprocess.check_output(command))
        self.assertFalse(receipt["task_completion_verified"])
        audit = receipt["audit"]
        self.assertEqual(audit["result_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(audit["status"], "PARTIAL")
        self.assertEqual(audit["evidence_locations"], {"log": {"path": "log", "range": "all"}})
        self.assertEqual(audit["unfinished"], ["missing input"])
        self.assertEqual(audit["validation"], [
            dict(criterion="A1", status="PASS", inputs=["a"], evidence=["log"]),
            self.result["validation"][1]])
        (self.workspace / "log").write_text("changed")
        failed = subprocess.run(command, capture_output=True)
        self.assertEqual(failed.returncode, 1)
        self.assertNotIn("audit", json.loads(failed.stdout))

    def test_empty_conditions_cannot_pass_or_be_reused(self):
        check = self.result["validation"][0]
        check["conditions"] = {}
        self.assertTrue(any(e["field"].endswith(".conditions") for e in self.errors()))
        self.assertFalse(policy.validation_reusable(
            check, task_id="repair", revision=2, input_versions=check["input_versions"],
            method=check["method"], conditions={}, dependencies_known=True))

    def test_pass_with_missing_acceptance_rejected(self):
        self.result["validation"].pop()
        self.assertTrue(any("missing acceptance" in e["message"] for e in self.errors()))

    def test_summary_cannot_replace_original_constraints_or_acceptance(self):
        for field, value in (("do_not_touch", []), ("acceptance", {"A1": "a repaired"})):
            with self.subTest(field=field):
                shortened = copy.deepcopy(self.brief)
                shortened[field] = value
                self.result["brief_version"] = policy.brief_version(shortened)
                self.assertTrue(any(e["field"] == "brief_version" for e in self.errors()))

    def test_old_result_rejected_without_undoing_existing_writes(self):
        (self.workspace / "a").write_text("old worker already wrote this")
        self.result["revision"] = 1
        self.result["artifact_index"][0]["version"] = policy.file_version(self.workspace / "a")
        self.assertTrue(any(e["field"] == "revision" for e in self.errors()))
        self.assertEqual((self.workspace / "a").read_text(), "old worker already wrote this")

    def test_legitimate_edit_accepts_fresh_check_without_revalidating_preedit_hash(self):
        (self.workspace / "a").write_text("repaired")
        self.result["artifact_index"][0]["version"] = policy.file_version(self.workspace / "a")
        self.result["validation"][0] = self.record("A1", "a")
        self.assertEqual(self.errors(), [])
        self.assertTrue(policy.validate_brief(self.brief, base_dir=self.workspace))

    def test_local_repair_invalidates_only_affected_check(self):
        old = copy.deepcopy(self.result["validation"])
        (self.workspace / "a").write_text("repaired")
        for record, source, expected in ((old[0], "a", False), (old[1], "b", True)):
            self.assertEqual(policy.validation_reusable(record, task_id="repair", revision=2, input_versions={source: policy.file_version(self.workspace / source)}, method=record["method"], conditions=record["conditions"], dependencies_known=True), expected)
        self.result["artifact_index"][0]["version"] = policy.file_version(self.workspace / "a")
        self.assertTrue(self.errors())
        self.result["validation"][0] = self.record("A1", "a")
        self.assertEqual(self.result["validation"][1], old[1])
        self.assertEqual(self.errors(), [])

    def test_missing_and_modified_evidence_rejected(self):
        (self.workspace / "log").write_text("changed log")
        self.assertTrue(self.errors())
        (self.workspace / "log").unlink()
        self.assertTrue(self.errors())

    def test_executed_checks_need_method_versions_evidence_conditions(self):
        for field in ("method", "input_versions", "evidence", "conditions"):
            result = copy.deepcopy(self.result)
            del result["validation"][0][field]
            with self.subTest(field=field):
                self.assertTrue(self.errors(result))

    def test_duplicate_unknown_and_stale_checks_rejected(self):
        for change in ({"criterion": "A2"}, {"criterion": "A9"}, {"revision": 1}, {"task_id": "other"}):
            result = copy.deepcopy(self.result)
            result["validation"][0].update(change)
            self.assertTrue(self.errors(result))

    def test_pass_cannot_hide_unfinished_or_failed_checks(self):
        for change in ({"unfinished": ["still working"]}, {"validation": [self.record("A1", "a"), {"criterion": "A2", "status": "NOT_RUN", "reason": "pending"}]}):
            self.assertTrue(self.errors({**self.result, **change}))

    def test_partial_failed_and_blocked_reports_can_be_valid(self):
        for status, check in (("PARTIAL", "NOT_RUN"), ("BLOCKED", "BLOCKED"), ("FAIL", "FAIL")):
            result = copy.deepcopy(self.result)
            result.update(status=status, unfinished=["A2 incomplete"])
            if check == "FAIL":
                result["validation"][1]["status"] = check
            else:
                result["validation"][1] = dict(criterion="A2", status=check, reason="fixture issue")
            self.assertEqual(self.errors(result), [])
            result["unfinished"] = []
            self.assertTrue(self.errors(result))

    def test_bad_types_extra_fields_and_size_rejected(self):
        for result in ([], {**self.result, "acceptance": {}}, {**self.result, "revision": True}, {**self.result, "artifact_index": None}, {**self.result, "summary": "x" * 12000}, {**self.result, "validation": [None]}):
            self.assertTrue(self.errors(result))

    def test_cli_checks_result_duplicate_keys_and_completion_boundary(self):
        brief = self.workspace / "brief.json"
        returned = self.workspace / "result.json"
        brief.write_text(json.dumps(self.brief))
        command = [sys.executable, "-B", str(ROOT / "scripts/policy_contract.py"), str(brief), "--result", str(returned), "--base-dir", str(self.workspace)]
        for raw, expected in ((json.dumps(self.result), 0), (json.dumps(self.result).replace('"revision": 2', '"revision": 1, "revision": 2', 1), 1), ("{broken", 1), (" " * 12001, 1)):
            returned.write_text(raw)
            run = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(run.returncode, expected, run.stdout + run.stderr)
            data = json.loads(run.stdout)
            self.assertEqual(data["result_valid"], expected == 0)
            self.assertFalse(data["task_completion_verified"])


if __name__ == "__main__":
    unittest.main()
