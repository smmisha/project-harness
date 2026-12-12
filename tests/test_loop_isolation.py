"""The loop leaves managed state alone (brief scenarios 39 and 40)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

try:
    from tests.loop_support import HELPER, ROOT, LoopProject
except ImportError:  # the public repository runs the tests folder as top level
    from loop_support import HELPER, ROOT, LoopProject

OLD_ZIP = ROOT / "release" / "project-harness-2.0.8.zip"


def run(helper: Path, *args: str) -> tuple[int, str, str]:
    completed = subprocess.run(
        [sys.executable, "-I", str(helper), *args], capture_output=True, text=True, encoding="utf-8", timeout=120, check=False
    )
    return completed.returncode, completed.stdout, completed.stderr


def state_bytes(root: Path) -> dict[str, bytes]:
    harness = root / ".harness"
    files = {}
    for path in sorted(harness.rglob("*")):
        rel = path.relative_to(harness).as_posix()
        if rel == "loop" or rel.startswith("loop/") or not path.is_file():
            continue
        files[rel] = path.read_bytes()
    return files


def full_cycle(case: unittest.TestCase, p: LoopProject) -> None:
    p.result("unit", "fail")
    p.arm()
    case.assertEqual(p.verdict(p.tick()), ("continue", "failing"))
    p.result("unit", "pass")
    case.assertEqual(p.verdict(p.tick()), ("done", None))
    case.assertEqual(p.verdict(p.status()), ("done", None))


class IsolationTests(unittest.TestCase):
    @unittest.skipUnless(OLD_ZIP.is_file(), "the 2.0.8 release archive is not in this checkout")
    def test_39_managed_state_is_untouched(self) -> None:
        p = LoopProject(self)
        code, out, err = run(HELPER, "init", "--root", str(p.root), "--name", "Sample", "--skill-version", "2.0.8")
        self.assertEqual(code, 0, err)
        old_dir = Path(tempfile.mkdtemp(prefix="old-helper-"))
        self.addCleanup(shutil.rmtree, old_dir, True)
        with zipfile.ZipFile(OLD_ZIP) as archive:
            old_helper = old_dir / "harness.py"
            old_helper.write_bytes(archive.read("project-harness/scripts/harness.py"))

        before_state = state_bytes(p.root)
        helpers = {"2.1.0": HELPER, "2.0.8": old_helper}
        before = {
            (label, verb): run(helper, verb, "--root", str(p.root))
            for label, helper in helpers.items() for verb in ("status", "validate")
        }
        for key, (code, _out, err) in before.items():
            self.assertEqual(code, 0, (key, err))

        full_cycle(self, p)

        self.assertEqual(state_bytes(p.root), before_state)
        self.assertTrue((p.root / ".harness" / "loop" / "loop.json").is_file())
        for (label, verb), expected in before.items():
            self.assertEqual(run(helpers[label], verb, "--root", str(p.root)), expected, (label, verb))

        candidate = json.loads((p.root / ".harness" / "state.json").read_text(encoding="utf-8"))
        candidate["next_action"] = "Write the spec"
        candidate_path = p.support / "candidate.json"
        candidate_path.write_text(json.dumps(candidate), encoding="utf-8")
        code, out, err = run(HELPER, "apply", "--root", str(p.root), "--candidate", str(candidate_path), "--expected-revision", "0")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["revision"], 1)
        code, _out, err = run(old_helper, "validate", "--root", str(p.root))
        self.assertEqual(code, 0, err)
        # The loop ignores .harness: a state change does not disturb its final verdict.
        self.assertEqual(p.verdict(p.tick()), ("done", None))

    def test_40_root_without_state(self) -> None:
        p = LoopProject(self)
        full_cycle(self, p)
        self.assertEqual(sorted(path.name for path in (p.root / ".harness").iterdir()), ["loop"])
        code, _out, err = run(HELPER, "status", "--root", str(p.root))
        self.assertNotEqual(code, 0)
        code, _out, err = run(HELPER, "init", "--root", str(p.root), "--name", "Sample", "--skill-version", "2.1.0")
        self.assertEqual(code, 0, err)
        code, _out, err = run(HELPER, "validate", "--root", str(p.root))
        self.assertEqual(code, 0, err)
        self.assertEqual(p.verdict(p.tick()), ("done", None))

    def test_40b_state_that_does_not_validate(self) -> None:
        p = LoopProject(self)
        code, _out, err = run(HELPER, "init", "--root", str(p.root), "--name", "Sample", "--skill-version", "2.1.0")
        self.assertEqual(code, 0, err)
        state = p.root / ".harness" / "state.json"
        broken = json.loads(state.read_text(encoding="utf-8"))
        broken["stage"] = "no-such-stage"
        state.write_text(json.dumps(broken), encoding="utf-8")
        before_state = state_bytes(p.root)
        before = run(HELPER, "validate", "--root", str(p.root))
        self.assertNotEqual(before[0], 0)
        full_cycle(self, p)
        self.assertEqual(state_bytes(p.root), before_state)
        self.assertEqual(run(HELPER, "validate", "--root", str(p.root)), before)


if __name__ == "__main__":
    unittest.main()
