import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.harness import HarnessError, load_state, migrate_project


def v1_state() -> dict:
    return {
        "schema_version": 1,
        "skill_version": "1.0.0-rc.1",
        "revision": 7,
        "updated_at": "2026-09-17T12:00:00Z",
        "project": {
            "name": "Legacy project", "profile": "software", "risk": "standard",
            "lifecycle": "finite", "version": "candidate-1", "stage": "verification"
        },
        "scope": {
            "outcome": "Working product", "approved": True, "approval_ref": "chat-1",
            "exclusions": ["billing"], "sales_page": "not_offered"
        },
        "capabilities": {"files": "available", "execution": "available"},
        "requirements": [{"id": "REQ-1", "text": "Works", "required": True}],
        "tasks": [{"id": "TASK-1", "title": "Build", "status": "verified", "requirement_ids": ["REQ-1"]}],
        "checks": [{
            "id": "CHECK-1", "status": "passed", "required": True,
            "requirement_ids": ["REQ-1"], "task_ids": ["TASK-1"],
            "method": "old test", "version": "candidate-1",
            "executed_at": "2026-09-17T11:00:00Z",
            "evidence": [{"path": "evidence/old.log", "sha256": "a" * 64}]
        }],
        "operations": [
            {"id": "OP-1", "task_id": "TASK-1", "status": "failed", "observations": ["timeout"]},
            {"id": "OP-2", "task_id": "TASK-1", "status": "completed", "observations": ["receipt"]}
        ],
        "sources": [{"id": "SRC-1", "status": "unavailable", "used_by": [], "claim": "unused"}],
        "gates": [{
            "id": "notifications", "title": "Notifications", "kind": "verification",
            "required": True, "status": "pending", "version": None, "evidence": [],
            "approval_ref": None, "rationale": None
        }],
        "blockers": [],
        "notes": {"decisions": [], "mystery": ["preserve me"]},
        "next_action": "Handover",
        "future_field": {"unknown": True}
    }


class MigrationTests(unittest.TestCase):
    def write_v1(self, root: Path, state: dict | None = None) -> bytes:
        harness = root / ".harness"
        harness.mkdir()
        raw = (json.dumps(state or v1_state(), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        (harness / "state.json").write_bytes(raw)
        (harness / "events.jsonl").write_text("legacy-event\n", encoding="utf-8")
        return raw

    def test_migration_preserves_backup_and_fixes_known_v1_blockers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            original = self.write_v1(root)

            summary = migrate_project(root, "2.0.0-alpha.1")
            state = load_state(root)

            backup = Path(summary["backup_state"])
            self.assertEqual(backup.read_bytes(), original)
            self.assertEqual(
                Path(summary["backup_sha256"]).read_text(encoding="utf-8").strip(),
                hashlib.sha256(original).hexdigest(),
            )
            self.assertEqual(state["schema_version"], "2.0")
            self.assertEqual(state["stage"], "verification")
            self.assertEqual(state["checks"]["current"][0]["status"], "stale")
            self.assertEqual(state["sources"]["active"], [])
            self.assertEqual(state["blockers"]["active"], [])
            self.assertNotIn("sales_page", state["scope"])
            self.assertIn("future_field", state["legacy"]["unmapped"])

    def test_unknown_operation_remains_open_and_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            state = v1_state()
            state["operations"] = [{"id": "OP-9", "task_id": None, "status": "unknown", "observations": []}]
            self.write_v1(root, state)

            migrate_project(root, "2.0.0-alpha.1")
            migrated = load_state(root)

            self.assertEqual(migrated["operations"]["open"][0]["status"], "unknown")
            self.assertEqual(migrated["blockers"]["active"][0]["intended_effect_id"], "EFF-OP-9")

    def test_invalid_v1_does_not_replace_source_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            original = self.write_v1(root, {"schema_version": 99})

            with self.assertRaises(HarnessError):
                migrate_project(root, "2.0.0-alpha.1")

            self.assertEqual((root / ".harness/state.json").read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
