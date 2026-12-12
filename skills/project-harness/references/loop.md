# Loop until verified

Use this for work that continues until a checkable condition holds. The helper commands are `python scripts/harness.py loop <verb> --root <project>`; the helper keeps its files in `<project>/.harness/loop/`.

## Contract

Pass JSON to `loop arm --contract <file>`; `goal`, `checks` and `watch` are required:

```json
{"goal": "The tests pass",
 "checks": [{"id": "unit", "kind": "cmd", "argv": ["python", "-m", "pytest", "-q"], "cwd": ".", "timeout_s": 60, "env": {"MODE": "ci"}},
            {"id": "ci", "kind": "observe", "owner_go": false}],
 "watch": ["."], "ignore": ["*.log"], "protect": ["tests"],
 "budget": {"minutes": 60},
 "autonomy": {"allowed": ["edit src"], "ask": ["add a dependency"]}}
```

- `goal`: one sentence in the owner's words.
- `checks`: 1 to 20. A `cmd` check needs `argv`; `cwd` lies inside the root, `timeout_s` defaults to 60. Name a command that exists on this system (`python3` where there is no `python`). An `observe` check is reported by whoever saw it; `owner_go: true` means it is not run without the owner's word.
- `watch`: files and folders whose content is the project state.
- `ignore`: extra names and patterns to skip. Always skipped: `.git`, `.harness`, `node_modules`, `.venv`, `venv`, `.tox`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `*.pyc`, `*.pyo`. Add other environments, caches, build folders.
- `protect`: what may not change without the owner: test sources and the configuration behind the checks. If checks write files into the same folder, protect the files by name instead. Patterns in `ignore` do not apply inside `protect`.
- `budget`: `max_iterations` (8), `minutes` (60) or `until` (`2026-12-12T07:00:00+02:00` or local `HH:MM`), `tick_budget_s` (90), `max_wait_min` (30), `reassess_at` (3), `ask_at` (5; 0 turns it off).
- `autonomy`: what may be done unasked and what needs a question. The helper does not enforce it.

A `cmd` check is local, repeatable, without external effects, finishes within `tick_budget_s` and leaves no background processes; anything else is `observe`. Never put secrets in `env`: values are stored in plain text.

`arm` finds each executable once and stores its full path. On Windows an executable outside the root on a UNC or device path is refused, and a `PATH` entry there is skipped. The rest is looked up in the file system; on a mapped drive or a network mount that is network traffic and may wait.

`arm` runs nothing. It prints the resolved contract, the command card and the text for a host goal. Show this to the owner and wait for their yes.

## Verdicts

| Verdict | Action |
|---|---|
| `continue` | Do what `next` says. |
| `reassess` | Stop editing that branch, reassess assumptions, then tick with `--note "<new hypothesis>"`. |
| `waiting` | See Waiting below. |
| `blocked_owner` | End the turn and ask the question in `next`. Make no loop calls until the user replies. After `changed_after_done` the loop is over. |
| `done` | Stop and report. It supports `locally_verified` at most. |
| `budget_exhausted`, `stalled`, `stopped` | Final. Stop and report. |

`--owner-said` takes the verbatim user message that arrived after the verdict and names that action. Earlier requests and the goal text do not count. The helper cannot verify it; it is a record for the owner, not a protection.

## Command card

`arm` and `status` print the exact commands for this loop, including how long the host must allow one `loop tick` call. `amend`, `stop` and `arm --replace` are marked owner only: use them only when the owner has answered.

Take the loop's state from `loop status`, not from memory. While a loop is unfinished, run it first after compaction or resume.

## Errors you fix yourself

Follow the hint once:

- `arm` refuses the contract's shape: correct the named field and repeat. Each new message is a new error.
- `reassess` without a note: repeat the tick with `--note`.
- `observe` before a finished iteration: call `loop tick` first.
- busy lock: repeat the call.
- another command's write in the loop file: run `loop status`; for `arm --replace` of the same loop, repeat the call.
- a tick killed by the host: repeat it with the time limit from the card.

If it fails again, says to ask the owner, or is denied, report and ask as for a blocked verdict.

`orphan_process` means a recorded pid is alive but not identified. Never stop it yourself: the owner checks it, ends it if it is the check, and says when it is gone; then repeat the call. If `next` says that the run record is not one the helper writes, repeating does not help: the owner stops the loop or has a new one armed.

## Waiting

`next` prints the wait deadline. Wait with a background command or host timer no longer than that, not by repeating `tick`. When the result arrives, call `observe`; if nothing arrives by then, call `tick`.

## Without the helper

When Python execution is unavailable from the start, keep the contract in the conversation, count iterations against its budget, and call the result self-counted. It does not meet a goal that names a loop ID. After `arm`, never switch to counting yourself.

## Unattended work

The host must run in automatic mode or have the calls below pre-allowed. An absolute `until` is advisable, so the loop ends at a known time. Prefer several small checks over one large one, so failures can change. Raise `ask_at` if the owner agrees. Run the first tick with the owner present, so `watch_unstable` shows at once.

## What the helper guarantees

**Helper:** runs the recorded commands and reads their exit codes; stops their processes on timeout, on the output limit, after they finish, and on Windows when the helper is killed; counts iterations and time; binds `done` to an unchanged snapshot; detects a changed contract or protected file, a repeated state and a change after `done`; refuses to run a foreign or changed contract or to overwrite another command's write; refuses links in its loop folder and files there that have a second name (a hard link).

**Instruction only:** owner approval of the contract; the allowed actions; `--owner-said`; not editing loop files or composing a verdict line; returning when a wait ends. An executor with file access can rewrite `loop.json` and the log; neither is an anchor. The owner's anchor is the loop ID and `armed` value in a goal text they set themselves; it catches only a replaced contract or a restarted loop.

**Not detected:** weakened checks outside `protect`; new files in protected folders (listed in `protect_added`); modules shadowing a tool in the check's folder; code in skipped trees; planted bytecode or caches; content behind links (a file reached through an outside link to a link inside the root is protected under its resolved name); files that `argv` passes as arguments by a network path or in `.harness`; on POSIX, a link inside the root that an argument crosses before `..`, pointed elsewhere after `arm` (the file it named at `arm` stays protected); the environment of the `loop tick` call; an edit reverted within one check run; clocks set back; flaky checks; side effects of the commands. On POSIX, a descendant in its own process group or session (`timeout` without `--foreground`, shells with job control); a check started a moment before the helper was killed, possibly unrecorded and then out of reach of loop commands; any other check that outlives a killed helper: until the next writing loop command, or, with a changed or foreign contract, until stopped by hand; `stop` prints its pid. `kill_incomplete` marks a process not gone two seconds after a forced stop; `not_run` names failing checks that have no output of their own: the executable or the working directory is missing or moved, the start was refused, or the run was interrupted; there is nothing to fix in the code for them. On Windows, a helper killed while starting a check may leave it suspended; `job_unavailable` means Windows could not group the check's processes, so descendants may survive; if the helper is killed then, the next writing loop command ends the check without waiting for it and without `kill_incomplete`. A `stop` or `arm --replace` from another system (Windows and WSL) within milliseconds of another write may take effect tenths of a second later or lose that write; they report success only after re-reading their own write.

**Host:** permissions, goals and waiting. A goal does not change the permission mode. Pre-allow only `loop tick`, `loop status`, `loop observe` and `loop ask`, never `loop arm` or `loop amend`: a pre-allowed helper call passes approval on to the contract's commands.

Results of `observe` checks are reported, not run: the report then says `includes_reported`. Output in `out/` and tails are raw, may hold secrets, and are not evidence for `record-check`.

A `.harness/` folder that holds only `loop/` does not mean managed depth.

## Host goal adapter

Claude Code and Codex CLI have a `/goal` command. Give the user the goal text that `arm` and `status` print; you cannot set a goal yourself. A turn started by a goal is not the user's reply. After `arm --replace`, and after the user answers a question the loop stopped for, ask the user to set the goal again from `loop status`. Changing the goal or the checks needs a new contract on the user's word. Quote the helper's verdict line verbatim in your answer.
