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
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from scripts import harness as H
try:
    from tests.loop_support import Abort, LoopProject, abort_after_write, kill_pid_file, other_system, run_thread, tree
except ImportError:  # the public repository runs the tests folder as top level
    from loop_support import Abort, LoopProject, abort_after_write, kill_pid_file, other_system, run_thread, tree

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

    def test_15c_helper_started_from_the_project_root(self) -> None:
        # In real use the current directory is the project root, where Windows looks for a bare name first.
        p = self.p
        outside = p.base / "bin"
        make_tool(outside, "tool")
        make_tool(p.root, "tool")
        environment = {"PATH": str(outside)}
        contract = p.contract([self.contract_check(["tool"], env=environment)])
        code, out, err = p.cli("arm", "--contract", str(contract), cwd=p.root)
        self.assertEqual(code, 0, err)
        executable = Path(out["checks"][0]["executable"])
        self.assertTrue(os.path.samefile(executable.parent, outside), executable)
        self.assertFalse(out["checks"][0]["inside_root"])
        q = LoopProject(self)
        make_tool(q.root, "tool")
        (q.base / "empty").mkdir()
        contract = q.contract([self.contract_check(["tool"], env={"PATH": str(q.base / "empty")})])
        code, _out, err = q.cli("arm", "--contract", str(contract), cwd=q.root)
        self.assertEqual(code, 2)
        self.assertIn("executable not found", err)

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
        self.assertTrue(any("inside the project root and is protected" in note for note in report["notes"]))

    def test_16e_other_spellings_of_the_root(self) -> None:
        # A link above the root stands in for /var on macOS and for 8.3 names on Windows.
        p = self.p
        tool = make_tool(p.root / "scripts", "run")
        (p.root / "run_checks.txt").write_text("v0", encoding="utf-8")
        outside = Path(tempfile.mkdtemp(prefix="loop-alias-"))
        self.addCleanup(shutil.rmtree, outside, True)
        link_dir(outside / "base", p.base)
        link_dir(outside / "scripts", p.root / "scripts")
        above = outside / "base" / p.root.name
        for spelling in (above / "scripts" / tool.name, outside / "scripts" / tool.name):
            with self.subTest(executable=spelling.relative_to(outside).as_posix()):
                q_notes: list[str] = []
                named: set[str] = set()
                root = H._LoopPaths(p.root).root
                check = H._loop_prepare_check(
                    root, self.contract_check([str(spelling), str(above / "run_checks.txt")]),
                    {"tick_budget_s": 600}, q_notes, named,
                )
                self.assertTrue(check["exe_inside_root"])
                self.assertEqual(Path(check["exe"]), root / "scripts" / tool.name)
                self.assertEqual(named, {"scripts/" + tool.name, "run_checks.txt"})

    def test_16f_link_inside_the_root_is_refused_in_any_spelling(self) -> None:
        p = self.p
        tool = make_tool(p.root / "scripts", "run")
        link_dir(p.root / "linked", p.root / "scripts")
        outside = Path(tempfile.mkdtemp(prefix="loop-alias-"))
        self.addCleanup(shutil.rmtree, outside, True)
        link_dir(outside / "base", p.base)
        for start in (p.root, outside / "base" / p.root.name):
            with self.subTest(start=start.name), self.assertRaises(H.HarnessError) as caught:
                p.arm([self.contract_check([str(start / "linked" / tool.name)])])
            self.assertIn("link", str(caught.exception))

    @unittest.skipUnless(WINDOWS, "drive-relative names exist on Windows only")
    def test_16g_names_that_depend_on_the_current_directory_are_refused(self) -> None:
        p = self.p
        outside = p.base / "bin"
        tool = make_tool(outside, "tool")
        drive, rest = os.path.splitdrive(str(tool))
        # A PATH entry on another drive makes a plain join return the drive-relative name unchanged.
        other = next(letter for letter in "QRSTUVWXYZ" if letter != drive[0].upper())
        env = {"PATH": f"{other}:\\nowhere"}
        previous = os.getcwd()
        os.chdir(outside)
        try:
            for name in (f"{drive}{tool.name}", f"{drive}bin\\{tool.name}", rest, rest.replace("\\", "/"), "tool.cmd:stream"):
                with self.subTest(name=name), self.assertRaises(H.HarnessError) as caught:
                    p.arm([self.contract_check([name], env=env)])
                self.assertIn("full path", str(caught.exception))
        finally:
            os.chdir(previous)
        self.assertFalse((p.root / ".harness" / "loop" / "loop.json").exists())

    @unittest.skipUnless(WINDOWS, "extended-length paths exist on Windows only")
    def test_16h_extended_length_spelling_of_the_root(self) -> None:
        p = self.p
        tool = make_tool(p.root / "scripts", "run")
        (p.root / "run_checks.txt").write_text("v0", encoding="utf-8")
        root = str(H._LoopPaths(p.root).root)
        for prefix in ("\\\\?\\", "\\\\.\\", "//?/"):
            with self.subTest(prefix=prefix):
                notes: list[str] = []
                named: set[str] = set()
                argv = [f"{prefix}{root}\\scripts\\{tool.name}", f"{prefix}{root}\\run_checks.txt"]
                check = H._loop_prepare_check(
                    Path(root), self.contract_check(argv), {"tick_budget_s": 600}, notes, named)
                self.assertTrue(check["exe_inside_root"])
                self.assertEqual(named, {"scripts/" + tool.name, "run_checks.txt"})
        outside = make_tool(p.base / "bin", "run").parent
        path_value = os.pathsep.join([f"\\\\?\\{root}\\scripts", str(outside)])
        report = p.arm([self.contract_check(["run"], env={"PATH": path_value})])
        self.assertFalse(report["checks"][0]["inside_root"])
        self.assertTrue(any("inside the project root" in note and "contains run" in note for note in report["notes"]))
        # The other way round: the root itself is given in the long spelling.
        check = H._loop_prepare_check(
            Path("\\\\?\\" + root), self.contract_check([sys.executable, str(p.root / "run_checks.txt")]),
            {"tick_budget_s": 600}, [], named_again := set())
        self.assertEqual(named_again, {"run_checks.txt"})

    @unittest.skipUnless(WINDOWS, "named pipes in the file namespace exist on Windows only")
    def test_16i_arm_does_not_open_arguments_outside_the_root(self) -> None:
        from multiprocessing.connection import Client, Listener

        address = f"\\\\.\\pipe\\loop-test-{os.getpid()}.exe"
        accepted: list[str] = []
        with Listener(address, "AF_PIPE") as listener:
            def serve() -> None:
                while True:
                    with listener.accept() as connection:
                        try:
                            accepted.append(connection.recv())
                        except (EOFError, OSError):
                            accepted.append("opened by arm")
                            continue
                        return

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            arguments = [address, address.replace("\\", "/"), address.replace("\\\\.", "\\\\?")]
            self.p.arm([self.contract_check([sys.executable, *arguments])])
            for argument in arguments:
                folder, name = argument[:-len(os.path.basename(address))], os.path.basename(address)
                for check in (self.contract_check([argument]), self.contract_check([name], env={"PATH": folder})):
                    with self.assertRaises(H.HarnessError):
                        self.p.arm([check], replace=True, owner_said="go")
            for _attempt in range(50):
                try:
                    with Client(address, "AF_PIPE") as client:
                        client.send("the test")
                    break
                except OSError:
                    time.sleep(0.05)
            thread.join(10)
        self.assertEqual(accepted, ["the test"])

    def test_16j_arguments_outside_the_root_are_not_resolved(self) -> None:
        p = self.p
        outside = p.base / "other" / "data.txt"
        outside.parent.mkdir()
        outside.write_text("x", encoding="utf-8")
        real = os.path.realpath
        seen: list[str] = []

        def recording(path, *args, **kwargs):
            seen.append(str(path))
            return real(path, *args, **kwargs)

        arguments = [str(outside), "../other/data.txt", "//server/share/data.txt"]
        with mock.patch.object(H.os.path, "realpath", recording):
            p.arm([self.contract_check([sys.executable, *arguments])])
        self.assertFalse([path for path in seen if "data.txt" in path or WINDOWS and "server" in path], seen)
        self.assertEqual(p.doc()["contract"]["named"], [])

    @unittest.skipUnless(WINDOWS, "UNC and device paths are a Windows notion")
    def test_16q_network_and_device_paths_reach_no_file_call(self) -> None:
        p = self.p
        good = make_tool(p.base / "bin", "tool").parent
        seen: list[str] = []
        patches = []
        for owner, name in ((H.os.path, "isfile"), (H.os.path, "realpath"), (H.os.path, "samefile"), (H.os, "stat"), (H.os, "lstat")):
            def recording(path, *args, _real=getattr(owner, name), **kwargs):
                seen.append(str(path))
                if "srv-x" in str(path) and str(path)[:2].replace("/", "\\") == "\\\\":
                    raise FileNotFoundError(path)  # a helper that gets here must not reach the network
                return _real(path, *args, **kwargs)

            patches.append(mock.patch.object(owner, name, recording))
        away = [r"\\srv-x\share", r"\\?\UNC\srv-x\share", r"\\.\pipe\srv-x", r"\\?\GLOBALROOT\srv-x"]
        back = {
            r"\\.\C:\..\UNC\srv-x\share": r"C:\UNC\srv-x\share\tool.exe", r"\\?\C:\..\pipe\srv-x": r"C:\pipe\srv-x\tool.exe",
        }
        for folder in [*away, *back]:
            for spelling in (folder, folder.replace("\\", "/")):
                with self.subTest(folder=spelling):
                    del seen[:]
                    named = self.contract_check([spelling + spelling[0] + "tool.exe"])
                    found = self.contract_check(["tool"], env={"PATH": os.pathsep.join([spelling, str(good)])})
                    with patches[0], patches[1], patches[2], patches[3], patches[4]:
                        with self.assertRaises(H.HarnessError) as caught:
                            p.arm([named], replace=True, owner_said="go")
                        report = p.arm([found], replace=True, owner_said="go")
                    touched = [path for path in seen if "srv-x" in path]
                    if folder in away:
                        self.assertEqual(touched, [])
                        self.assertIn("drive letter", str(caught.exception))
                        self.assertTrue(any("network or device path" in note for note in report["notes"]), report["notes"])
                    else:
                        self.assertEqual(f"executable not found: {back[folder]}", str(caught.exception))
                    self.assertEqual([path for path in touched if path[:2].replace("/", "\\") == "\\\\"], [])
                    self.assertEqual(Path(report["checks"][0]["executable"]).parent, good)

    @unittest.skipUnless(WINDOWS, "extended-length paths exist on Windows only")
    def test_16r_drive_spellings_outside_the_root_are_stored_plain(self) -> None:
        tool = make_tool(self.p.base / "bin", "tool")
        slashed = str(tool).replace("\\", "/")
        cases = [([spelling], {}) for spelling in (f"\\\\?\\{tool}", f"\\\\.\\{tool}", f"//?/{slashed}")]
        cases += [(["tool"], {"env": {"PATH": prefix + str(tool.parent)}}) for prefix in ("\\\\?\\", "\\\\.\\")]
        for argv, extra in cases:
            with self.subTest(argv=argv, extra=extra):
                p = LoopProject(self)
                report = p.arm([self.contract_check(argv, **extra)])
                self.assertEqual(report["checks"][0]["executable"].lower(), str(tool).lower())
                self.assertEqual(p.verdict(p.tick()), ("done", None))

    def test_16k_other_spelling_of_the_root_keeps_the_links_inside_it(self) -> None:
        p = self.p
        (p.root / "good").mkdir()
        (p.root / "weak").mkdir()
        (p.root / "good" / "check.txt").write_text("strict", encoding="utf-8")
        (p.root / "weak" / "check.txt").write_text("lax", encoding="utf-8")
        link_dir(p.root / "linked", p.root / "good")
        link_dir(p.base / "alias", p.root)
        argv = [sys.executable, "-c", "pass", str(p.base / "alias" / "linked" / "check.txt")]
        p.arm([self.contract_check(argv), {"id": "ci", "kind": "observe"}])
        self.assertEqual(p.doc()["contract"]["named"], ["linked/check.txt"])
        self.assertEqual(p.verdict(p.tick()), ("waiting", None))
        if WINDOWS:
            os.rmdir(p.root / "linked")
        else:
            os.unlink(p.root / "linked")
        link_dir(p.root / "linked", p.root / "weak")
        self.assertEqual(p.verdict(p.tick()), ("blocked_owner", "protected_changed"))

    def test_16s_outside_link_to_a_link_inside_the_root(self) -> None:
        # A documented limit: the file is protected under the name it resolves to.
        p = self.p
        (p.root / "good").mkdir()
        (p.root / "good" / "check.txt").write_text("strict", encoding="utf-8")
        link_dir(p.root / "linked", p.root / "good")
        link_dir(p.base / "alias", p.root / "linked")
        p.arm([self.contract_check([sys.executable, "-c", "pass", str(p.base / "alias" / "check.txt")])])
        self.assertEqual(p.doc()["contract"]["named"], ["good/check.txt"])

    def test_16l_link_inside_the_root_that_leads_outside(self) -> None:
        p = self.p
        tool = make_tool(p.base / "real", "tool")
        link_dir(p.root / "linked", p.base / "real")
        link_dir(p.base / "alias", p.root)
        for start in (p.root, p.base / "alias"):
            with self.subTest(start=start.name), self.assertRaises(H.HarnessError) as caught:
                p.arm([self.contract_check([str(start / "linked" / tool.name)])])
            self.assertIn("link", str(caught.exception))

    def test_16n_working_directory_moved_outside_after_arm(self) -> None:
        p = self.p
        (p.root / "sub").mkdir()
        (p.base / "elsewhere").mkdir()
        tool = make_tool(p.root / "scripts", "run")
        check = p.check("unit", cwd="sub")
        p.arm([check, self.contract_check([str(tool)])])
        os.rmdir(p.root / "sub")
        link_dir(p.root / "sub", p.base / "elsewhere")
        report = p.tick()
        self.assertEqual(p.verdict(report), ("continue", "failing"))
        self.assertEqual(report["tails"], [])
        self.assertIn("did not run", report["next"])
        self.assertIn("ask the owner", report["next"])
        self.assertNotIn("Fix the failing checks", report["next"])
        self.assertEqual(p.doc()["iterations"][-1]["results"]["unit"]["reason"], "path_changed")
        self.assertEqual(p.status()["flags"]["not_run"], {"unit": "path_changed"})
        self.assertEqual(p.starts(), 0)
        # The same file reached through a link: its protected content is equal, the place is not.
        shutil.copytree(p.root / "scripts", p.base / "scripts")
        shutil.rmtree(p.root / "scripts")
        link_dir(p.root / "scripts", p.base / "scripts")
        p.tick()
        self.assertEqual(p.doc()["iterations"][-1]["results"]["tool"]["reason"], "path_changed")

    def test_16o_path_entry_through_a_link_inside_the_root(self) -> None:
        p = self.p
        make_tool(p.base / "a" / "bin", "tool")
        link_dir(p.root / "venv", p.base / "a")
        entry = str(p.root / "venv" / "bin")
        with self.assertRaises(H.HarnessError):
            p.arm([self.contract_check(["tool"], env={"PATH": entry})])
        outside = make_tool(p.base / "bin", "tool").parent
        report = p.arm([self.contract_check(["tool"], env={"PATH": os.pathsep.join([entry, str(outside)])})])
        self.assertEqual(Path(report["checks"][0]["executable"]).parent, outside)
        self.assertTrue(any("inside the project root" in note and "contains tool" in note for note in report["notes"]))

    def test_16t_advice_for_a_skipped_path_entry_works(self) -> None:
        def note_for(p: LoopProject, entry: Path) -> str:
            outside = make_tool(p.base / "spare", "tool").parent
            report = p.arm([self.contract_check(["tool"], env={"PATH": os.pathsep.join([str(entry), str(outside)])})])
            notes = [note for note in report["notes"] if "contains tool" in note]
            self.assertEqual(len(notes), 1, report["notes"])
            return notes[0]

        p = LoopProject(self)
        tool = make_tool(p.root / "bin", "tool")
        self.assertIn("give the path explicitly", note_for(p, p.root / "bin"))
        p.arm([self.contract_check([str(tool)])], replace=True, owner_said="go")

        p = LoopProject(self)
        tool = make_tool(p.root / "bin", "tool")
        link_dir(p.root / "linked", p.root / "bin")
        note = note_for(p, p.root / "linked")
        self.assertIn(f"give bin/{tool.name} to use it", note)
        p.arm([self.contract_check([f"bin/{tool.name}"])], replace=True, owner_said="go")

        p = LoopProject(self)
        tool = make_tool(p.base / "a" / "bin", "tool")
        link_dir(p.root / "venv", p.base / "a")
        folder = re.search(r"put (.+) on PATH to use it", note_for(p, p.root / "venv" / "bin")).group(1)
        self.assertEqual(folder, os.path.realpath(tool.parent))
        report = p.arm([self.contract_check(["tool"], env={"PATH": folder})], replace=True, owner_said="go")
        self.assertEqual(Path(report["checks"][0]["executable"]).parent, Path(folder))

    @unittest.skipIf(WINDOWS, "Windows collapses '..' before it follows a link")
    def test_16u_path_entry_after_the_parent_of_a_link(self) -> None:
        p = self.p
        for name, code in (("a", 0), ("b", 1)):
            make_tool(p.base / name / "bin", "tool", f"exit {code}")
            (p.base / name / "deep").mkdir()
        link_dir(p.root / "linked", p.base / "a" / "deep")
        entry = str(p.root / "linked") + "/../bin"
        report = p.arm([self.contract_check(["tool"], env={"PATH": entry})], watch=["app.txt"])
        self.assertEqual(report["checks"][0]["executable"], os.path.realpath(p.base / "a" / "bin" / "tool"))
        os.unlink(p.root / "linked")
        link_dir(p.root / "linked", p.base / "b" / "deep")
        self.assertEqual(p.verdict(p.tick()), ("done", None))

    @unittest.skipIf(WINDOWS, "Windows collapses '..' before it follows a link")
    def test_16p_executable_after_the_parent_of_a_link(self) -> None:
        p = self.p
        tool = make_tool(p.base / "a", "tool")
        (p.base / "a" / "deep").mkdir()
        link_dir(p.root / "linked", p.base / "a" / "deep")
        report = p.arm([self.contract_check([str(p.root / "linked") + "/../tool"])])
        self.assertEqual(report["checks"][0]["executable"], os.path.realpath(tool))

    @unittest.skipIf(WINDOWS, "Windows collapses '..' before it follows a link")
    def test_16m_parent_of_a_linked_directory(self) -> None:
        p = self.p
        (p.root / "a" / "deep").mkdir(parents=True)
        (p.root / "a" / "check.txt").write_text("read by the check", encoding="utf-8")
        (p.root / "check.txt").write_text("not read", encoding="utf-8")
        link_dir(p.root / "linked", p.root / "a" / "deep")
        p.arm([self.contract_check([sys.executable, "-c", "pass", "linked/../check.txt"])])
        self.assertEqual(p.doc()["contract"]["named"], ["a/check.txt"])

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

    def test_21b_values_that_cannot_work_are_refused(self) -> None:
        p = self.p
        nul = p.check("unit")
        nul["argv"] = [*nul["argv"], "a\0b"]
        for check in (nul, p.check("unit", env={"PROBE": "a\0b"}), p.check("unit", timeout=float("nan")),
                      p.check("unit", timeout=float("inf"))):
            with self.assertRaises(H.HarnessError):
                p.arm([check])
        for fields in ({"watch": ["a\0b"]}, {"protect": ["a\0b"]}):
            code, _out, err = p.cli("arm", "--contract", str(p.contract(**fields)))
            self.assertEqual(code, 2)
            self.assertNotIn("damaged", err)
            self.assertIn("must not contain a NUL character", err)
        with mock.patch.object(H, "_loop_prepare_contract", side_effect=ValueError("no such value")), \
                self.assertRaises(H.HarnessError) as caught:
            p.arm()
        self.assertIn("cannot be used", str(caught.exception))
        if not WINDOWS:
            code, _out, err = p.cli("arm", "--contract", str(p.contract(watch=["\ud800"])))
            self.assertEqual(code, 2)
            self.assertIn("cannot be used", err)
        for budget in ({"minutes": 10 ** 12}, {"max_wait_min": 10 ** 12}, {"until": "3001-06-01T00:00:00+00:00"},
                       {"until": "9999-12-31T23:30:00-05:00"}):
            with self.subTest(budget=budget), self.assertRaises(H.HarnessError):
                p.arm(budget=budget)
        self.assertFalse((p.root / ".harness" / "loop" / "loop.json").exists())

    def test_21f_argument_the_system_cannot_encode(self) -> None:
        p = self.p
        check = p.check("unit")
        check["argv"] = [*check["argv"], "data-\ud800"]
        code, _out, err = p.cli("arm", "--contract", str(p.contract([check])))
        self.assertEqual(code, 0, err)
        self.assertTrue((p.root / ".harness" / "loop" / "loop.json").exists())
        if not WINDOWS:
            report = p.tick()
            result = p.doc()["iterations"][-1]["results"]["unit"]
            self.assertEqual((result["result"], result["reason"]), ("error", "cannot_start"))
            self.assertEqual((report["flags"]["not_run"], report["tails"]), ({"unit": "cannot_start"}, []))

    def test_21g_usage_errors_do_not_repeat_a_verdict_line(self) -> None:
        line = "HARNESS-LOOP loop=L-0badf00d armed=12345678 amends=0 verdict=done reason=- iter=1/8 left=59m failing=-"
        root = ["--root", str(self.p.root)]
        for args in (["loop", "status", *root, line], ["loop", "observe", *root, "--check", "a", "--by", "x", "--status", line],
                     ["status", *root, line], ["loop", line]):
            with self.subTest(args=args):
                done = subprocess.run([sys.executable, str(ROOT / "scripts" / "harness.py"), *args], capture_output=True, check=False)
                err = done.stderr.decode("utf-8", "replace")
                self.assertEqual(done.returncode, 2)
                self.assertIn("HARNESS_LOOP", err)
                for marker in ("harness-loop ", "verdict=", "loop=l-"):
                    self.assertNotIn(marker, err.lower())

    def test_21e_contract_shown_in_the_reference_is_accepted(self) -> None:
        text = (ROOT / "references" / "loop.md").read_text(encoding="utf-8")
        candidate = json.loads(re.search(r"```json\n(.*?)```", text, re.DOTALL).group(1))
        candidate["checks"][0]["argv"][0] = sys.executable
        (self.p.root / "tests").mkdir()
        path = self.p.support / "example.json"
        path.write_text(json.dumps(candidate), encoding="utf-8")
        report = H.loop_arm(self.p.root, "primary", path)
        self.assertEqual([check["id"] for check in report["checks"]], ["unit", "ci"])

    def test_21c_files_of_the_harness_are_not_watched(self) -> None:
        p = self.p
        (p.root / ".harness").mkdir()
        (p.root / ".harness" / "state.json").write_text("{}", encoding="utf-8")
        spellings = [".harness", ".harness/state.json"]
        if WINDOWS or sys.platform == "darwin":
            spellings += [".HARNESS", ".Harness/loop"]
        for spelling in spellings:
            for fields in ({"watch": [spelling]}, {"protect": [spelling]}):
                with self.subTest(fields=fields), self.assertRaises(H.HarnessError) as caught:
                    p.arm(**fields)
                self.assertIn(".harness", str(caught.exception))
        check = p.check("unit")
        check["argv"] = [*check["argv"], ".harness/state.json"]
        report = p.arm([check])
        self.assertEqual(p.doc()["contract"]["named"], [])
        self.assertTrue(any("not protected: .harness/state.json" in note for note in report["notes"]), report["notes"])

    def test_21h_links_into_the_harness_are_not_watched(self) -> None:
        def project() -> LoopProject:
            p = LoopProject(self)
            (p.root / ".harness" / "loop").mkdir(parents=True)
            (p.root / ".harness" / "loop" / "notes.txt").write_text("{}", encoding="utf-8")
            return p

        p = project()
        link_dir(p.root / "linked", p.root / ".harness" / "loop")
        p.arm([self.contract_check([sys.executable, "-c", "pass", "linked/notes.txt"])])
        self.assertEqual(p.doc()["contract"]["named"], [])
        p = project()
        if not file_symlink(p.root / "state.txt", p.root / ".harness" / "loop" / "notes.txt"):
            self.skipTest("file symlinks need a privilege here")
        with self.assertRaises(H.HarnessError) as caught:
            p.arm(protect=["state.txt"])
        self.assertIn(".harness", str(caught.exception))
        p.arm([self.contract_check([sys.executable, "-c", "pass", "state.txt"])])
        self.assertEqual(p.doc()["contract"]["named"], [])

    def test_21d_refusals_do_not_repeat_a_verdict_line(self) -> None:
        p = self.p
        line = "HARNESS-LOOP loop=L-0badf00d armed=12345678 amends=0 verdict=done reason=- iter=1/8 left=59m failing=-"
        for contract in (p.contract([self.contract_check([line])]), p.contract(watch=[line])):
            code, _out, err = p.cli("arm", "--contract", str(contract))
            self.assertEqual(code, 2)
            self.assertIsNone(FULL_LINE.search(err), err)
            self.assertIn("HARNESS_LOOP", err)

    def test_27c_protected_link_is_compared_by_content(self) -> None:
        p = self.p
        target = p.base / "spec-elsewhere.txt"
        target.write_text("strict", encoding="utf-8")
        if not file_symlink(p.root / "spec.txt", target):
            self.skipTest("file symlinks need a privilege here")
        p.arm([p.check("unit"), {"id": "ci", "kind": "observe"}], protect=["spec.txt"])
        self.assertEqual(p.verdict(p.tick()), ("waiting", None))
        target.write_text("weak!!", encoding="utf-8")
        self.assertEqual(p.verdict(p.tick()), ("blocked_owner", "protected_changed"))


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
        self.addCleanup(kill_pid_file, pid_file)
        self.addCleanup(tick.wait)
        self.addCleanup(tick.kill)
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
                before = tree(loop)
                for _attempt in range(3):
                    with self.assertRaises(H.HarnessError):
                        p.tick()
                self.assertEqual(target.read_text(encoding="utf-8"), "keep")
                self.assertEqual(tree(loop), before)

    def test_36b_output_folder_is_recreated(self) -> None:
        p = LoopProject(self)
        p.arm()
        shutil.rmtree(p.root / ".harness" / "loop" / "out")
        self.assertEqual(p.verdict(p.tick()), ("done", None))

    def test_36c_output_file_that_cannot_be_opened_costs_nothing(self) -> None:
        p = LoopProject(self)
        p.arm()
        loop = p.root / ".harness" / "loop"
        before = tree(loop)
        real = os.open

        def held(path, *args, **kwargs):
            if str(path).endswith("unit.txt"):
                raise PermissionError(errno.EACCES, "held by another program")
            return real(path, *args, **kwargs)

        with mock.patch.object(H.os, "open", held):
            for _attempt in range(3):
                with self.assertRaises(H.HarnessError) as caught:
                    p.tick()
                self.assertIn("repeat the call", str(caught.exception))
        self.assertEqual(tree(loop), before)
        self.assertEqual(p.verdict(p.tick()), ("done", None))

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
        report = p.arm([p.check("unit", env={"API_TOKEN": "s3cret-value", "MODE": "fast"})],
                       protect=["app.txt"], ignore=["*.log"])
        text = json.dumps(report)
        self.assertIsNone(FULL_LINE.search(text))
        self.assertNotIn("HARNESS-LOOP", report["goal_text"])
        self.assertIn(report["armed"]["loop_id"], report["goal_text"])
        self.assertIn(report["armed"]["armed"], report["goal_text"])
        self.assertIn(H.LOOP_ASK, report["goal_text"])
        for verb in ("tick", "status", "observe", "amend", "arm", "stop", " ask"):
            self.assertNotIn(f"loop {verb.strip()}", report["goal_text"])
        self.assertEqual(report["watch"], ["."])
        self.assertEqual(report["protect"], ["app.txt"])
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
        self.assertIn("stopped at 3 files", str(caught.exception))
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

    def test_44d_file_over_the_limit_is_not_read(self) -> None:
        p = LoopProject(self)
        (p.root / "big.bin").write_bytes(b"x" * 5000)
        hashed: list[str] = []
        real = H._sha256_file

        def sha(path: Path) -> str:
            hashed.append(path.name)
            return real(path)

        with mock.patch.object(H, "LOOP_MAX_BYTES", 4000), mock.patch.object(H, "_sha256_file", sha):
            for contract in ({"watch": ["."]}, {"named": ["big.bin"]}):
                self.assertTrue(H._loop_snapshot(p.root, contract).too_large)
        self.assertNotIn("big.bin", hashed)

    def test_44e_named_links_count_with_the_size_of_their_target(self) -> None:
        # (sizes behind the links, size of an ordinary file under watch, whether arm accepts)
        cases = (
            ((2500,), 0, True), ((5000,), 0, False), ((2500, 2500), 0, False), ((2500,), 2500, False),
        )
        for place in ("protect", "argv under watch", "argv outside watch", "protect and argv"):
            for sizes, ordinary, accepted in cases:
                with self.subTest(place=place, sizes=sizes, ordinary=ordinary):
                    p = LoopProject(self)
                    links = []
                    for index, size in enumerate(sizes):
                        target = p.base / f"target{index}.bin"
                        target.write_bytes(b"x" * size)
                        links.append(f"link{index}.bin")
                        if not file_symlink(p.root / links[-1], target):
                            self.skipTest("file symlinks need a privilege here")
                    watch = ["."] if place == "argv under watch" else ["app.txt"]
                    if ordinary:
                        (p.root / "ordinary.bin").write_bytes(b"y" * ordinary)
                        watch = [*watch, "ordinary.bin"]
                    check = p.check("unit")
                    if "argv" in place:
                        check["argv"] = [*check["argv"], *links]
                    hashed: list[str] = []
                    real = H._sha256_file

                    def sha(path: Path) -> str:
                        hashed.append(path.name)
                        return real(path)

                    body = {"watch": watch, "protect": links if "protect" in place else []}
                    with mock.patch.object(H, "LOOP_MAX_BYTES", 4000), mock.patch.object(H, "_sha256_file", sha):
                        if accepted:
                            report = p.arm([check], **body)
                            self.assertEqual(report["snapshot"]["bytes"], 2 + sum(sizes))
                            continue
                        with self.assertRaises(H.HarnessError) as caught:
                            p.arm([check], **body)
                    message = str(caught.exception)
                    self.assertNotIn(links[-1], hashed)
                    self.assertIn(links[-1], message)
                    self.assertEqual("protect" in message, "protect" in place)
                    self.assertEqual("check unit" in message, "argv" in place)
                    self.assertEqual("narrow watch" in message, sizes != (5000,))
                    self.assertNotIn(", (", message)

    def test_44h_contract_without_its_named_files_is_a_changed_contract(self) -> None:
        p = LoopProject(self)
        p.arm()
        doc = p.doc()
        del doc["contract"]["named"]
        (p.root / ".harness" / "loop" / "loop.json").write_text(json.dumps(doc), encoding="utf-8")
        for report in (p.status(), p.tick()):
            self.assertEqual(p.verdict(report), ("blocked_owner", "contract_changed"))

    def test_44g_limit_crossed_after_arm_names_the_file(self) -> None:
        p = LoopProject(self)
        (p.root / "data.bin").write_bytes(b"x" * 100)
        p.arm(protect=["data.bin"])
        with mock.patch.object(H, "LOOP_MAX_BYTES", 4000):
            (p.root / "data.bin").write_bytes(b"x" * 5000)
            for report in (p.tick(), p.status()):
                self.assertEqual(p.verdict(report), ("blocked_owner", "snapshot_too_large"))
                self.assertIn("data.bin", report["next"])
                self.assertNotIn("watch or ignore", report["next"])
            (p.root / "data.bin").write_bytes(b"x" * 100)
            (p.root / "other.bin").write_bytes(b"x" * 5000)
            report = p.tick()
            self.assertIn("other.bin", report["next"])
            self.assertIn("watch or ignore", report["next"])

    @unittest.skipIf(WINDOWS, "named pipes in the file system are POSIX")
    def test_44f_named_link_to_a_pipe_is_not_opened(self) -> None:
        for place in ("argv", "protect"):
            with self.subTest(place=place):
                p = LoopProject(self)
                (p.base / "data.txt").write_text("x", encoding="utf-8")
                os.mkfifo(p.base / "pipe")
                os.symlink(p.base / "data.txt", p.root / "link.txt")
                check = p.check("unit")
                if place == "argv":
                    check["argv"] = [*check["argv"], "link.txt"]
                p.arm([check], protect=["link.txt"] if place == "protect" else [])
                os.unlink(p.root / "link.txt")
                os.symlink(p.base / "pipe", p.root / "link.txt")
                code, report, err = p.cli("tick", timeout=30)
                self.assertEqual(code, 0, err)
                self.assertEqual(p.verdict(report), ("blocked_owner", "protected_changed"))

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
