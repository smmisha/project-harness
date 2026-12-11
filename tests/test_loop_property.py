"""Property test (brief scenario 41).

Random sequences of edits, ticks, observations, clock jumps and ticks cut off
right after any of their writes to disk. The check runner is replaced by a
fake that records what it saw, so a sequence takes milliseconds.

Properties:
- without amend no more than max_iterations iterations start;
- after a final verdict is on disk no check starts;
- done is printed only for an iteration whose checks all passed, every run of
  it saw the same project files before and after, and those files are the ones
  the iteration started from.

LOOP_PROPERTY_RUNS sets the number of sequences (default 40).
"""

from __future__ import annotations

import os
import random
import unittest
from unittest import mock

from scripts import harness as H
try:
    from tests.loop_support import Abort, LoopProject, abort_after_write
except ImportError:  # the public repository runs the tests folder as top level
    from loop_support import Abort, LoopProject, abort_after_write

RUNS = int(os.environ.get("LOOP_PROPERTY_RUNS", "40"))
STEPS = 30
MAX_ITERATIONS = 4
WATCHED = ("app.txt", "result_a.txt", "result_b.txt")


class Sequence:
    def __init__(self, case: unittest.TestCase, seed: int):
        self.case = case
        self.rng = random.Random(seed)
        self.seed = seed
        self.p = LoopProject(case)
        self.runs: list[dict] = []
        self.final_on_disk = False
        self.trace: list[str] = []

    def files(self) -> tuple:
        out = []
        for rel in WATCHED:
            path = self.p.root / rel
            out.append(path.read_bytes() if path.exists() else None)
        return tuple(out)

    def fake_execute(self, paths, check, on_started):
        self.case.assertFalse(self.final_on_disk, f"seed {self.seed}: a check started after a final verdict {self.trace}")
        on_started(None, None, None)
        iteration = self.p.doc()["run"]["iteration"]
        before = self.files()
        if self.rng.random() < 0.1:
            self.p.edit()
        after = self.files()
        result_file = self.p.root / f"result_{check['id']}.txt"
        passed = not result_file.exists() or result_file.read_text(encoding="utf-8") == "pass"
        self.runs.append({"check": check["id"], "iteration": iteration, "before": before, "after": after, "passed": passed})
        out = paths.out / f"{check['id']}.txt"
        out.write_bytes(b"fake run\n")
        return {"result": "passed" if passed else "failed", "code": 0 if passed else 1, "seconds": 0.0, "flags": []}

    def note_disk(self) -> None:
        try:
            doc = self.p.doc()
        except (OSError, ValueError):
            return
        self.case.assertLessEqual(doc["iterations_used"], MAX_ITERATIONS, f"seed {self.seed}")
        if doc["status"] in H.LOOP_TERMINAL:
            self.final_on_disk = True

    def check_done(self, report: dict) -> None:
        if report.get("verdict") != "done":
            return
        doc = self.p.doc()
        it = doc["iterations"][-1]
        self.case.assertEqual(it["closed"], "complete", f"seed {self.seed}")
        for check in ("a", "b"):
            self.case.assertEqual(it["results"][check]["result"], "passed", f"seed {self.seed} {self.trace}")
        self.case.assertEqual(it["obs"].get("c", {}).get("status"), "passed", f"seed {self.seed}")
        runs = [run for run in self.runs if run["iteration"] == it["n"]]
        self.case.assertTrue(runs, f"seed {self.seed}")
        last_by_check = {run["check"]: run for run in runs}
        self.case.assertTrue(all(run["passed"] for run in last_by_check.values()), f"seed {self.seed}")
        seen = {run["before"] for run in runs} | {run["after"] for run in runs}
        self.case.assertEqual(len(seen), 1, f"seed {self.seed}: done after files changed during a run {self.trace}")
        self.case.assertEqual(seen, {self.files()}, f"seed {self.seed}")

    def step(self) -> None:
        p, rng = self.p, self.rng
        roll = rng.random()
        if roll < 0.15:
            self.trace.append("edit")
            p.edit(rng.choice(["v0", "v1", "v2"]))
        elif roll < 0.35:
            name, value = rng.choice("ab"), rng.choice(["pass", "pass", "fail"])
            self.trace.append(f"result {name} {value}")
            p.result(name, value)
        elif roll < 0.5:
            status = rng.choice(["passed", "passed", "failed", "pending"])
            self.trace.append(f"observe {status}")
            try:
                report = p.observe("c", status)
            except H.HarnessError:
                return
            self.check_done(report)
        elif roll < 0.55:
            self.trace.append("clock")
            p.clock.advance(minutes=rng.choice([5, 20, 40]))
        elif roll < 0.75:
            count = rng.randint(1, 6)
            self.trace.append(f"tick cut after write {count}")
            try:
                with abort_after_write(count):
                    report = p.tick(note="next hypothesis")
            except Abort:
                return
            self.check_done(report)
        else:
            self.trace.append("tick")
            self.check_done(p.tick(note="next hypothesis"))

    def run(self) -> None:
        p = self.p
        p.result("a", "pass")
        p.result("b", "pass")
        p.arm(
            [p.check("a"), p.check("b"), {"id": "c", "kind": "observe"}],
            watch=list(WATCHED),
            budget={"max_iterations": MAX_ITERATIONS, "minutes": 60, "max_wait_min": 30},
        )
        with mock.patch.object(H, "_loop_execute", self.fake_execute):
            for _ in range(STEPS):
                self.step()
                self.note_disk()


class PropertyTests(unittest.TestCase):
    def test_41_random_sequences(self) -> None:
        base = int(os.environ.get("LOOP_PROPERTY_SEED", "4100"))
        for seed in range(base, base + RUNS):
            with self.subTest(seed=seed):
                Sequence(self, seed).run()


if __name__ == "__main__":
    unittest.main()
