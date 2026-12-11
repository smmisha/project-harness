"""Regression tests for console output, evidence references, and abandoned locks."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.harness import (
    apply_candidate,
    init_project,
    load_state,
    record_check,
    release_issues,
    snapshot_fingerprint,
    ValidationError,
)


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "harness.py"


def run_helper(*arguments: str, encoding: str = "utf-8") -> subprocess.CompletedProcess:
    environment = dict(os.environ)
    environment.pop("PYTHONUTF8", None)
    environment["PYTHONIOENCODING"] = encoding
    return subprocess.run(
        [sys.executable, str(HELPER), *arguments],
        capture_output=True,
        env=environment,
        timeout=60,
        check=False,
    )


def passed_check(path: str, evidence: list[str]) -> dict:
    return {
        "id": "CHK-1",
        "status": "passed",
        "required": True,
        "requirement_ids": ["REQ-1"],
        "task_ids": [],
        "method": "unit tests",
        "subject": "product",
        "input_paths": [path],
        "snapshot_fingerprint": None,
        "environment": {},
        "executed_at": "2026-12-11T10:00:00Z",
        "evidence_refs": evidence,
        "invalidated_by": [],
    }


def release_ready_project(root: Path) -> dict:
    init_project(root, "Example", "2.0.7")
    (root / "product.txt").write_text("working", encoding="utf-8")
    state = load_state(root)
    state["requirements"]["active"] = [{"id": "REQ-1", "text": "Product works", "required": True}]
    state["stage"] = "verification"
    state["result_status"] = "ready_for_release"
    return apply_candidate(root, state, 0, "test")


def leave_lock_from_exited_process(root: Path) -> dict:
    """Acquire the lock in a child process that exits without releasing it."""
    code = (
        "import importlib.util, sys\n"
        "from pathlib import Path\n"
        "spec = importlib.util.spec_from_file_location('ph_helper', sys.argv[1])\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "module.acquire_lock(Path(sys.argv[2]), 'crashed-writer')\n"
    )
    subprocess.run([sys.executable, "-c", code, str(HELPER), str(root)], check=True, timeout=60)
    return json.loads((root / ".harness" / ".lock").read_text(encoding="utf-8"))


class ConsoleOutputTests(unittest.TestCase):
    def test_apply_and_status_survive_a_legacy_console_encoding(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.7")
            candidate = load_state(root)
            candidate["next_action"] = "Check → done ✓"
            candidate_path = root / "candidate.json"
            candidate_path.write_text(json.dumps(candidate, ensure_ascii=False), encoding="utf-8")

            applied = run_helper(
                "apply", "--root", str(root), "--candidate", str(candidate_path),
                "--expected-revision", "0", "--actor", "test", encoding="cp1251",
            )
            self.assertEqual(applied.returncode, 0, applied.stderr.decode("utf-8", "replace"))
            self.assertEqual(json.loads(applied.stdout.decode("ascii"))["revision"], 1)
            self.assertEqual(load_state(root)["revision"], 1)

            status = run_helper("status", "--root", str(root), encoding="cp1251")
            self.assertEqual(status.returncode, 0, status.stderr.decode("utf-8", "replace"))
            self.assertEqual(
                json.loads(status.stdout.decode("ascii"))["next_action"], "Check → done ✓"
            )

    def test_state_files_keep_utf8_text(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.7")
            candidate = load_state(root)
            candidate["next_action"] = "Check → done"
            apply_candidate(root, candidate, 0, "test")
            raw = (root / ".harness" / "state.json").read_bytes()
            self.assertIn("Check → done".encode("utf-8"), raw)
            self.assertNotIn(b"\\u2192", raw)

    def test_error_messages_are_ascii_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.7")
            candidate = load_state(root)
            candidate["stage"] = "этап →"
            candidate_path = root / "candidate.json"
            candidate_path.write_text(json.dumps(candidate, ensure_ascii=False), encoding="utf-8")
            result = run_helper(
                "apply", "--root", str(root), "--candidate", str(candidate_path),
                "--expected-revision", "0", encoding="cp1251",
            )
            self.assertEqual(result.returncode, 1)
            issues = json.loads(result.stderr.decode("ascii"))["issues"]
            self.assertTrue(any("этап →" in issue for issue in issues))


class EvidenceReferenceTests(unittest.TestCase):
    def test_record_check_rejects_missing_evidence_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            state = release_ready_project(root)
            check = passed_check("product.txt", [".harness/evidence/never-written.log"])
            check["snapshot_fingerprint"] = snapshot_fingerprint(root, ["product.txt"])
            events_before = (root / ".harness" / "events.jsonl").read_bytes()

            with self.assertRaises(ValidationError) as caught:
                record_check(root, check, state["revision"], "test")

            self.assertTrue(any("never-written.log" in issue for issue in caught.exception.issues))
            self.assertEqual(load_state(root)["revision"], state["revision"])
            self.assertFalse((root / ".harness/history" / f"state-rev-{state['revision']:08d}.json").exists())
            self.assertEqual((root / ".harness" / "events.jsonl").read_bytes(), events_before)

    def test_record_check_rejects_absolute_escaping_and_unrepresentable_evidence(self) -> None:
        for kind in ("absolute", "escaping", "directory", "pytest-node", "scheme", "nul"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir) / "project"
                root.mkdir()
                state = release_ready_project(root)
                (Path(temp_dir) / "outside-evidence.log").write_text("outside", encoding="utf-8")
                reference = {
                    "absolute": str(root / "product.txt"),
                    "escaping": "../outside-evidence.log",
                    "directory": ".harness/evidence",
                    "pytest-node": "tests/test_x.py::test_y",
                    "scheme": "ci:run/42",
                    "nul": "evidence\x00.log",
                }[kind]
                check = passed_check("product.txt", [reference])
                check["snapshot_fingerprint"] = snapshot_fingerprint(root, ["product.txt"])
                with self.assertRaises(ValidationError) as caught:
                    record_check(root, check, state["revision"], "test")
                self.assertTrue(any("CHK-1 evidence reference" in issue for issue in caught.exception.issues))
                self.assertEqual(load_state(root)["revision"], state["revision"])

    def test_release_check_reports_unrepresentable_evidence_as_an_issue(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            state = release_ready_project(root)
            check = passed_check("product.txt", ["tests/test_x.py::test_y"])
            check["snapshot_fingerprint"] = snapshot_fingerprint(root, ["product.txt"])
            state["checks"]["current"] = [check]
            apply_candidate(root, state, state["revision"], "test")
            result = run_helper("release-check", "--root", str(root))
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertTrue(any("test_x.py::test_y" in issue for issue in json.loads(result.stderr)["issues"]))

    def test_record_check_accepts_anchor_url_and_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            state = release_ready_project(root)
            (root / "REPORT.md").write_text("# Report\n", encoding="utf-8")
            (root / ".harness/evidence/result.txt").write_text("ok", encoding="utf-8")
            check = passed_check(
                "product.txt",
                ["REPORT.md#4.1", ".harness/evidence/result.txt", "https://example.invalid/run/1"],
            )
            check["snapshot_fingerprint"] = snapshot_fingerprint(root, ["product.txt"])

            updated = record_check(root, check, state["revision"], "test")

            self.assertEqual(updated["revision"], state["revision"] + 1)
            self.assertEqual(release_issues(load_state(root), root), [])

    def test_non_passed_check_keeps_unverified_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            state = release_ready_project(root)
            check = passed_check("product.txt", ["logs/planned-run.log"])
            check["status"] = "planned"
            check["required"] = False
            updated = record_check(root, check, state["revision"], "test")
            self.assertEqual(updated["revision"], state["revision"] + 1)

    def test_release_check_reports_missing_evidence_only_with_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            release_ready_project(root)
            (root / ".harness/evidence/result.txt").write_text("ok", encoding="utf-8")
            check = passed_check("product.txt", [".harness/evidence/result.txt"])
            check["snapshot_fingerprint"] = snapshot_fingerprint(root, ["product.txt"])
            state = record_check(root, check, 1, "test")
            (root / ".harness/evidence/result.txt").unlink()

            self.assertEqual(release_issues(state), [])
            issues = release_issues(state, root)
            self.assertTrue(any("CHK-1" in issue and "result.txt" in issue for issue in issues))
            self.assertIn("active requirement lacks a current passed check: REQ-1", issues)

            result = run_helper("release-check", "--root", str(root))
            self.assertEqual(result.returncode, 1)
            self.assertTrue(any("result.txt" in issue for issue in json.loads(result.stderr)["issues"]))

    def test_validate_does_not_check_evidence_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            state = release_ready_project(root)
            check = passed_check("product.txt", ["missing.log"])
            check["snapshot_fingerprint"] = "b" * 64
            state["checks"]["current"] = [check]
            apply_candidate(root, state, state["revision"], "test")
            self.assertEqual(run_helper("validate", "--root", str(root)).returncode, 0)


class AbandonedLockTests(unittest.TestCase):
    def test_lock_status_reports_owner_liveness(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.7")
            lock = leave_lock_from_exited_process(root)
            result = run_helper("lock-status", "--root", str(root))
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["status"], "present")
            self.assertEqual(payload["lock"]["nonce"], lock["nonce"])
            self.assertTrue(payload["same_host"])
            self.assertIs(payload["owner_alive"], False)
            self.assertIs(payload["abandoned"], True)
            self.assertIsInstance(payload["age_seconds"], (int, float))

    def test_apply_names_the_recovery_commands(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.7")
            leave_lock_from_exited_process(root)
            candidate_path = root / "candidate.json"
            candidate_path.write_text(json.dumps(load_state(root)), encoding="utf-8")
            result = run_helper(
                "apply", "--root", str(root), "--candidate", str(candidate_path), "--expected-revision", "0"
            )
            self.assertEqual(result.returncode, 2)
            message = json.loads(result.stderr)["message"]
            self.assertIn("state lock already exists", message)
            self.assertIn("lock-status", message)
            self.assertIn("clear-lock", message)
            self.assertTrue((root / ".harness/.lock").exists())

    def test_clear_lock_removes_abandoned_lock_and_records_event(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.7")
            lock = leave_lock_from_exited_process(root)

            wrong = run_helper("clear-lock", "--root", str(root), "--nonce", "0" * 32)
            self.assertEqual(wrong.returncode, 2)
            self.assertTrue((root / ".harness/.lock").exists())

            result = run_helper("clear-lock", "--root", str(root), "--nonce", lock["nonce"], "--actor", "test")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((root / ".harness/.lock").exists())
            events = [
                json.loads(line)
                for line in (root / ".harness/events.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(events[-1]["kind"], "lock_cleared")
            self.assertIn(lock["nonce"], events[-1]["references"])

            candidate_path = root / "candidate.json"
            candidate_path.write_text(json.dumps(load_state(root)), encoding="utf-8")
            applied = run_helper(
                "apply", "--root", str(root), "--candidate", str(candidate_path), "--expected-revision", "0"
            )
            self.assertEqual(applied.returncode, 0, applied.stderr)

    def test_clear_lock_refuses_live_owner_unless_forced_with_exact_nonce(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.7")
            lock_path = root / ".harness/.lock"
            lock = leave_lock_from_exited_process(root)
            lock.update(owner="running-writer", pid=os.getpid(), nonce="f" * 32)
            lock_path.write_text(json.dumps(lock), encoding="utf-8")

            status = json.loads(run_helper("lock-status", "--root", str(root)).stdout)
            self.assertIs(status["owner_alive"], True)
            self.assertIs(status["abandoned"], False)
            refused = run_helper("clear-lock", "--root", str(root), "--nonce", lock["nonce"])
            self.assertEqual(refused.returncode, 2)
            self.assertTrue(lock_path.exists())

            wrong = run_helper("clear-lock", "--root", str(root), "--nonce", "e" * 32, "--force")
            self.assertEqual(wrong.returncode, 2)
            self.assertTrue(lock_path.exists())

            forced = run_helper("clear-lock", "--root", str(root), "--nonce", lock["nonce"], "--force")
            self.assertEqual(forced.returncode, 0, forced.stderr)
            self.assertFalse(lock_path.exists())
            last = json.loads((root / ".harness/events.jsonl").read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual((last["kind"], last["previous_status"]), ("lock_cleared", "forced"))
            self.assertEqual(last["references"], [lock["nonce"]])

    def test_lock_records_its_process_table(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.8")
            lock = leave_lock_from_exited_process(root)
            self.assertIsInstance(lock.get("process_table"), str)
            self.assertTrue(lock["process_table"])
            status = json.loads(run_helper("lock-status", "--root", str(root)).stdout)
            self.assertIs(status["same_process_table"], True)
            self.assertEqual(status["local_process_table"], lock["process_table"])

    def test_dead_pid_in_another_or_unknown_process_table_is_not_abandoned(self) -> None:
        # WSL and Windows report the same host name but keep separate process
        # tables: a pid missing here says nothing about a process over there.
        for variant in ("foreign", "missing", "not-a-string"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                init_project(root, "Example", "2.0.8")
                lock = leave_lock_from_exited_process(root)
                if variant == "foreign":
                    lock["process_table"] = "linux:pid:[1]" if os.name == "nt" else "windows"
                elif variant == "missing":
                    lock.pop("process_table", None)
                else:
                    lock["process_table"] = 7
                lock_path = root / ".harness/.lock"
                lock_path.write_text(json.dumps(lock), encoding="utf-8")

                status = json.loads(run_helper("lock-status", "--root", str(root)).stdout)
                self.assertIs(status["same_host"], True)
                self.assertIsNone(status["owner_alive"])
                self.assertIs(status["abandoned"], False)
                self.assertIsNot(status.get("same_process_table"), True)

                refused = run_helper("clear-lock", "--root", str(root), "--nonce", lock["nonce"])
                self.assertEqual(refused.returncode, 2)
                self.assertIn("process table", json.loads(refused.stderr)["message"])
                self.assertTrue(lock_path.exists())

    def test_lock_from_another_host_is_not_abandoned(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.7")
            lock = {
                "owner": "remote-writer",
                "pid": 999999,
                "host": "another-host.invalid",
                "created_at": "2026-12-11T10:00:00Z",
                "nonce": "d" * 32,
            }
            (root / ".harness/.lock").write_text(json.dumps(lock), encoding="utf-8")
            status = json.loads(run_helper("lock-status", "--root", str(root)).stdout)
            self.assertIs(status["same_host"], False)
            self.assertIsNone(status["owner_alive"])
            self.assertIs(status["abandoned"], False)
            self.assertEqual(run_helper("clear-lock", "--root", str(root), "--nonce", lock["nonce"]).returncode, 2)

    def test_unreadable_lock_needs_force_with_content_hash(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.7")
            lock_path = root / ".harness/.lock"
            lock_path.write_text('{"owner": "cut', encoding="utf-8")
            status = json.loads(run_helper("lock-status", "--root", str(root)).stdout)
            self.assertEqual(status["status"], "present")
            self.assertIs(status["readable"], False)
            self.assertIs(status["abandoned"], False)
            digest = status["content_sha256"]
            self.assertEqual(run_helper("clear-lock", "--root", str(root), "--nonce", digest).returncode, 2)
            forced = run_helper("clear-lock", "--root", str(root), "--nonce", digest, "--force")
            self.assertEqual(forced.returncode, 0, forced.stderr)
            self.assertFalse(lock_path.exists())

    def test_lock_with_unusable_pid_or_host_is_not_abandoned(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.7")
            host = __import__("socket").gethostname()
            for lock in (
                {"owner": "w", "pid": 2 ** 40, "host": host, "created_at": "2026-12-11T10:00:00Z", "nonce": "c" * 32},
                {"owner": "w", "pid": 2 ** 32 + os.getpid(), "host": host, "created_at": "x", "nonce": "c" * 32},
                {"owner": "w", "pid": 999999, "created_at": "2026-12-11T10:00:00Z", "nonce": "c" * 32},
            ):
                with self.subTest(lock=lock):
                    (root / ".harness/.lock").write_text(json.dumps(lock), encoding="utf-8")
                    result = run_helper("lock-status", "--root", str(root))
                    self.assertEqual(result.returncode, 0, result.stderr)
                    status = json.loads(result.stdout)
                    self.assertIsNone(status["owner_alive"])
                    self.assertIs(status["abandoned"], False)
                    refused = run_helper("clear-lock", "--root", str(root), "--nonce", "c" * 32)
                    self.assertEqual(refused.returncode, 2)
                    self.assertNotIn("another host", json.loads(refused.stderr)["message"])

    def test_clear_lock_without_lock_fails_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.7")
            events_before = (root / ".harness/events.jsonl").read_bytes()
            result = run_helper("clear-lock", "--root", str(root), "--nonce", "c" * 32, "--force")
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stderr)["status"], "error")
            self.assertEqual((root / ".harness/events.jsonl").read_bytes(), events_before)

    def test_recover_and_status_leave_the_lock_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            init_project(root, "Example", "2.0.7")
            leave_lock_from_exited_process(root)
            for command in ("recover", "status", "lock-status"):
                self.assertEqual(run_helper(command, "--root", str(root)).returncode, 0)
            self.assertTrue((root / ".harness/.lock").exists())


if __name__ == "__main__":
    unittest.main()
