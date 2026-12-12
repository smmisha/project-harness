"""Observations, questions and amendments (brief scenarios 22-32)."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from scripts import harness as H
try:
    from tests.loop_support import LoopProject, tree
except ImportError:  # the public repository runs the tests folder as top level
    from loop_support import LoopProject, tree


def ci(owner_go: bool = False) -> dict:
    return {"id": "ci", "kind": "observe", "owner_go": owner_go}


class ObservationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.p = LoopProject(self)

    def test_22_cmd_and_observe(self) -> None:
        p = self.p
        p.arm([p.check("unit"), ci()])
        self.assertEqual(p.verdict(p.tick()), ("waiting", None))
        self.assertEqual(p.verdict(p.tick()), ("waiting", None))
        self.assertEqual(p.starts("unit"), 1)
        self.assertEqual(p.doc()["iterations_used"], 1)
        self.assertEqual(p.verdict(p.observe("ci", "pending")), ("waiting", None))
        report = p.observe("ci", "failed")
        self.assertEqual(p.verdict(report), ("continue", "failing"))
        self.assertEqual(report["evidence"]["level"], "includes_reported")
        p.tick()
        self.assertEqual(p.doc()["iterations_used"], 2)
        self.assertEqual(p.starts("unit"), 2)
        report = p.observe("ci", "passed")
        self.assertEqual(p.verdict(report), ("done", None))
        self.assertEqual(report["evidence"], {"level": "includes_reported", "reported_by": ["ci"]})

    def test_22b_ignore_pattern_that_matches_nothing_while_waiting(self) -> None:
        p = self.p
        p.arm([p.check("unit"), ci()])
        p.tick()
        p.amend(ignore=["nothing-*.tmp"])
        self.assertEqual(p.verdict(p.tick()), ("waiting", None))
        self.assertEqual(p.starts("unit"), 1)
        self.assertEqual(p.doc()["iterations_used"], 1)

    def test_22c_ignore_pattern_during_pending(self) -> None:
        p = self.p
        checks = [p.check("a", timeout=5), p.check("b", timeout=5)]
        p.arm(checks, budget={"tick_budget_s": 5})
        p.tick()
        p.amend(ignore=["nothing-*.tmp"])
        self.assertEqual(p.verdict(p.tick()), ("done", None))
        self.assertEqual((p.starts("a"), p.starts("b")), (1, 1))
        self.assertEqual(p.doc()["iterations_used"], 1)

    def test_23_wait_window(self) -> None:
        p = self.p
        p.arm([p.check("unit"), ci()], budget={"max_wait_min": 30, "minutes": 20})
        report = p.tick()
        self.assertEqual(p.verdict(report), ("waiting", None))
        self.assertIn("Wait for ci", report["next"])
        self.assertIn(H._loop_iso(p.clock.now + timedelta(minutes=30)), report["next"])
        p.clock.advance(minutes=31)
        self.assertEqual(p.verdict(p.tick()), ("stalled", "wait_timeout"))
        p.amend(answer="keep waiting")
        report = p.tick()  # the loop deadline has passed too
        self.assertEqual(p.verdict(report), ("waiting", None))
        self.assertEqual(p.starts("unit"), 1)
        p.clock.advance(minutes=29)
        self.assertEqual(p.verdict(p.tick()), ("waiting", None))

    def test_23d_time_that_passes_while_the_checks_run(self) -> None:
        # The verdict is judged by the clock after the checks, the start of an iteration by the clock before them.
        real = H._loop_execute
        for minutes, fail, expected in (
            (70, True, ("budget_exhausted", "deadline")), (70, False, ("waiting", None)), (5, True, ("continue", "failing")),
        ):
            with self.subTest(minutes=minutes, fail=fail):
                p = LoopProject(self)
                if fail:
                    p.result("unit", "fail")
                p.arm([p.check("unit"), ci()], budget={"minutes": 60, "max_wait_min": 30})

                def slow(paths, check, record):
                    result = real(paths, check, record)
                    p.clock.advance(minutes=minutes)
                    return result

                with mock.patch.object(H, "_loop_execute", slow):
                    report = p.tick()
                self.assertEqual(p.verdict(report), expected)
                doc = p.doc()
                self.assertFalse(doc["iterations"][-1]["final"])
                self.assertEqual(doc["verdict"]["at"], H._loop_iso(p.clock.now))
                self.assertIn(f"left={max(0, 60 - minutes)}m", report["verdict_line"])
                if expected[0] == "waiting":  # the wait window starts when waiting starts
                    self.assertIn(H._loop_iso(p.clock.now + timedelta(minutes=30)), report["next"])
                    p.clock.advance(minutes=29)
                    self.assertEqual(p.verdict(p.tick()), ("waiting", None))

    def test_23e_clock_after_a_check_that_changed_a_watched_file(self) -> None:
        p = self.p
        p.control("unit", write={"app.txt": "changed"})
        p.arm(budget={"minutes": 60})
        real = H._loop_execute

        def slow(paths, check, record):
            result = real(paths, check, record)
            p.clock.advance(minutes=70)
            return result

        with mock.patch.object(H, "_loop_execute", slow):
            report = p.tick()
        self.assertEqual(p.verdict(report), ("continue", "watch_unstable"))
        self.assertEqual(p.doc()["verdict"]["at"], H._loop_iso(p.clock.now))
        self.assertIn("left=0m", report["verdict_line"])

    def test_23b_observe_after_the_window(self) -> None:
        p = self.p
        p.arm([p.check("unit"), ci()])
        p.tick()
        p.clock.advance(minutes=31)
        self.assertEqual(p.verdict(p.observe("ci", "passed")), ("stalled", "wait_timeout"))
        self.assertEqual(p.doc()["iterations"][-1]["obs"], {})
        self.assertEqual(p.doc()["status"], "stalled")

    def test_23c_question_wins_over_an_expired_window(self) -> None:
        p = self.p
        p.arm([p.check("unit"), ci()])
        p.tick()
        p.ask("Is CI down?")
        p.clock.advance(minutes=31)
        self.assertEqual(p.verdict(p.observe("ci", "passed")), ("blocked_owner", "question"))
        doc = p.doc()
        self.assertEqual(doc["iterations"][-1]["obs"], {})
        self.assertEqual(doc["status"], "active")

    def test_24_waiting_across_the_deadline(self) -> None:
        for status, expected in (("passed", ("done", None)), ("failed", ("budget_exhausted", "deadline"))):
            for order in ("tick_first", "observe_first"):
                with self.subTest(status=status, order=order):
                    p = LoopProject(self)
                    p.arm([p.check("unit"), ci()], budget={"minutes": 10})
                    p.tick()
                    p.clock.advance(minutes=11)
                    if order == "tick_first":
                        self.assertEqual(p.verdict(p.tick()), ("waiting", None))
                    self.assertEqual(p.verdict(p.observe("ci", status)), expected)
                    self.assertEqual(p.verdict(p.tick()), expected)
                    self.assertEqual(p.starts("unit"), 1)

    def test_25_owner_go(self) -> None:
        p = self.p
        p.arm([p.check("unit"), ci(owner_go=True)])
        self.assertEqual(p.verdict(p.tick()), ("blocked_owner", "owner_go"))
        with self.assertRaises(H.HarnessError):
            p.observe("ci", "passed")
        report = p.observe("ci", "passed", owner_said="yes, run the desktop test")
        self.assertEqual(p.verdict(report), ("done", None))

    def test_26_observe_refusals(self) -> None:
        p = self.p
        (p.root / "sub").mkdir()
        p.arm([p.check("a", timeout=5), p.check("b", timeout=5), ci()], budget={"tick_budget_s": 5})

        def refused(check: str = "ci", **kw) -> str:
            before = p.doc()
            with self.assertRaises(H.HarnessError) as caught:
                p.observe(check, "passed", **kw)
            self.assertEqual(p.doc(), before)
            return str(caught.exception)

        p.tick()  # unfinished iteration
        self.assertIn("tick", refused())
        p.tick()
        p.edit()
        refused()  # edited since the iteration
        p.tick()
        p.tick()
        for evidence in ("../outside.txt", "missing.txt", "sub"):
            refused(evidence=evidence)
        refused("unit-x")
        doc = p.doc()
        doc["contract"]["goal"] = "something else"
        p.save(doc)
        report = p.observe("ci", "passed")
        self.assertEqual(p.verdict(report), ("blocked_owner", "contract_changed"))
        self.assertEqual(p.doc(), doc)

    def test_26b_observe_after_a_final_verdict(self) -> None:
        p = self.p
        p.arm([p.check("unit"), ci()])
        p.tick()
        p.observe("ci", "passed")
        before = p.doc()
        with self.assertRaises(H.HarnessError):
            p.observe("ci", "failed")
        self.assertEqual(p.doc(), before)

    def test_27_protected_files(self) -> None:
        p = self.p
        (p.root / "tests").mkdir()
        (p.root / "tests" / "test_a.py").write_text("a", encoding="utf-8")
        script = p.support / "outside_watch.py"
        (p.root / "run.py").write_text("print(1)", encoding="utf-8")
        check = p.check("unit")
        check["argv"] = check["argv"] + ["run.py"]
        p.arm([check, ci()], protect=["tests"], ignore=["test_*.py", "run.py"], watch=["app.txt"])
        self.assertEqual(p.doc()["contract"]["protected"].keys() >= {"tests/test_a.py", "run.py"}, True)
        p.tick()
        (p.root / "tests" / "test_a.py").write_text("weakened", encoding="utf-8")
        starts = p.starts()
        for report in (p.tick(), p.status(), p.observe("ci", "passed")):
            self.assertEqual(p.verdict(report), ("blocked_owner", "protected_changed"))
            self.assertIn("tests/test_a.py", report["paths"])
        self.assertEqual(p.starts(), starts)
        self.assertEqual(p.doc()["iterations_used"], 1)
        (p.root / "tests" / "test_a.py").write_text("a", encoding="utf-8")
        self.assertEqual(p.verdict(p.tick()), ("waiting", None))
        # Nothing failed and the snapshot is the same again: the finished iteration still holds.
        self.assertEqual((p.starts(), p.doc()["iterations_used"]), (starts, 1))
        (p.root / "run.py").write_text("print(2)", encoding="utf-8")
        self.assertEqual(p.verdict(p.tick()), ("blocked_owner", "protected_changed"))
        p.amend(accept_protected=True)
        report = p.tick()
        self.assertEqual(p.verdict(report), ("waiting", None))
        (p.root / "run.py").write_text("print(1)", encoding="utf-8")
        self.assertEqual(p.verdict(p.tick()), ("blocked_owner", "protected_changed"))
        self.assertEqual(p.verdict(p.observe("ci", "passed")), ("blocked_owner", "protected_changed"))
        (p.root / "run.py").write_text("print(2)", encoding="utf-8")
        (p.root / "tests" / "conftest.py").write_text("skip all", encoding="utf-8")
        report = p.tick()
        self.assertEqual(report["flags"].get("protect_added"), ["tests/conftest.py"])
        self.assertNotEqual(report["reason"], "protected_changed")

    def test_27b_restored_file_after_a_failed_iteration(self) -> None:
        p = self.p
        (p.root / "spec.txt").write_text("a", encoding="utf-8")
        p.result("unit", "fail")
        p.arm(protect=["spec.txt"])
        self.assertEqual(p.verdict(p.tick()), ("continue", "failing"))
        (p.root / "spec.txt").write_text("weak", encoding="utf-8")
        self.assertEqual(p.verdict(p.tick()), ("blocked_owner", "protected_changed"))
        self.assertEqual(p.starts(), 1)
        (p.root / "spec.txt").write_text("a", encoding="utf-8")
        self.assertEqual(p.verdict(p.tick()), ("continue", "failing"))
        self.assertEqual((p.starts(), p.doc()["iterations_used"]), (2, 2))

    def test_28_contract_edited_by_hand(self) -> None:
        p = self.p
        p.arm()
        doc = p.doc()
        doc["contract"]["checks"][0]["argv"][-1] = "elsewhere"
        p.save(doc)
        self.assertEqual(p.verdict(p.tick()), ("blocked_owner", "contract_changed"))
        self.assertEqual(p.starts(), 0)
        with self.assertRaises(H.HarnessError):
            p.amend(add_iterations=1)
        p.arm(replace=True, owner_said="arm the new contract")
        self.assertEqual(p.verdict(p.tick()), ("done", None))
        self.assertEqual(p.starts(), 1)

    def test_29_project_copied_elsewhere(self) -> None:
        import shutil

        p = self.p
        p.arm()
        copy = p.base / "copy"
        shutil.copytree(p.root, copy)
        before = tree(copy / ".harness" / "loop")
        report = H.loop_tick(copy, "primary")
        self.assertEqual(p.verdict(report), ("blocked_owner", "foreign_contract"))
        self.assertEqual(tree(copy / ".harness" / "loop"), before)
        self.assertEqual(p.starts(), 0)
        with mock.patch.object(H, "process_table_id", return_value="linux:pid:[999]"):
            self.assertEqual(p.verdict(p.tick()), ("done", None))

    def test_30_question(self) -> None:
        p = self.p
        p.arm([p.check("unit"), ci()])
        p.tick()
        report = p.ask("Which database?")
        self.assertEqual(p.verdict(report), ("blocked_owner", "question"))
        self.assertIn("Which database?", report["next"])
        p.edit()
        starts = p.starts()
        self.assertEqual(p.verdict(p.tick()), ("blocked_owner", "question"))
        self.assertEqual(p.verdict(p.observe("ci", "passed")), ("blocked_owner", "question"))
        self.assertEqual(p.verdict(p.status()), ("blocked_owner", "question"))
        self.assertEqual(p.starts(), starts)
        p.amend(answer="PostgreSQL")
        self.assertEqual(p.verdict(p.tick()), ("waiting", None))
        log = (p.root / ".harness" / "loop" / "log.jsonl").read_text(encoding="utf-8")
        self.assertIn("Which database?", log)
        self.assertIn("PostgreSQL", log)


class AmendTests(unittest.TestCase):
    def test_31_add_iterations_after_iteration_budget(self) -> None:
        p = LoopProject(self)
        p.result("unit", "fail")
        p.arm(budget={"max_iterations": 1})
        self.assertEqual(p.verdict(p.tick()), ("budget_exhausted", "iterations"))
        armed = p.doc()["armed_sha256"][:8]
        contract_hash = p.doc()["contract_sha256"]
        report = p.amend(add_iterations=1)
        self.assertEqual(p.verdict(report), ("continue", "amended"))
        self.assertIn("amends=1", report["verdict_line"])
        self.assertIn(f"armed={armed}", report["verdict_line"])
        self.assertNotEqual(p.doc()["contract_sha256"], contract_hash)
        p.edit()
        self.assertEqual(p.verdict(p.tick()), ("budget_exhausted", "iterations"))

    def test_31b_deadline_needs_until(self) -> None:
        p = LoopProject(self)
        p.result("unit", "fail")
        p.arm(budget={"minutes": 10})
        p.clock.advance(minutes=11)
        self.assertEqual(p.verdict(p.tick()), ("budget_exhausted", "deadline"))
        with self.assertRaises(H.HarnessError) as caught:
            p.amend(add_iterations=2)
        self.assertIn("--until", str(caught.exception))
        self.assertIn("ask the owner", str(caught.exception))
        for bad in ("2020-01-01T00:00:00+00:00", "3001-06-01T00:00:00+00:00", "soon"):
            with self.subTest(until=bad), self.assertRaises(H.HarnessError) as caught:
                p.amend(until=bad)
            self.assertIn("ask the owner", str(caught.exception))
        until = (p.clock.now + timedelta(minutes=30)).isoformat()
        p.amend(until=until)
        p.edit()
        self.assertEqual(p.verdict(p.tick()), ("continue", "failing"))
        p.clock.advance(minutes=31)
        p.edit()
        report = p.tick()  # a new final evaluation after the new deadline
        self.assertEqual(p.verdict(report), ("budget_exhausted", "deadline"))
        self.assertEqual(p.doc()["iterations_used"], 3)

    def test_31c_final_iteration_waiting_for_an_observation(self) -> None:
        p = LoopProject(self)
        p.arm([p.check("unit"), ci()], budget={"minutes": 10})
        p.clock.advance(minutes=11)
        self.assertEqual(p.verdict(p.tick()), ("waiting", None))
        self.assertTrue(p.doc()["iterations"][-1]["final"])
        p.amend(until=(p.clock.now + timedelta(minutes=30)).isoformat())
        self.assertEqual(p.verdict(p.observe("ci", "failed")), ("continue", "failing"))

    def test_31d_wait_timeout_on_the_last_iteration(self) -> None:
        p = LoopProject(self)
        p.arm([p.check("unit"), ci()], budget={"max_iterations": 1})
        p.tick()
        p.clock.advance(minutes=31)
        self.assertEqual(p.verdict(p.tick()), ("stalled", "wait_timeout"))
        p.amend(answer="wait more")
        self.assertEqual(p.verdict(p.tick()), ("waiting", None))
        self.assertEqual(p.starts("unit"), 1)
        self.assertEqual(p.verdict(p.observe("ci", "failed")), ("budget_exhausted", "iterations"))

    def test_31e_done_and_stopped_cannot_be_amended(self) -> None:
        p = LoopProject(self)
        p.arm()
        p.tick()
        with self.assertRaises(H.HarnessError):
            p.amend(add_iterations=1)
        q = LoopProject(self)
        q.arm()
        q.stop()
        with self.assertRaises(H.HarnessError):
            q.amend(add_iterations=1)

    def test_32_time_formats(self) -> None:
        now = datetime(2026, 12, 11, 22, 0, tzinfo=timezone.utc)
        local = now.astimezone()
        one_hour = (local + timedelta(hours=1)).strftime("%H:%M")
        moment = H._loop_parse_until(one_hour, now)
        self.assertEqual(moment, now + timedelta(hours=1))
        earlier = (local - timedelta(hours=1)).strftime("%H:%M")
        self.assertEqual(H._loop_parse_until(earlier, now), now + timedelta(hours=23))
        self.assertEqual(H._loop_parse_until("2026-12-12T07:00:00+02:00", now), datetime(2026, 12, 12, 5, 0, tzinfo=timezone.utc))
        for offset in ("+0200", "+02:00"):
            self.assertEqual(H._loop_parse_until("2026-12-12T07:00:00" + offset, now), datetime(2026, 12, 12, 5, 0, tzinfo=timezone.utc))
        for bad in ("2026-12-12T07:00:00", "2026-12-10T07:00:00+02:00", "25:00", "soon"):
            with self.assertRaises(H.HarnessError):
                H._loop_parse_until(bad, now)
        p = LoopProject(self)
        with self.assertRaises(H.HarnessError):
            p.arm(budget={"until": "2020-01-01T00:00:00+00:00"})
        with self.assertRaises(H.HarnessError):
            p.arm(budget={"until": "10:00", "minutes": 5})
        report = p.arm(budget={"until": (p.clock.now + timedelta(hours=2)).isoformat()})
        self.assertTrue(report["budget"]["deadline_utc"].endswith("Z"))
        self.assertIn("deadline_local", report["budget"])


if __name__ == "__main__":
    unittest.main()
