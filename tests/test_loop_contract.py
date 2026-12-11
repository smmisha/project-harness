"""Loop contract, files, links, lock and snapshot (brief scenarios 15-17, 20, 21, 33-34, 36, 38, 42-44, 47)."""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from scripts import harness as H
try:
    from tests.loop_support import Abort, LoopProject, abort_after_write, other_system, run_thread
except ImportError:  # the public repository runs the tests folder as top level
    from loop_support import Abort, LoopProject, abort_after_write, other_system, run_thread

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = os.name == "nt"
FULL_LINE = re.compile(r"HARNESS-LOOP\s+loop=L-\S+.*verdict=", re.IGNORECASE)


def make_tool(directory: Path, name: str, body: str = "") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    if WINDOWS:
        path = directory / f"{name}.cmd"
        path.write_text("@echo off\r\n" + (body or "exit /b 0") + "\r\n", encoding="ascii")
    else:
        path = directory / name
        path.write_text("#!/bin/sh\n" + (body or "exit 0") + "\n", encoding="ascii")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def link_dir(link: Path, target: Path) -> None:
    if WINDOWS:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def file_symlink(link: Path, target: Path) -> bool:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        return False
    return True


class ExecutableTests(unittest.TestCase):
    def setUp(self) -> None:
        self.p = LoopProject(self)
        if WINDOWS:
            patcher = mock.patch.dict(os.environ, {})
            patcher.start()
            self.addCleanup(patcher.stop)
            for key in [key for key in os.environ if key.upper() == "NODEFAULTCURRENTDIRECTORYINEXEPATH"]:
                del os.environ[key]

    def contract_check(self, argv: list[str], **extra) -> dict:
        return {"id": "tool", "kind": "cmd", "argv": argv, "timeout_s": 10, **extra}

    def test_15_bare_name_ignores_the_project_root(self) -> None:
        p = self.p
        outside = p.base / "bin"
        make_tool(outside, "tool")
        make_tool(p.root, "tool", "exit /b 7" if WINDOWS else "exit 7")
        root_in_path = str(p.root).upper() if WINDOWS else str(p.root)
        env = {"PATH": os.pathsep.join([root_in_path, str(outside)])}
        report = p.arm([self.contract_check(["tool"], env=env)])
        executable = report["checks"][0]["executable"]
        self.assertTrue(executable.startswith(str(outside)), executable)
        self.assertTrue(any("inside the project root" in note and "contains tool" in note for note in report["notes"]))
        q = LoopProject(self)
        make_tool(q.root, "tool")
        with self.assertRaises(H.HarnessError):
            q.arm([self.contract_check(["tool"], env={"PATH": str(q.root)})])
        rel = "tool.cmd" if WINDOWS else "tool"
        report = q.arm([self.contract_check(["./" + rel])])
        self.assertTrue(report["checks"][0]["inside_root"])
        self.assertTrue(any("inside the project root and is protected" in note for note in report["notes"]))

    def test_15b_path_entry_through_a_link_is_named(self) -> None:
        p = self.p
        outside = p.base / "bin"
        make_tool(outside, "tool")
        (p.root / "realbin").mkdir()
        link = p.base / "linked-bin"
        link_dir(link, p.root / "realbin")
        report = p.arm([self.contract_check(["tool"], env={"PATH": os.pathsep.join([str(link), str(outside)])})])
        self.assertTrue(any(str(link) in note for note in report["notes"]))

    @unittest.skipIf(WINDOWS, "POSIX virtual environment layout")
    def test_16_posix_environment_symlink(self) -> None:
        p = self.p
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(p.root / "env")], check=True, timeout=120)
        dump = p.support / "prefix.txt"
        argv = ["env/bin/python", "-c", f"import sys; open({str(dump)!r}, 'w').write(sys.prefix)"]
        report = p.arm([self.contract_check(argv)])
        self.assertTrue(report["checks"][0]["inside_root"])
        self.assertEqual(p.verdict(p.tick()), ("done", None))
        self.assertEqual(Path(dump.read_text()).resolve(), (p.root / "env").resolve())

    def test_16b_linked_directory_on_the_path_is_refused(self) -> None:
        p = self.p
        make_tool(p.base / "real", "tool")
        link_dir(p.root / "linked", p.base / "real")
        with self.assertRaises(H.HarnessError) as caught:
            p.arm([self.contract_check(["linked/" + ("tool.cmd" if WINDOWS else "tool")])])
        self.assertIn("link", str(caught.exception))

    def test_16c_absolute_path_inside_the_root_is_relative(self) -> None:
        p = self.p
        tool = make_tool(p.root / "scripts", "run")
        report = p.arm([self.contract_check([str(tool)])])
        self.assertTrue(report["checks"][0]["inside_root"])
        self.assertIn("scripts/" + tool.name, p.doc()["contract"]["protected"])

    @unittest.skipUnless(WINDOWS, "Windows extension rules")
    def test_16d_windows_extensions(self) -> None:
        p = self.p
        make_tool(p.root / "scripts", "run")
        report = p.arm([self.contract_check(["scripts/run"])])
        self.assertTrue(report["checks"][0]["executable"].endswith("run.cmd"))
        (p.root / "scripts" / "job.py").write_text("print(1)", encoding="utf-8")
        q = LoopProject(self)
        (q.root / "job.py").write_text("print(1)", encoding="utf-8")
        with self.assertRaises(H.HarnessError) as caught:
            q.arm([self.contract_check(["./job.py"])])
        self.assertIn("interpreter", str(caught.exception))

    @unittest.skipUnless(WINDOWS, "batch files are Windows-only")
    def test_17_batch_file_rules(self) -> None:
        p = self.p
        tool = make_tool(p.base / "bin", "tool")
        for argument in ("a&ver", 'x" & echo INJECTED & "', "%PATHEXT%", "a^b", "a|b", "(x)"):
            with self.subTest(argument=argument), self.assertRaises(H.HarnessError) as caught:
                p.arm([self.contract_check([str(tool), argument])])
            self.assertIn("batch file argument", str(caught.exception))
        amp = make_tool(p.base / "R&D", "tool")
        with self.assertRaises(H.HarnessError) as caught:
            p.arm([self.contract_check([str(amp)])])
        self.assertIn("batch file path", str(caught.exception))
        dump = p.support / "args.txt"
        echo = make_tool(p.base / "p (x86)", "echoargs", f'echo %1>"{dump}"')
        p.arm([self.contract_check([str(echo), "plain arg"])])
        self.assertEqual(p.verdict(p.tick()), ("done", None))
        self.assertEqual(dump.read_text(encoding="ascii").strip(), '"plain arg"')

    @unittest.skipUnless(WINDOWS, "UNC directories are a Windows notion")
    def test_17b_unc_directory_is_refused(self) -> None:
        drive, rest = os.path.splitdrive(str(self.p.base))
        unc_base = Path("\\\\localhost\\" + drive[0] + "$" + rest)
        if not unc_base.exists():
            self.skipTest("administrative share not reachable")
        tool = make_tool(self.p.base / "bin", "tool")
        root = unc_base / "proj"
        with self.assertRaises(H.HarnessError) as caught:
            H.loop_arm(root, "primary", self.p.contract([self.contract_check([str(tool)])]))
        self.assertIn("UNC", str(caught.exception))

    def test_20_check_ids(self) -> None:
        p = self.p
        for bad in ("has space", "a=b", "a/b", "a\\b", "x" * 41, ""):
            with self.subTest(bad=bad), self.assertRaises(H.HarnessError):
                p.arm([p.check(bad)])
        with self.assertRaises(H.HarnessError):
            p.arm([p.check("Same"), p.check("same")])

    def test_21_environment_refusal(self) -> None:
        p = self.p
        for name in ("NoDefaultCurrentDirectoryInExePath", "nodefaultcurrentdirectoryinexepath"):
            with self.assertRaises(H.HarnessError):
                p.arm([p.check("unit", env={name: "0"})])


class FileAndIntegrityTests(unittest.TestCase):
    def test_33_unreadable_loop_file(self) -> None:
        p = LoopProject(self)
        p.arm()
        path = p.root / ".harness" / "loop" / "loop.json"
        good = path.read_bytes()
        bad_id = json.loads(good)
        bad_id["loop_id"] = "L-../x y"
        schema = json.loads(good)
        schema["schema_version"] = "loop-9"
        for content in (good[: len(good) // 2], json.dumps(schema).encode(), json.dumps(bad_id).encode()):
            path.write_bytes(content)
            for args in (("tick",), ("status",), ("stop", "--reason", "x"), ("observe", "--check", "c", "--status", "passed", "--by", "me")):
                code, out, err = p.cli(*args)
                self.assertEqual(code, 2, (args, err))
                self.assertIn("ask the owner", err)
                self.assertNotIn("Traceback", err)
        with self.assertRaises(H.HarnessError):
            p.arm(replace=True)
        report = p.arm(replace=True, owner_said="start over")
        self.assertNotEqual(report["armed"]["loop_id"], bad_id["loop_id"])
        archived = list((p.root / ".harness" / "loop" / "archive").glob("unreadable-*.json"))
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0].read_bytes(), json.dumps(bad_id).encode())

    def test_34_lock_held_by_a_live_process(self) -> None:
        p = LoopProject(self)
        p.arm()
        holder = subprocess.Popen(
            [sys.executable, "-c", (
                "import sys, time; sys.path.insert(0, sys.argv[1]); from scripts import harness as H; "
                "fd = H._LoopPaths(H.Path(sys.argv[2])).open(H.Path(sys.argv[2]) / '.harness/loop/.lock', H.os.O_RDWR); "
                "H._loop_lock_byte(fd); print('locked', flush=True); time.sleep(60)"
            ), str(ROOT), str(p.root)],
            stdout=subprocess.PIPE,
        )
        self.addCleanup(holder.kill)
        self.addCleanup(holder.stdout.close)
        self.assertEqual(holder.stdout.readline().strip(), b"locked")
        code, _out, err = p.cli("tick")
        self.assertEqual(code, 2)
        self.assertIn("repeat the call", err)
        code, out, _err = p.cli("status")
        self.assertEqual(code, 0)
        holder.kill()
        holder.wait()
        code, out, err = p.cli("tick")
        self.assertEqual(code, 0, err)
        self.assertEqual(out["verdict"], "done")

    def test_34b_killed_tick_keeps_a_finished_check(self) -> None:
        p = LoopProject(self)
        pid_file = p.support / "b.pid"
        p.control("b", sleep=30, pid_file=str(pid_file))
        p.arm([p.check("a"), p.check("b", timeout=60)], budget={"tick_budget_s": 90})
        tick = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "harness.py"), "loop", "tick", "--root", str(p.root)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 30
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(pid_file.exists())
        tick.kill()
        tick.wait()
        p.control("b")
        report = p.tick()
        self.assertEqual(p.verdict(report), ("done", None))
        self.assertEqual((p.starts("a"), p.starts("b")), (1, 2))

    def test_36_links_inside_the_loop_folder(self) -> None:
        targets = ["loop", "out", "archive"]
        for name in targets:
            with self.subTest(directory=name):
                p = LoopProject(self)
                p.arm()
                loop = p.root / ".harness" / "loop"
                outside = p.base / "elsewhere"
                outside.mkdir()
                victim = loop if name == "loop" else loop / name
                shutil.rmtree(victim)
                link_dir(victim, outside)
                for call in (p.tick, p.status, lambda: p.arm(replace=True, owner_said="x")):
                    with self.assertRaises(H.HarnessError):
                        call()
                self.assertEqual(list(outside.iterdir()), [])
        for name in (".lock", ".gitignore", "log.jsonl", "loop.json", "out/unit.txt"):
            with self.subTest(file=name):
                p = LoopProject(self)
                p.arm()
                loop = p.root / ".harness" / "loop"
                target = p.base / "target.txt"
                target.write_text("keep", encoding="utf-8")
                path = loop / name
                if path.exists():
                    original = path.read_bytes()
                    path.unlink()
                else:
                    original = None
                if not file_symlink(path, target):
                    self.skipTest("file symlinks need a privilege here")
                with self.assertRaises(H.HarnessError):
                    p.tick()
                self.assertEqual(target.read_text(encoding="utf-8"), "keep")

    def test_38_replacing_a_loop(self) -> None:
        p = LoopProject(self)
        first = p.arm()["armed"]["loop_id"]
        with self.assertRaises(H.HarnessError):
            p.arm()
        with self.assertRaises(H.HarnessError):
            p.arm(replace=True)
        second = p.arm(replace=True, owner_said="new goal")["armed"]["loop_id"]
        self.assertNotEqual(first, second)
        self.assertTrue((p.root / ".harness" / "loop" / "archive" / f"{first}.json").exists())
        p.stop()
        with self.assertRaises(H.HarnessError):
            p.arm(replace=True)
        third = p.arm(replace=True, owner_said="again")["armed"]["loop_id"]
        p.tick()
        self.assertEqual(p.doc()["status"], "done")
        fourth = p.arm(replace=True)["armed"]["loop_id"]
        self.assertEqual(len({first, second, third, fourth}), 4)

    def test_38b_two_plain_arms_at_once(self) -> None:
        p = LoopProject(self)
        contract = p.contract()
        real = H._loop_replace
        landed = threading.Event()
        box: dict = {}

        def replace(source, target):
            if threading.current_thread().name == "other-system":
                real(source, target)
                landed.set()
                return
            if "thread" not in box:
                box["thread"], box["box"] = run_thread(lambda: H.loop_arm(p.root, "second", contract))
                landed.wait(10)
            real(source, target)

        with other_system(), mock.patch.object(H, "_loop_replace", replace):
            mine = H.loop_arm(p.root, "primary", contract)
            box["thread"].join(10)
        other = box["box"]
        self.assertIn("error", other)
        self.assertIn("same moment", str(other["error"]))
        self.assertEqual(p.doc()["loop_id"], mine["armed"]["loop_id"])

    def test_42_no_full_verdict_line_outside_real_output(self) -> None:
        p = LoopProject(self)
        report = p.arm([p.check("unit", env={"API_TOKEN": "s3cret-value", "MODE": "fast"})], protect=[], ignore=["*.log"])
        text = json.dumps(report)
        self.assertIsNone(FULL_LINE.search(text))
        self.assertNotIn("HARNESS-LOOP", report["goal_text"])
        self.assertIn(report["armed"]["loop_id"], report["goal_text"])
        self.assertIn(report["armed"]["armed"], report["goal_text"])
        for verb in ("tick", "status", "observe", "amend", "arm", "stop", " ask"):
            self.assertNotIn(f"loop {verb.strip()}", report["goal_text"])
        self.assertEqual(report["watch"], ["."])
        self.assertEqual(report["ignore"], ["*.log"])
        self.assertEqual(report["checks"][0]["env"], {"API_TOKEN": "***", "MODE": "fast"})
        self.assertNotIn("s3cret-value", text)
        status = p.status()
        self.assertEqual(p.verdict(status), ("continue", "armed"))
        self.assertNotIn("s3cret-value", json.dumps(status))
        self.assertIn("loop tick", status["next"])
        self.assertLessEqual(len(status["commands"]), 8)
        p.tick()
        status = p.status()
        self.assertEqual(list(status)[0], "verdict_line")
        self.assertTrue(FULL_LINE.match(status["verdict_line"]))
        self.assertIn("verdict=done", status["verdict_line"])
        q = LoopProject(self)
        self.assertEqual(q.status(), {"loop": None})
        code, out, _ = q.cli("status")
        self.assertEqual((code, out), (0, {"loop": None}))

    def test_42c_ids_with_a_line_break_and_long_argv(self) -> None:
        p = LoopProject(self)
        with self.assertRaises(H.HarnessError):
            p.arm([p.check("unit\n")])
        argv_check = p.check("unit")
        argv_check["argv"] = argv_check["argv"] + [f"extra{index}" for index in range(12)]
        report = p.arm([argv_check])
        self.assertEqual(report["checks"][0]["argv"], argv_check["argv"])
        doc = p.doc()
        doc["loop_id"] = doc["loop_id"] + "\n"
        p.save(doc)
        with self.assertRaises(H.HarnessError):
            p.status()
        code, _out, err = p.cli("status")
        self.assertEqual(code, 2, err)

    def test_42b_shipped_files_hold_no_full_verdict_line(self) -> None:
        shipped = {"SKILL.md", "references/loop.md"}
        contract_path = ROOT / "architecture" / "package-contract-v2.json"
        if contract_path.is_file():
            shipped.update(json.loads(contract_path.read_text(encoding="utf-8"))["required_release_paths"])
        manifest = ROOT / "MANIFEST.sha256"
        if manifest.is_file():
            shipped.update(line.split("  ", 1)[1] for line in manifest.read_text(encoding="utf-8").splitlines() if line)
        for relative in sorted(shipped):
            path = ROOT / relative
            if path.is_file() and path.suffix in (".md", ".py", ".json", ".yaml", ".svg", ""):
                text = path.read_text(encoding="utf-8", errors="replace")
                self.assertIsNone(FULL_LINE.search(text), relative)

    def test_43_git_ignores_the_loop_folder(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        p = LoopProject(self)
        subprocess.run(["git", "init", "-q", str(p.root)], check=True)
        p.arm()
        p.tick()
        status = subprocess.run(["git", "-C", str(p.root), "status", "--porcelain", "--untracked-files=all"],
                                capture_output=True, text=True, check=True).stdout
        self.assertNotIn(".harness", status)
        self.assertIn("app.txt", status)

    def test_43b_replace_interrupted_before_the_new_loop_lands(self) -> None:
        p = LoopProject(self)
        first = p.arm()["armed"]["loop_id"]
        before = (p.root / ".harness" / "loop" / "loop.json").read_bytes()
        (p.root / ".harness" / "loop" / ".gitignore").unlink()

        def refuse(source, target):
            raise Abort()

        with mock.patch.object(H, "_loop_replace", refuse), self.assertRaises(Abort):
            p.arm(replace=True, owner_said="replace")
        loop = p.root / ".harness" / "loop"
        self.assertEqual((loop / ".gitignore").read_text(encoding="utf-8"), "*\n")
        self.assertEqual((loop / "loop.json").read_bytes(), before)
        self.assertEqual((loop / "archive" / f"{first}.json").read_bytes(), before)

    def test_44_snapshot_limits(self) -> None:
        p = LoopProject(self)
        for index in range(5):
            (p.root / f"f{index}.txt").write_text("x", encoding="utf-8")
        with mock.patch.object(H, "LOOP_MAX_FILES", 3), self.assertRaises(H.HarnessError) as caught:
            p.arm()
        self.assertIn("narrow watch", str(caught.exception))
        p.arm()
        with mock.patch.object(H, "LOOP_MAX_FILES", 6):
            (p.root / "f9.txt").write_text("x", encoding="utf-8")
            report = p.tick()
            self.assertEqual(p.verdict(report), ("blocked_owner", "snapshot_too_large"))
            self.assertEqual(p.starts(), 0)
            self.assertEqual(p.doc()["iterations_used"], 0)
        p.tick()
        self.assertEqual(p.doc()["status"], "done")
        with mock.patch.object(H, "LOOP_MAX_FILES", 6):
            (p.root / "f10.txt").write_text("x", encoding="utf-8")
            for report in (p.tick(), p.status(), p.stop()):
                self.assertEqual(p.verdict(report), ("blocked_owner", "changed_after_done"))
        q = LoopProject(self)
        q.result("unit", "fail")
        q.arm(budget={"max_iterations": 1})
        q.tick()
        with mock.patch.object(H, "LOOP_MAX_FILES", 1):
            for report in (q.tick(), q.status(), q.stop()):
                self.assertEqual(q.verdict(report), ("budget_exhausted", "iterations"))

    def test_44b_links_in_the_walk(self) -> None:
        p = LoopProject(self)
        (p.root / "dir").mkdir()
        (p.root / "dir" / "a.txt").write_text("a", encoding="utf-8")
        link_dir(p.root / "dir" / "loop", p.root / "dir")
        link_dir(p.root / "out-link", p.base / "support")
        report = p.arm()
        self.assertEqual(report["snapshot"]["links"], 2)
        snap = H._loop_snapshot(p.root, p.doc()["contract"])
        self.assertTrue(snap.lines["dir/loop"].startswith("dir/loop | link | "))
        p.tick()
        self.assertEqual(p.doc()["status"], "done")
        if WINDOWS:
            os.rmdir(p.root / "out-link")
        else:
            os.unlink(p.root / "out-link")
        link_dir(p.root / "out-link", p.root / "dir")
        self.assertEqual(p.verdict(p.tick()), ("blocked_owner", "changed_after_done"))

    def test_44c_vanished_and_unreadable_files(self) -> None:
        p = LoopProject(self)
        (p.root / "gone.txt").write_text("g", encoding="utf-8")
        (p.root / "locked.txt").write_text("l", encoding="utf-8")
        real = H._sha256_file

        def sha(path: Path) -> str:
            if path.name == "gone.txt":
                raise FileNotFoundError(path)
            if path.name == "locked.txt":
                raise PermissionError(path)
            return real(path)

        with mock.patch.object(H, "_sha256_file", sha):
            snap = H._loop_snapshot(p.root, {"watch": ["."], "ignore": [], "protect": []})
        self.assertNotIn("gone.txt", snap.lines)
        self.assertEqual(snap.lines["locked.txt"], "locked.txt | 1 | unreadable")

    def test_47_disk_without_locks(self) -> None:
        p = LoopProject(self)
        p.arm([p.check("unit"), {"id": "ci", "kind": "observe"}])

        def unsupported(fd: int) -> None:
            raise OSError(errno.ENOLCK, "No locks available")

        with mock.patch.object(H, "_loop_lock_byte", unsupported):
            for call in (p.tick, lambda: p.observe("ci", "passed"), p.ask, lambda: p.amend(add_iterations=1),
                         lambda: p.arm(replace=True, owner_said="x")):
                with self.assertRaises(H.HarnessError) as caught:
                    call()
                self.assertIn("does not support file locks", str(caught.exception))
            self.assertEqual(p.verdict(p.status()), ("continue", "armed"))
            self.assertEqual(p.verdict(p.stop()), ("stopped", None))
        self.assertEqual(p.doc()["status"], "stopped")


if __name__ == "__main__":
    unittest.main()
