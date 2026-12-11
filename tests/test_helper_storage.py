import json
import tempfile
import unittest
from pathlib import Path

from scripts.harness import (
    ConflictError,
    HarnessError,
    acquire_lock,
    apply_candidate,
    init_project,
    load_state,
    release_lock,
    status_summary,
    ValidationError,
)


class HelperStorageTests(unittest.TestCase):
    def test_init_creates_state_events_and_directories_without_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            state_path = init_project(root, "Example", "2.0.0-alpha.1")
            original = state_path.read_bytes()

            with self.assertRaises(ConflictError):
                init_project(root, "Other", "2.0.0-alpha.1")

            self.assertEqual(state_path.read_bytes(), original)
            self.assertTrue((root / ".harness/events.jsonl").is_file())
            self.assertTrue((root / ".harness/evidence").is_dir())
            self.assertTrue((root / ".harness/proposals").is_dir())

    def test_status_reports_no_invented_percentage(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.0-alpha.1")
            summary = status_summary(load_state(root))
            self.assertEqual(summary["stage"], "sketch_clarify")
            self.assertNotIn("percent", summary)

    def test_apply_uses_expected_revision_and_appends_event(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.0-alpha.1")
            candidate = load_state(root)
            candidate["next_action"] = "Write SPEC"

            applied = apply_candidate(root, candidate, expected_revision=0, actor="test")

            self.assertEqual(applied["revision"], 1)
            self.assertEqual(load_state(root)["next_action"], "Write SPEC")
            events = (root / ".harness/events.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(events), 2)
            self.assertEqual(json.loads(events[-1])["kind"], "state_applied")
            historical = json.loads((root / ".harness/history/state-rev-00000000.json").read_text(encoding="utf-8"))
            self.assertEqual(historical["revision"], 0)
            self.assertNotEqual(historical["next_action"], "Write SPEC")

            with self.assertRaises(ConflictError):
                apply_candidate(root, candidate, expected_revision=0, actor="test")

    def test_history_preserves_each_previous_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.0-alpha.1")
            first = load_state(root)
            first["requirements"]["active"] = [{"id": "REQ-1", "text": "Original", "required": True}]
            apply_candidate(root, first, 0, "test")
            second = load_state(root)
            second["requirements"]["active"][0]["text"] = "Revised"
            apply_candidate(root, second, 1, "test")
            history = root / ".harness/history"
            old = json.loads((history / "state-rev-00000001.json").read_text(encoding="utf-8"))
            self.assertEqual(old["requirements"]["active"][0]["text"], "Original")
            self.assertEqual(load_state(root)["requirements"]["active"][0]["text"], "Revised")

    def test_invalid_capabilities_do_not_change_state_or_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.0-alpha.1")
            candidate = load_state(root)
            candidate["capabilities"] = None
            with self.assertRaises(ValidationError):
                apply_candidate(root, candidate, 0, "test")
            self.assertEqual(load_state(root)["revision"], 0)
            self.assertFalse((root / ".harness/history").exists())

    def test_existing_lock_blocks_second_writer(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.0-alpha.1")
            token = acquire_lock(root, "test")
            try:
                with self.assertRaises(ConflictError):
                    acquire_lock(root, "other")
            finally:
                release_lock(root, token)

    def test_nonexistent_root_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            missing = Path(temp_dir) / "missing"
            with self.assertRaises(HarnessError):
                init_project(missing, "Example", "2.0.0-alpha.1")


if __name__ == "__main__":
    unittest.main()
