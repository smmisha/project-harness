"""Loop iterations, budget and verdicts (brief scenarios 1-11, 37)."""

from __future__ import annotations

import json
import unittest
from datetime import timedelta
from unittest import mock

from scripts import harness as H
try:
    from tests.loop_support import Abort, LoopProject, abort_after_write
except ImportError:  # the public repository runs the tests folder as top level
    from loop_support import Abort, LoopProject, abort_after_write


class IterationAndBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.p = LoopProject(self)

    def test_01_fail_fix_done_then_change_after_done(self) -> None:
        p = self.p
        p.result("unit", "fail")
        p.arm()
        self.assertEqual(p.verdict(p.tick()), ("continue", "failing"))
        p.result("unit", "pass")
        report = p.tick()
        self.assertEqual(p.verdict(report), ("done", None))
        self.assertIn("verdict=done", report["verdict_line"])
        self.assertEqual(p.starts("unit"), 2)
        self.assertEqual(p.verdict(p.tick()), ("done", None))
        self.assertEqual(p.starts("unit"), 2)
        p.edit("after done")
        for report in (p.tick(), p.status(), p.stop()):
            self.assertEqual(p.verdict(report), ("blocked_owner", "changed_after_done"))
            self.assertNotIn("End this turn", report["next"])
        self.assertEqual(p.starts("unit"), 2)
        self.assertEqual(p.doc()["status"], "done")

    def test_02_iteration_budget(self) -> None:
        p = self.p
        p.result("unit", "fail")
        p.arm(budget={"max_iterations": 2})
        self.assertEqual(p.verdict(p.tick()), ("continue", "failing"))
        p.edit()
        self.assertEqual(p.verdict(p.tick()), ("budget_exhausted", "iterations"))
        p.edit()
        self.assertEqual(p.verdict(p.tick()), ("budget_exhausted", "iterations"))
        self.assertEqual(p.starts("unit"), 2)
        self.assertEqual(p.doc()["iterations_used"], 2)

    def test_03_deadline_between_iterations_gives_one_final_run(self) -> None:
        for outcome, expected in (("pass", ("done", None)), ("fail", ("budget_exhausted", "deadline"))):
            with self.subTest(outcome=outcome):
                p = LoopProject(self)
                p.result("unit", "fail")
                p.arm(budget={"minutes": 10})
                p.tick()
                p.clock.advance(minutes=11)
                p.result("unit", outcome)
                report = p.tick()
                self.assertEqual(p.verdict(report), expected)
                self.assertEqual(p.doc()["iterations_used"], 2)
                p.edit()
                p.tick()
                self.assertEqual(p.starts("unit"), 2)

    def test_04_deadline_inside_an_unfinished_iteration(self) -> None:
        p = self.p
        checks = [p.check("a", timeout=5), p.check("b", timeout=5)]
        p.arm(checks, budget={"minutes": 10, "tick_budget_s": 5})
        p.result("b", "fail")
        report = p.tick()  # a runs; b does not fit the rest of the tick budget
        self.assertEqual(p.verdict(report), ("continue", "pending"))
        p.clock.advance(minutes=11)
        report = p.tick()
        self.assertEqual(p.verdict(report), ("budget_exhausted", "deadline"))
        self.assertTrue(p.doc()["iterations"][-1]["final"])
        p.result("b", "pass")
        p.edit()
        self.assertEqual(p.verdict(p.tick()), ("budget_exhausted", "deadline"))
        self.assertEqual((p.starts("a"), p.starts("b")), (1, 1))

    def test_04b_final_iteration_may_need_two_ticks(self) -> None:
        p = self.p
        checks = [p.check("a", timeout=5), p.check("b", timeout=5), p.check("c", timeout=5)]
        p.arm(checks, budget={"minutes": 10, "tick_budget_s": 5})
        p.result("c", "fail")
        p.tick()
        p.clock.advance(minutes=11)
        report = p.tick()
        self.assertEqual(p.verdict(report), ("continue", "pending"))
        self.assertTrue(p.doc()["iterations"][-1]["final"])
        report = p.tick()
        self.assertEqual(p.verdict(report), ("budget_exhausted", "deadline"))
        self.assertEqual((p.starts("a"), p.starts("b"), p.starts("c")), (1, 1, 1))
        self.assertEqual(p.doc()["iterations_used"], 1)

    def test_05_reassess_note_and_no_progress(self) -> None:
        p = self.p
        p.result("unit", "fail")
        (p.root / "spec.txt").write_text("s", encoding="utf-8")
        p.arm(protect=["spec.txt"])
        self.assertEqual(p.verdict(p.tick()), ("continue", "failing"))
        p.edit()
        self.assertEqual(p.verdict(p.tick()), ("continue", "failing"))
        p.edit()
        report = p.tick()
        self.assertEqual(p.verdict(report), ("reassess", None))
        self.assertIn("--note", report["next"])
        p.edit()
        before = p.doc()
        with self.assertRaises(H.HarnessError) as caught:
            p.tick()
        self.assertIn("--note", str(caught.exception))
        self.assertEqual(p.doc()["revision"], before["revision"])
        # A protected file changed and restored does not clear the --note demand.
        (p.root / "spec.txt").write_text("changed", encoding="utf-8")
        self.assertEqual(p.verdict(p.tick()), ("blocked_owner", "protected_changed"))
        (p.root / "spec.txt").write_text("s", encoding="utf-8")
        with self.assertRaises(H.HarnessError):
            p.tick()
        self.assertEqual(p.verdict(p.tick("try the other parser")), ("continue", "failing"))
        p.edit()
        report = p.tick()
        self.assertEqual(p.verdict(report), ("blocked_owner", "no_progress"))
        starts = p.starts()
        p.edit()
        self.assertEqual(p.verdict(p.tick()), ("blocked_owner", "no_progress"))
        self.assertEqual(p.starts(), starts)
        p.amend(answer="try once more")
        self.assertEqual(p.verdict(p.tick()), ("continue", "failing"))

    def test_05b_reassess_survives_a_tick_killed_after_any_write(self) -> None:
        for kill_at in range(1, 5):
            with self.subTest(kill_at=kill_at):
                p = LoopProject(self)
                p.result("unit", "fail")
                p.arm()
                p.tick()
                p.edit()
                p.tick()
                p.edit()
                with abort_after_write(kill_at) as state:
                    try:
                        report = p.tick()
                    except Abort:
                        report = None
                if report is not None:
                    self.assertLess(state["n"], kill_at)
                for _ in range(3):
                    try:
                        report = p.tick()
                    except H.HarnessError as exc:
                        self.assertIn("--note", str(exc))
                        break
                    self.assertIn(report["verdict"], ("reassess", "continue"))
                    if report["verdict"] == "reassess":
                        continue
                self.assertLessEqual(p.doc()["iterations_used"], 3)
                self.assertTrue(p.doc()["need_note"])

    def test_06_returning_states_stall(self) -> None:
        p = self.p
        checks = [p.check("a"), p.check("b")]
        p.arm(checks)
        verdicts = []
        for state in ("A", "B", "A", "B", "A"):
            p.edit(state)
            if state == "A":
                p.result("a", "fail"), p.result("b", "pass")
            else:
                p.result("a", "pass"), p.result("b", "fail")
            report = p.tick()
            verdicts.append((report["verdict"], report["reason"], report["flags"].get("revisit")))
        self.assertEqual(verdicts[2], ("continue", "failing", 1))
        self.assertEqual(verdicts[4][:2], ("stalled", "cycle"))

    def test_06b_second_visit_is_marked_with_every_verdict(self) -> None:
        for budget, expected in (({"ask_at": 2, "reassess_at": 5}, "no_progress"), ({"max_iterations": 2}, "iterations")):
            with self.subTest(expected=expected):
                p = LoopProject(self)
                p.result("unit", "fail")
                p.arm(budget=budget)
                p.tick()
                report = p.tick()
                self.assertEqual(report["reason"], expected)
                self.assertEqual(report["flags"].get("revisit"), 1)

    def test_07_ticks_without_edits(self) -> None:
        p = self.p
        p.result("unit", "fail")
        p.arm()
        p.tick()
        report = p.tick()
        self.assertEqual(p.verdict(report), ("continue", "failing"))
        self.assertEqual(report["flags"].get("revisit"), 1)
        self.assertEqual(p.verdict(p.tick()), ("stalled", "cycle"))
        p.amend(answer="look again")
        self.assertEqual(p.verdict(p.tick()), ("continue", "failing"))

    def test_08_checks_that_do_not_fit_one_tick(self) -> None:
        p = self.p
        checks = [p.check("a", timeout=5), p.check("b", timeout=5), p.check("c", timeout=5)]
        p.arm(checks, budget={"tick_budget_s": 5})
        report = p.tick()
        self.assertEqual(p.verdict(report), ("continue", "pending"))
        self.assertEqual(report["pending"], ["b", "c"])
        self.assertEqual(p.status()["pending"], ["b", "c"])
        report = p.tick()
        self.assertEqual(p.verdict(report), ("continue", "pending"))
        report = p.tick()
        self.assertEqual(p.verdict(report), ("done", None))
        self.assertEqual((p.starts("a"), p.starts("b"), p.starts("c")), (1, 1, 1))
        self.assertEqual(p.doc()["iterations_used"], 1)

    def test_08b_remaining_budget_counts_from_the_tick_start(self) -> None:
        p = self.p
        checks = [p.check("a", timeout=3), p.check("b", timeout=3)]
        p.control("a", sleep=1.5)
        p.arm(checks, budget={"tick_budget_s": 4})
        report = p.tick()  # a takes 1.5 s; 4 - 1.5 < 3, so b waits
        self.assertEqual(report["pending"], ["b"])

    def test_09_timeout_equal_to_tick_budget(self) -> None:
        p = self.p
        p.arm([p.check("unit", timeout=5)], budget={"tick_budget_s": 5})
        self.assertEqual(p.verdict(p.tick()), ("done", None))
        q = LoopProject(self)
        with self.assertRaises(H.HarnessError) as caught:
            q.arm([q.check("unit", timeout=6)], budget={"tick_budget_s": 5})
        self.assertIn("tick_budget_s", str(caught.exception))
        self.assertFalse((q.root / ".harness" / "loop" / "loop.json").exists())

    def test_10_edit_between_ticks_abandons_the_iteration(self) -> None:
        p = self.p
        checks = [p.check("a", timeout=5), p.check("b", timeout=5)]
        p.arm(checks, budget={"tick_budget_s": 5})
        p.tick()
        p.edit()
        report = p.tick()
        doc = p.doc()
        self.assertEqual(doc["iterations"][0]["closed"], "abandoned")
        self.assertEqual(doc["iterations_used"], 2)
        self.assertEqual(p.starts("a"), 2)
        self.assertEqual(p.verdict(report), ("continue", "pending"))

    def test_11_watched_file_changes_during_the_run(self) -> None:
        p = self.p
        checks = [p.check("a"), p.check("b")]
        p.control("a", write={"gen.txt": "<counter>"})
        p.arm(checks)
        report = p.tick()
        self.assertEqual(p.verdict(report), ("continue", "watch_unstable"))
        self.assertIn("gen.txt", report["flags"]["watch_unstable"])
        self.assertEqual(p.starts("b"), 0)
        report = p.tick()
        self.assertEqual(p.verdict(report), ("blocked_owner", "watch_unstable"))
        p.amend(ignore=["gen.txt"])
        self.assertEqual(p.verdict(p.tick()), ("done", None))

    def test_11b_check_that_writes_the_same_content(self) -> None:
        p = self.p
        p.control("unit", write={"gen.txt": "same"})
        p.arm()
        self.assertEqual(p.verdict(p.tick()), ("continue", "watch_unstable"))
        self.assertEqual(p.verdict(p.tick()), ("done", None))

    def test_11c_tick_killed_after_the_unstable_result_write(self) -> None:
        p = self.p
        p.control("unit", write={"gen.txt": "same"})
        p.arm()
        with abort_after_write(3):  # iteration start + run, pid, then result
            with self.assertRaises(Abort):
                p.tick()
        self.assertEqual(p.doc()["iterations"][-1]["closed"], "unstable")
        (p.root / "gen.txt").unlink()
        report = p.tick()
        self.assertNotEqual(report["verdict"], "done")
        self.assertEqual(p.doc()["iterations_used"], 2)


class ActorTests(unittest.TestCase):
    def test_37_another_actor(self) -> None:
        p = LoopProject(self)
        p.arm()
        with self.assertRaises(H.HarnessError):
            p.tick(actor="second")
        p.ask()
        with self.assertRaises(H.HarnessError):
            p.tick(actor="second")
        with self.assertRaises(H.HarnessError):
            p.observe("unit", "passed", actor="second")
        self.assertEqual(p.verdict(p.stop(actor="second")), ("stopped", None))
        with self.assertRaises(H.HarnessError):
            p.tick(actor="second")


if __name__ == "__main__":
    unittest.main()
