# Project Harness

Project Harness is a Skill that takes a small project from a request to a verified handover: an app, a command-line tool, a script with tests, a website, a bot, a game, a report, or a set of documents. It covers requirements, planning, implementation, running tests, verification, handover, and resuming interrupted work.

## What you get

- **Work sized to the task.** A small, low-risk task stays light. Longer work that spans sessions can keep its state in the project folder.
- **Exact statuses.** Planned, started, done, and verified are different things. At handover Claude says what exists, what was actually run, what was not verified, and which limits apply.
- **Systematic debugging.** An unexpected failure is isolated, explained by one hypothesis, tested, and repaired minimally. After two failed repairs of the same defect, the approach is reassessed.
- **A loop until the checks pass.** You agree a goal, the checks that decide it, the files that must not change, and a budget. The loop stops when the checks pass, the budget runs out, or your decision is needed.

## How to use it

Ask for a whole project in your own words, for example "build a tool with tests", "bring it to a verified result", or "continue the project". In Claude Code you can also call it directly:

```text
/project-harness:project-harness
```

It is not meant for single questions or one-line edits.

## What it runs, reads, and stores

- The Skill itself is text instructions. It adds no hooks, MCP servers, or background processes.
- It includes one optional helper, `scripts/harness.py`. It needs Python 3.10 or newer, uses only the standard library, and installs nothing. The Skill also works without it.
- The helper keeps project state in a `.harness` folder inside your project.
- The helper makes no network requests and collects no telemetry. It writes the computer's name into the state lock file while a lock is held, and a hash that includes it into the loop file, to tell machines apart. Both files stay in your project.
- The loop runs the check commands that were recorded for your project, such as your test command. As in a terminal, those commands inherit your environment variables, and they can do whatever such a command can do, including using the network. Review the commands before you agree to a loop.
- Output of those commands is stored in `.harness/loop/out/` and may contain anything they print, secrets included. The helper adds a `.gitignore` to `.harness/loop/` so that Git skips it.

## Limits

- The helper checks recorded state and evidence. It does not prove that the result is correct, and it does not authorize deployments, messages, or other external actions.
- The public helper tests pass on Windows, Ubuntu, and macOS with Python 3.10 and 3.15. How well models follow the instructions in this version was not measured, and earlier small evaluations did not show a benefit over working without the Skill.

Licensed under MIT, Copyright (c) 2026 socialmediamisha.
