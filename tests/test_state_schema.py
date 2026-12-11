import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.harness import _check_issues, init_project, load_state, new_state, validate_state


def bare_check(**overrides):
    check = {
        "id": "CHK-1", "status": "planned", "required": False,
        "requirement_ids": [], "task_ids": [], "method": "m", "subject": "s",
        "input_paths": [], "environment": {}, "evidence_refs": [], "invalidated_by": [],
        "snapshot_fingerprint": None, "executed_at": None,
    }
    check.update(overrides)
    return check


class StateValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state = new_state("Example", "2.0.0-alpha.1")

    def test_new_state_is_valid(self) -> None:
        self.assertEqual(validate_state(self.state), [])

    def test_duplicate_active_ids_are_rejected(self) -> None:
        item = {"id": "REQ-1", "text": "Required", "status": "active"}
        self.state["requirements"]["active"] = [item, copy.deepcopy(item)]
        self.assertIn("duplicate active ID: REQ-1", validate_state(self.state))

    def test_passed_check_requires_current_fingerprint_and_evidence(self) -> None:
        self.state["checks"]["current"] = [{
            "id": "CHK-1", "status": "passed", "required": True,
            "requirement_ids": [], "task_ids": [], "method": "test",
            "subject": "artifact", "input_paths": ["artifact.txt"],
            "snapshot_fingerprint": None, "environment": {},
            "executed_at": None, "evidence_refs": [], "invalidated_by": []
        }]
        issues = validate_state(self.state)
        self.assertTrue(any("CHK-1" in issue and "fingerprint" in issue for issue in issues))
        self.assertTrue(any("CHK-1" in issue and "evidence" in issue for issue in issues))

    def test_bare_planned_check_is_rejected(self) -> None:
        self.state["checks"]["current"] = [{"id": "CHK-1", "status": "planned"}]
        issues = validate_state(self.state)
        self.assertTrue(any("CHK-1" in issue for issue in issues))

    def test_missing_nullable_fields_are_rejected_but_explicit_null_is_accepted(self) -> None:
        base = {
            "id": "CHK-1", "status": "planned", "required": False,
            "requirement_ids": [], "task_ids": [], "method": "m", "subject": "s",
            "input_paths": [], "environment": {}, "evidence_refs": [], "invalidated_by": [],
        }
        self.state["checks"]["current"] = [dict(base)]
        issues = validate_state(self.state)
        self.assertTrue(any("snapshot_fingerprint" in issue for issue in issues))
        self.assertTrue(any("executed_at" in issue for issue in issues))

        self.state["checks"]["current"] = [dict(base, snapshot_fingerprint=None, executed_at=None)]
        issues = validate_state(self.state)
        self.assertFalse(any("snapshot_fingerprint" in issue or "executed_at" in issue for issue in issues))

    def test_null_requirement_ids_is_a_validation_issue_not_a_crash(self) -> None:
        self.state["checks"]["current"] = [{
            "id": "CHK-1", "status": "planned", "required": False,
            "requirement_ids": None, "task_ids": [], "method": "test",
            "subject": "artifact", "input_paths": [], "snapshot_fingerprint": None,
            "environment": {}, "executed_at": None, "evidence_refs": [], "invalidated_by": [],
        }]
        issues = validate_state(self.state)
        self.assertTrue(any("CHK-1" in issue and "requirement_ids" in issue for issue in issues))

    def test_unknown_operation_requires_intended_effect(self) -> None:
        self.state["operations"]["open"] = [{
            "id": "OP-1", "status": "unknown", "intended_effect_id": None,
            "task_id": None, "idempotency_key": None, "observations": []
        }]
        self.assertTrue(any("intended_effect_id" in issue for issue in validate_state(self.state)))

    def test_unknown_stage_is_rejected(self) -> None:
        self.state["stage"] = "tasks"
        self.assertIn("unsupported stage: tasks", validate_state(self.state))

    def test_state_enum_fields_reject_wrong_types_without_crashing(self) -> None:
        for field in ("depth", "stage", "result_status"):
            for value in (None, False, 42, 1.5, [], {}, ["managed"]):
                with self.subTest(field=field, value=value):
                    state = copy.deepcopy(self.state)
                    state[field] = value
                    issues = validate_state(state)
                    self.assertTrue(any(f"unsupported {field}:" in issue for issue in issues))

    def test_operation_status_rejects_wrong_types_without_crashing(self) -> None:
        for value in (None, False, 42, [], {}, ["in_progress"]):
            with self.subTest(value=value):
                self.state["operations"]["open"] = [{"id": "OP-1", "status": value}]
                issues = validate_state(self.state)
                self.assertTrue(any("unsupported operation status" in issue for issue in issues))

    def test_operation_task_reference_rejects_wrong_types_without_crashing(self) -> None:
        for value in (False, 42, [], {}, ["TASK-1"]):
            with self.subTest(value=value):
                self.state["operations"]["open"] = [{
                    "id": "OP-1", "status": "in_progress", "task_id": value,
                }]
                issues = validate_state(self.state)
                self.assertTrue(any("OP-1 references unknown task" in issue for issue in issues))

    def test_capabilities_must_match_schema(self) -> None:
        for invalid in (None, [], {"files": None}, {"files": "maybe"}):
            with self.subTest(invalid=invalid):
                self.state["capabilities"] = invalid
                self.assertTrue(any("capabilities" in issue for issue in validate_state(self.state)))

    def test_scope_lists_must_match_schema(self) -> None:
        self.state["scope"]["artifact_refs"] = None
        self.assertTrue(any("scope" in issue for issue in validate_state(self.state)))

    def test_project_id_must_match_schema_pattern(self) -> None:
        self.state["project_id"] = "PROJECT- bad chars!"
        self.assertTrue(any("project_id" in issue for issue in validate_state(self.state)))

    def test_unexpected_top_level_field_is_rejected(self) -> None:
        self.state["rogue_field"] = "x"
        self.assertIn("unexpected top-level field: rogue_field", validate_state(self.state))

    def test_checks_container_rejects_extra_keys(self) -> None:
        self.state["checks"] = {"current": [], "rogue": 1}
        self.assertIn("checks must contain only current", validate_state(self.state))

    def test_operations_container_rejects_extra_keys(self) -> None:
        self.state["operations"] = {"open": [], "rogue": 1}
        self.assertIn("operations must contain only open", validate_state(self.state))

    def test_extensions_and_legacy_must_be_objects_when_present(self) -> None:
        state = copy.deepcopy(self.state)
        state["extensions"] = "not-an-object"
        self.assertIn("extensions must be an object", validate_state(state))

        state = copy.deepcopy(self.state)
        state["legacy"] = []
        self.assertIn("legacy must be an object", validate_state(state))

        state = copy.deepcopy(self.state)
        state["extensions"] = {"note": "ok"}
        state["legacy"] = {}
        self.assertEqual(validate_state(state), [])


class CheckIssuesSchemaConformanceTests(unittest.TestCase):
    def test_status_rejects_wrong_types_without_crashing(self) -> None:
        for value in (None, False, 42, [], {}, ["planned"]):
            with self.subTest(value=value):
                issues = _check_issues(bare_check(status=value), set(), set())
                self.assertTrue(any("unsupported check status" in issue for issue in issues))

    def test_reference_lists_reject_wrong_types_without_crashing(self) -> None:
        for field in ("requirement_ids", "task_ids"):
            for value in (None, False, 42, 1.5, {}, "REQ-1"):
                with self.subTest(field=field, value=value):
                    issues = _check_issues(bare_check(**{field: value}), set(), set())
                    self.assertIn(f"CHK-1 requires a list '{field}' field", issues)

    def test_reference_items_reject_wrong_types_without_crashing(self) -> None:
        for field in ("requirement_ids", "task_ids"):
            for value in (None, False, 42, [], {}):
                with self.subTest(field=field, value=value):
                    issues = _check_issues(bare_check(**{field: [value]}), set(), set())
                    self.assertTrue(any(f"{field} items must match" in issue for issue in issues))

    def test_valid_reference_items_still_check_requirement_and_task_membership(self) -> None:
        check = bare_check(requirement_ids=["REQ-1"], task_ids=["TASK-1"])
        self.assertEqual(_check_issues(check, {"REQ-1"}, {"TASK-1"}), [])
        issues = _check_issues(check, set(), set())
        self.assertIn("CHK-1 references unknown requirement: REQ-1", issues)
        self.assertIn("CHK-1 references unknown task: TASK-1", issues)

    def test_check_id_must_match_schema_pattern(self) -> None:
        issues = _check_issues(bare_check(id="CHK- bad!"), set(), set())
        self.assertTrue(any("CHK-[A-Za-z0-9._-]+" in issue for issue in issues))

    def test_requirement_and_task_id_items_must_match_pattern(self) -> None:
        issues = _check_issues(bare_check(requirement_ids=["REQ- bad!"]), {"REQ- bad!"}, set())
        self.assertTrue(any("requirement_ids items must match" in issue for issue in issues))
        issues = _check_issues(bare_check(task_ids=["TASK- bad!"]), set(), {"TASK- bad!"})
        self.assertTrue(any("task_ids items must match" in issue for issue in issues))

    def test_id_list_fields_reject_duplicate_items(self) -> None:
        issues = _check_issues(bare_check(requirement_ids=["REQ-1", "REQ-1"]), {"REQ-1"}, set())
        self.assertTrue(any("requirement_ids must not contain duplicate items" in issue for issue in issues))
        issues = _check_issues(bare_check(input_paths=["a", "a"]), set(), set())
        self.assertTrue(any("input_paths must not contain duplicate items" in issue for issue in issues))

    def test_nonempty_string_list_items_are_enforced(self) -> None:
        for field in ("input_paths", "evidence_refs", "invalidated_by"):
            with self.subTest(field=field):
                issues = _check_issues(bare_check(**{field: [""]}), set(), set())
                self.assertTrue(any(f"{field} items must be non-empty strings" in issue for issue in issues))

    def test_environment_values_must_be_json_scalars(self) -> None:
        issues = _check_issues(bare_check(environment={"k": {"nested": 1}}), set(), set())
        self.assertTrue(any("environment values must be" in issue for issue in issues))
        issues = _check_issues(bare_check(environment={"os": "windows", "n": 3, "ok": True, "x": None}), set(), set())
        self.assertFalse(any("environment values must be" in issue for issue in issues))

    def test_extensions_must_be_an_object_when_present(self) -> None:
        issues = _check_issues(bare_check(extensions="not-an-object"), set(), set())
        self.assertTrue(any("extensions must be an object" in issue for issue in issues))
        issues = _check_issues(bare_check(extensions={"note": "ok"}), set(), set())
        self.assertFalse(any("extensions" in issue for issue in issues))

    def test_unexpected_check_field_is_rejected(self) -> None:
        issues = _check_issues(bare_check(rogue="x"), set(), set())
        self.assertTrue(any("unexpected fields" in issue and "rogue" in issue for issue in issues))


class InvalidRecordCliTests(unittest.TestCase):
    def test_invalid_writes_return_json_and_preserve_state_and_history(self) -> None:
        helper = Path(__file__).resolve().parents[1] / "scripts" / "harness.py"
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            state_path = init_project(root, "CLI validation", "2.0.5")
            original_state = state_path.read_bytes()
            events_path = root / ".harness" / "events.jsonl"
            original_events = events_path.read_bytes()
            state = load_state(root)
            invalid_stage = copy.deepcopy(state)
            invalid_stage["stage"] = []
            invalid_references = copy.deepcopy(state)
            invalid_references["checks"]["current"] = [bare_check(requirement_ids=42)]
            cases = (
                ("apply", "--candidate", invalid_stage),
                ("apply", "--candidate", invalid_references),
                ("record-check", "--record", bare_check(status=[])),
                ("record-check", "--record", bare_check(requirement_ids=42)),
                ("record-check", "--record", bare_check(task_ids=[{}])),
                ("record-operation", "--record", {"id": "OP-1", "status": []}),
                ("record-operation", "--record", {
                    "id": "OP-1", "status": "in_progress", "task_id": {},
                }),
            )
            record_path = root / "invalid-record.json"
            for command, flag, record in cases:
                with self.subTest(command=command, record=record):
                    record_path.write_text(json.dumps(record), encoding="utf-8")
                    result = subprocess.run(
                        [sys.executable, "-B", str(helper), command, "--root", str(root),
                         flag, str(record_path), "--expected-revision", "0"],
                        capture_output=True, text=True, timeout=30, check=False,
                    )
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertEqual(result.stdout, "")
                    self.assertNotIn("Traceback", result.stderr)
                    error = json.loads(result.stderr)
                    self.assertEqual(error["status"], "invalid")
                    self.assertTrue(error["issues"])
                    self.assertEqual(state_path.read_bytes(), original_state)
                    self.assertEqual(events_path.read_bytes(), original_events)
                    self.assertFalse((root / ".harness" / "history").exists())
                    self.assertFalse((root / ".harness" / ".lock").exists())


if __name__ == "__main__":
    unittest.main()
