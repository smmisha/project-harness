import tempfile
import unittest
from pathlib import Path

from scripts.harness import (
    apply_candidate,
    init_project,
    invalidate_checks,
    load_state,
    new_state,
    record_check,
    release_issues,
    snapshot_fingerprint,
)


def passed_check(check_id: str, requirement_id: str, path: str) -> dict:
    return {
        "id": check_id,
        "status": "passed",
        "required": True,
        "requirement_ids": [requirement_id],
        "task_ids": [],
        "method": "fixture",
        "subject": "fixture",
        "input_paths": [path],
        "snapshot_fingerprint": "a" * 64,
        "environment": {},
        "executed_at": "2026-09-17T12:00:00Z",
        "evidence_refs": [".harness/evidence/result.txt"],
        "invalidated_by": [],
    }


class CheckTests(unittest.TestCase):
    def test_empty_new_project_is_not_ready_for_release(self) -> None:
        state = new_state("Example", "2.0.0-alpha.1")
        issues = release_issues(state)
        self.assertTrue(any("stage" in issue for issue in issues))
        self.assertTrue(any("ready for release" in issue for issue in issues))
        self.assertTrue(any("requirement" in issue for issue in issues))

    def test_only_dependent_passed_check_becomes_stale(self) -> None:
        checks = [passed_check("CHK-1", "REQ-1", "src/a.py"), passed_check("CHK-2", "REQ-2", "src/b.py")]
        changed = invalidate_checks(checks, ["src/a.py"], "change-1")
        self.assertEqual(changed[0]["status"], "stale")
        self.assertEqual(changed[1]["status"], "passed")

    def test_old_log_for_other_snapshot_does_not_release(self) -> None:
        state = new_state("Example", "2.0.0-alpha.1")
        state["requirements"]["active"] = [{"id": "REQ-1", "text": "Works", "required": True}]
        check = passed_check("CHK-1", "REQ-1", "product.txt")
        check["status"] = "stale"
        state["checks"]["current"] = [check]
        self.assertTrue(any("REQ-1" in issue for issue in release_issues(state)))

    def test_unavailable_unused_source_does_not_block_release(self) -> None:
        state = new_state("Example", "2.0.0-alpha.1")
        state["stage"] = "verification"
        state["result_status"] = "ready_for_release"
        state["requirements"]["active"] = [{"id": "REQ-1", "text": "Works", "required": True}]
        state["checks"]["current"] = [passed_check("CHK-1", "REQ-1", "report.md")]
        state["sources"]["active"] = [{"id": "SRC-1", "status": "unavailable", "used_by": []}]
        self.assertEqual(release_issues(state), [])

    def test_unavailable_used_source_blocks_dependent_requirement(self) -> None:
        state = new_state("Example", "2.0.0-alpha.1")
        state["requirements"]["active"] = [{"id": "REQ-1", "text": "Fresh fact", "required": True}]
        state["checks"]["current"] = [passed_check("CHK-1", "REQ-1", "report.md")]
        state["sources"]["active"] = [{"id": "SRC-1", "status": "unavailable", "used_by": ["REQ-1"]}]
        self.assertTrue(any("SRC-1" in issue for issue in release_issues(state)))

    def test_failed_required_check_blocks_release_despite_other_passed_check(self) -> None:
        state = new_state("Example", "2.0.0-alpha.1")
        state["stage"] = "handover_launch"
        state["result_status"] = "ready_for_release"
        state["requirements"]["active"] = [{"id": "REQ-1", "text": "Works", "required": True}]
        unit_check = passed_check("CHK-unit", "REQ-1", "src/a.py")
        unit_check["required"] = False
        e2e_check = passed_check("CHK-e2e", "REQ-1", "src/a.py")
        e2e_check["status"] = "failed"
        e2e_check["snapshot_fingerprint"] = None
        e2e_check["executed_at"] = None
        e2e_check["evidence_refs"] = []
        state["checks"]["current"] = [unit_check, e2e_check]
        issues = release_issues(state)
        self.assertTrue(any("CHK-e2e" in issue and "failed" in issue for issue in issues))

    def test_recorded_check_releases_exact_snapshot_then_detects_change(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            artifact = root / "product.txt"
            evidence = root / ".harness/evidence/result.txt"
            init_project(root, "Example", "2.0.0-alpha.1")
            artifact.write_text("working", encoding="utf-8")
            evidence.write_text("test passed", encoding="utf-8")
            state = load_state(root)
            state["requirements"]["active"] = [
                {"id": "REQ-1", "text": "Product works", "required": True}
            ]
            state["stage"] = "verification"
            state["result_status"] = "ready_for_release"
            state = apply_candidate(root, state, 0, "test")
            check = passed_check("CHK-1", "REQ-1", "product.txt")
            check["snapshot_fingerprint"] = snapshot_fingerprint(root, ["product.txt"])

            record_check(root, check, state["revision"], "test")

            self.assertEqual(release_issues(load_state(root), root), [])
            artifact.write_text("changed after test", encoding="utf-8")
            self.assertTrue(any("stale" in issue for issue in release_issues(load_state(root), root)))


if __name__ == "__main__":
    unittest.main()
