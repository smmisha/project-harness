"""Shared fixtures for the loop tests: a throwaway project and a scripted check.

Every check is `sys.executable <support>/check.py <name> ...`. The script lives
outside the project root, counts its starts in a file outside the root, takes
its behaviour from a control file outside the root, and passes or fails by the
content of `result_<name>.txt` inside the root.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from scripts import harness as H

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "harness.py"

CHECK_SCRIPT = r'''
import json, os, subprocess, sys, time
name, control, counter, root = sys.argv[1:5]


def write_pid(path, pid):
    """The pid with its start time, so that a cleanup never kills another process of that number."""
    import importlib.util
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("loop_helper", @HELPER@)
    helper = sys.modules["loop_helper"] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    start = helper._loop_proc_start(pid)[1]
    with open(path, "w", encoding="utf-8") as stream:
        stream.write("%d\n%s" % (pid, start or ""))


with open(counter, "a", encoding="utf-8") as stream:
    stream.write(name + "\n")
conf = {}
if os.path.exists(control):
    with open(control, encoding="utf-8") as stream:
        conf = json.load(stream).get(name, {})
if conf.get("env_dump"):
    with open(conf["env_dump"], "w", encoding="utf-8") as stream:
        json.dump(dict(os.environ), stream)
if conf.get("print"):
    sys.stdout.write(conf["print"])
    sys.stdout.flush()
if conf.get("print_hex"):
    sys.stdout.buffer.write(bytes.fromhex(conf["print_hex"]))
    sys.stdout.flush()
if conf.get("big"):
    line = ("x" * 99 + "\n").encode()
    sys.stdout.buffer.write(b"first line of the output\n")
    for index in range(conf["big"] // 100):
        sys.stdout.buffer.write(line)
    sys.stdout.buffer.write(b"last line of the output\n")
    sys.stdout.flush()
if conf.get("swap_out"):
    os.unlink(conf["swap_out"][0])
    os.symlink(conf["swap_out"][1], conf["swap_out"][0])
if conf.get("hard_link"):
    target, path = conf["hard_link"]
    os.unlink(path)
    os.link(target, path)
if conf.get("swap_dir"):
    import shutil
    folder, outside, moved, state = conf["swap_dir"]
    waited = time.time() + 10  # until the helper has written down the pid of this process
    while time.time() < waited:
        try:
            with open(os.path.join(root, ".harness", "loop", "loop.json"), encoding="utf-8") as stream:
                if (json.load(stream).get("run") or {}).get("pid") == os.getpid():
                    break
        except (OSError, ValueError):
            pass
        time.sleep(0.02)
    if not os.path.exists(outside):
        shutil.copytree(folder, outside)
    os.rename(folder, moved)
    os.symlink(outside, folder)
    seen = {}
    for place, _dirs, files in os.walk(outside):
        for item in files:
            with open(os.path.join(place, item), "rb") as stream:
                seen[os.path.relpath(os.path.join(place, item), outside)] = stream.read().hex()
    with open(state, "w", encoding="utf-8") as stream:
        json.dump(seen, stream)
if conf.get("flood"):
    line = ("y" * 1023 + "\n").encode()
    while True:
        sys.stdout.buffer.write(line)
for rel, content in conf.get("write", {}).items():
    if content == "<counter>":
        with open(counter, encoding="utf-8") as stream:
            content = str(len(stream.read().splitlines()))
    with open(os.path.join(root, rel), "w", encoding="utf-8") as stream:
        stream.write(content)
if conf.get("child"):
    flags = 0x08000000 if os.name == "nt" else 0
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(%d)" % conf["child"]],
        creationflags=flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    write_pid(conf["child_pid"], child.pid)
if conf.get("probe"):
    with open(conf["probe"], encoding="utf-8") as stream:
        probe_pid = int(stream.read().split()[0])
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x1000, 0, probe_pid)
        code = ctypes.c_uint32()
        alive = bool(handle) and kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)) and code.value == 259
    else:
        try:
            os.kill(probe_pid, 0)
            alive = True
        except OSError:
            alive = False
    with open(conf["probe_out"], "w", encoding="utf-8") as stream:
        stream.write("alive" if alive else "dead")
if conf.get("pid_file"):
    write_pid(conf["pid_file"], os.getpid())
if conf.get("sleep"):
    time.sleep(conf["sleep"])
result_path = os.path.join(root, "result_" + name + ".txt")
result = "pass"
if os.path.exists(result_path):
    with open(result_path, encoding="utf-8") as stream:
        result = stream.read().strip()
sys.exit(0 if result == "pass" else 1)
'''.replace("@HELPER@", repr(str(HELPER)))


class Abort(BaseException):
    """Simulates the environment killing the helper right after a write."""


def pid_alive(pid: int) -> bool:
    return bool(H._process_alive(pid))


def wait_gone(pid: int, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.05)
    return not pid_alive(pid)


def kill_pid_file(path: Path) -> None:
    """Cleanup for a check the helper should have stopped itself; the number alone may belong to another process by now."""
    try:
        pid, start = path.read_text(encoding="utf-8").split(None, 1)
        kill_process(int(pid), start.strip())
    except (OSError, ValueError):
        pass


def kill_process(pid: int, start: str | None) -> None:
    if start and H._loop_proc_start(pid) == ("ok", start):
        os.kill(pid, 9)


def tree(folder: Path) -> dict[str, bytes | None]:
    return {
        item.relative_to(folder).as_posix(): item.read_bytes() if item.is_file() else None
        for item in sorted(folder.rglob("*"))
    }


class Clock:
    """Patches the wall clock of the loop; the monotonic clock stays real."""

    def __init__(self, start: datetime | None = None):
        self.now = start or datetime.now(timezone.utc).replace(microsecond=0)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now = self.now + timedelta(**delta)


class LoopProject:
    def __init__(self, case: unittest.TestCase, name: str = "proj"):
        self.case = case
        self.base = Path(tempfile.mkdtemp(prefix="loop-test-"))
        case.addCleanup(shutil.rmtree, self.base, True)
        self.root = self.base / name
        self.root.mkdir()
        self.support = self.base / "support"
        self.support.mkdir()
        self.script = self.support / "check.py"
        self.script.write_text(CHECK_SCRIPT, encoding="utf-8")
        self.counter = self.support / "starts.txt"
        self.control_path = self.support / "control.json"
        self.conf: dict[str, Any] = {}
        (self.root / "app.txt").write_text("v0", encoding="utf-8")
        self.clock = Clock()
        patcher = mock.patch.object(H, "_loop_now", self.clock)
        patcher.start()
        case.addCleanup(patcher.stop)

    # --- the project ---------------------------------------------------
    def edit(self, text: str | None = None, rel: str = "app.txt") -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            text = path.read_text(encoding="utf-8") + "+" if path.exists() else "x"
        path.write_text(text, encoding="utf-8")

    def result(self, name: str, value: str) -> None:
        (self.root / f"result_{name}.txt").write_text(value, encoding="utf-8")

    def control(self, name: str, **conf: Any) -> None:
        self.conf[name] = conf
        self.control_path.write_text(json.dumps(self.conf), encoding="utf-8")

    def starts(self, name: str | None = None) -> int:
        if not self.counter.exists():
            return 0
        lines = self.counter.read_text(encoding="utf-8").splitlines()
        return len(lines) if name is None else lines.count(name)

    # --- contract ------------------------------------------------------
    def check(self, name: str, timeout: float = 30, **extra: Any) -> dict[str, Any]:
        argv = [sys.executable, str(self.script), name, str(self.control_path), str(self.counter), str(self.root)]
        return {"id": name, "kind": "cmd", "argv": argv, "timeout_s": timeout, **extra}

    def contract(self, checks: list[dict[str, Any]] | None = None, **fields: Any) -> Path:
        body: dict[str, Any] = {"goal": "the checks pass", "checks": checks or [self.check("unit")], "watch": ["."]}
        body.update(fields)
        path = self.support / f"contract-{len(list(self.support.glob('contract-*')))}.json"
        path.write_text(json.dumps(body), encoding="utf-8")
        return path

    # --- helper calls --------------------------------------------------
    def arm(self, checks: list[dict[str, Any]] | None = None, *, replace: bool = False,
            owner_said: str | None = None, actor: str = "primary", **fields: Any) -> dict[str, Any]:
        return H.loop_arm(self.root, actor, self.contract(checks, **fields), replace, owner_said)

    def tick(self, note: str | None = None, actor: str = "primary") -> dict[str, Any]:
        return H.loop_tick(self.root, actor, note)

    def observe(self, check: str, status: str, by: str = "ci", actor: str = "primary", **kw: Any) -> dict[str, Any]:
        return H.loop_observe(self.root, actor, check, status, by, kw.get("evidence"), kw.get("note"), kw.get("owner_said"))

    def ask(self, question: str = "Which way?", actor: str = "primary") -> dict[str, Any]:
        return H.loop_ask(self.root, actor, question)

    def amend(self, owner_said: str = "go on", actor: str = "owner", **kw: Any) -> dict[str, Any]:
        return H.loop_amend(self.root, actor, owner_said, **kw)

    def stop(self, reason: str = "enough", actor: str = "owner") -> dict[str, Any]:
        return H.loop_stop(self.root, actor, reason)

    def status(self) -> dict[str, Any]:
        return H.loop_status(self.root)

    def doc(self) -> dict[str, Any]:
        return json.loads((self.root / ".harness" / "loop" / "loop.json").read_text(encoding="utf-8"))

    def save(self, doc: dict[str, Any]) -> None:
        (self.root / ".harness" / "loop" / "loop.json").write_text(json.dumps(doc), encoding="utf-8")

    def cli(self, *args: str, env: dict[str, str] | None = None, timeout: float = 120,
            cwd: Path | None = None) -> tuple[int, Any, str]:
        environment = dict(os.environ)
        environment.pop("PYTHONUTF8", None)
        environment.setdefault("PYTHONIOENCODING", "utf-8")
        environment.update(env or {})
        completed = subprocess.run(
            [sys.executable, str(HELPER), "loop", *args, "--root", str(self.root)],
            capture_output=True, env=environment, timeout=timeout, check=False, cwd=cwd,
        )
        out = completed.stdout.decode("ascii")
        try:
            payload = json.loads(out) if out.strip() else None
        except json.JSONDecodeError:
            payload = out
        return completed.returncode, payload, completed.stderr.decode("utf-8", "replace")

    def verdict(self, report: dict[str, Any]) -> tuple[str, Any]:
        return report["verdict"], report["reason"]


@contextlib.contextmanager
def abort_after_write(count: int):
    """Raise Abort right after the count-th replace of loop.json."""
    real = H._loop_replace
    state = {"n": 0}

    def replace(source: str, target: Path) -> None:
        real(source, target)
        state["n"] += 1
        if state["n"] == count:
            raise Abort()

    with mock.patch.object(H, "_loop_replace", replace):
        yield state


def other_system(name: str = "other-system"):
    """Context: threads with this name bypass the loop lock, like a writer on another system."""
    real = H._loop_lock_byte

    def lock_byte(fd: int) -> None:
        if threading.current_thread().name == name:
            return
        real(fd)

    return mock.patch.object(H, "_loop_lock_byte", lock_byte)


def run_thread(target, name: str = "other-system") -> tuple[threading.Thread, dict[str, Any]]:
    box: dict[str, Any] = {}

    def body() -> None:
        try:
            box["result"] = target()
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            box["error"] = exc

    thread = threading.Thread(target=body, name=name, daemon=True)
    thread.start()
    return thread, box
