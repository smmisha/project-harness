import tempfile
import unittest
from pathlib import Path

from scripts.harness import (
    init_project,
    load_state,
    new_state,
    operation_retry_allowed,
    record_operation,
    recovery_summary,
    resolve_effect_blockers,
)


class OperationRecoveryTests(unittest.TestCase):
    def test_unknown_operation_cannot_be_retried_blindly(self) -> None:
        operation = {
            "id": "OP-1", "status": "unknown", "intended_effect_id": "EFF-write-1",
            "idempotency_key": "key-1", "observations": []
        }
        self.assertFalse(operation_retry_allowed(operation))
        self.assertTrue(operation_retry_allowed(operation, observed_receipt="receipt-1"))
        self.assertTrue(operation_retry_allowed(operation, idempotency_key="key-1"))
        self.assertFalse(operation_retry_allowed(operation, idempotency_key="other"))

    def test_confirmed_effect_closes_only_matching_blocker(self) -> None:
        state = new_state("Example", "2.0.0-alpha.1")
        state["blockers"]["active"] = [
            {"id": "BLK-1", "intended_effect_id": "EFF-1", "reason": "first failed"},
            {"id": "BLK-2", "intended_effect_id": "EFF-2", "reason": "other"},
        ]
        closed = resolve_effect_blockers(state, "EFF-1")
        self.assertEqual(closed, ["BLK-1"])
        self.assertEqual([item["id"] for item in state["blockers"]["active"]], ["BLK-2"])

    def test_recovery_summary_preserves_work_and_surfaces_unknown_effect(self) -> None:
        state = new_state("Example", "2.0.0-alpha.1")
        state["scope"]["artifact_refs"] = ["src/working.py"]
        state["operations"]["open"] = [{
            "id": "OP-1", "status": "unknown", "intended_effect_id": "EFF-1",
            "task_id": None, "idempotency_key": None, "observations": []
        }]
        summary = recovery_summary(state)
        self.assertEqual(summary["preserve_artifacts"], ["src/working.py"])
        self.assertEqual(summary["unknown_effects"], ["OP-1"])
        self.assertIn("reconcile", summary)

    def test_successful_retry_closes_failed_effect_blocker_and_keeps_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.0-alpha.1")
            failed = {
                "id": "OP-1", "status": "failed", "intended_effect_id": "EFF-1",
                "task_id": None, "idempotency_key": "key-1", "observations": ["timeout"]
            }
            first = record_operation(root, failed, 0, "test")
            self.assertEqual([item["id"] for item in first["blockers"]["active"]], ["BLK-OP-1"])
            succeeded = {
                "id": "OP-2", "status": "succeeded", "intended_effect_id": "EFF-1",
                "task_id": None, "idempotency_key": "key-1", "observations": ["receipt-1"]
            }
            second = record_operation(root, succeeded, 1, "test")
            self.assertEqual(second["blockers"]["active"], [])
            events = (root / ".harness/events.jsonl").read_text(encoding="utf-8")
            self.assertIn('"new_status":"failed"', events)
            self.assertIn('"new_status":"succeeded"', events)
            self.assertEqual(load_state(root)["revision"], 2)


if __name__ == "__main__":
    unittest.main()
