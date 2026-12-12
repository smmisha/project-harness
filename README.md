# Project Harness

Project Harness is a portable Agent Skill for planning, executing, continuing, recovering, verifying, and handing over multi-step projects. This repository contains the installable `2.1.0` Skill and its verified archive.

`2.1.0` adds a loop that keeps working until the agreed checks pass. `SKILL.md` gains a short "Loop until
verified" section, the new [`references/loop.md`](references/loop.md) describes it, and the optional helper
gains one command, `loop`, with seven verbs: `arm`, `tick`, `observe`, `ask`, `amend`, `stop`, and `status`. The
state, check, and event schemas and the existing helper commands are unchanged; the loop keeps its own files
in `.harness/loop/` and never touches managed state.

- **Contract.** Before the first change the agent and the user agree a goal, the checks that decide it, the
  files the agent may not change (the tests and configuration behind those checks), a budget (by default 8
  iterations and 60 minutes), and what may be done unasked. `loop arm` records it and runs nothing; the user
  sees it and says yes.
- **Ticks and verdicts.** Each `loop tick` runs the recorded commands on an unchanged snapshot of the watched
  files and prints one verdict: `continue`, `reassess`, `waiting`, `blocked_owner`, `done`, `budget_exhausted`,
  `stalled`, or `stopped`, with one exact next action. `done` needs every check to pass on one snapshot that
  did not change while they ran, and supports `locally_verified` at most. An `observe` check passes when
  someone reports that it passed: it counts as a reported result (`includes_reported`), not as a check the helper ran.
- **Processes.** Each check runs with a time limit and an output limit. On Windows its whole process tree runs
  in a job object and is ended on timeout, after it finishes, and when the helper itself is killed, unless
  Windows cannot create the job (flag `job_unavailable`), in which case descendants may survive; on POSIX its
  process group is ended the same way, except when the helper is killed.
- **What it guarantees and what it does not.** The helper runs only the recorded commands, counts iterations
  and time, binds `done` to an unchanged snapshot, and detects a changed contract, changed protected files, a
  repeated state, and a change after `done`. It cannot establish that the user approved the contract, cannot
  stop an agent with file access from rewriting the loop file, and does not notice weakened checks outside the
  protected files, flaky checks, or side effects of the commands. The full list is in
  [`references/loop.md`](references/loop.md).
- **Hosts.** A loop starts only when the Skill is engaged: name it, or ask in words from its description, such
  as "bring it to a verified result". Repeating turns is the host's job: in Claude Code and Codex CLI the user
  can set `/goal` with the text that `loop arm` prints; without such a mechanism each turn runs one step. A goal
  does not change the permission mode. Pre-allow only `loop tick`, `loop status`, `loop observe`, and
  `loop ask`, never `loop arm` or `loop amend`. Check output in `.harness/loop/out/` may hold secrets.

No model-behavior evaluation was run for 2.1.0: how agents follow the new section is not measured. The tests
ran on Windows 11 and on Ubuntu 26.04.1 under WSL2. There was no local macOS run: macOS and Python 3.10 and 3.15 are
exercised only by the CI workflow.

## Earlier changes

`2.0.8` fixes one defect in the optional `scripts/harness.py` helper and updates the lock section of
[`references/state-recovery.md`](references/state-recovery.md). `SKILL.md` and the state, check, and event
schemas are unchanged from 2.0.7.

- **Locks across Windows and WSL.** In 2.0.7, `clear-lock` without `--force` could remove a lock that a
  running process still held, when that process ran on the other side of Windows and WSL. Both report the same
  host name but number their processes separately, so the helper looked up the owner's pid in the wrong process
  table, found nothing, and called the lock abandoned; the owner then failed with "state lock disappeared before
  release". A new lock now records its process table (`process_table`), and `lock-status` adds
  `same_process_table` and `local_process_table`. A lock counts as abandoned only when it was written on this
  host, in this process table, and its owner pid no longer exists there. A lock from another process table, or
  one without the field (written by 2.0.7 or older), reports `owner_alive: null` and `abandoned: false`, and
  `clear-lock` refuses it without `--force` and names the reason. Existing `lock-status` keys keep their
  meaning, and older helpers read the new lock file unchanged. Two different computers with the same host name
  that share the project folder still cannot be told apart.

`2.0.7` changed only the optional `scripts/harness.py` helper, the helper section of
[`references/state-recovery.md`](references/state-recovery.md), and the public tests. `SKILL.md` was unchanged
from 2.0.6, and the state, check, and event schemas were unchanged.

- **Console output.** Every helper command now prints JSON with non-ASCII characters escaped. Before, a state
  containing a character outside the console code page (for example `→` on a Windows cp1251 console)
  crashed `status`, and crashed `apply` after the new revision had already been written, so a retry hit a
  revision conflict. Parsed output values are the same; state, history, and event files are still UTF-8.
- **Stricter evidence.** `record-check` now rejects a `passed` check when a local `evidence_refs` entry does not
  name an existing regular file inside the project root. Text after `#` is ignored, `http` and `https` links are
  not checked, and absolute paths, `..`, and symlinks are rejected. A rejected record writes nothing.
  `release-check` reports the same problems for current passed checks, which then no longer cover their
  requirements. `validate` and `apply` do not check evidence files, so existing states keep loading and
  validating.
- **Abandoned locks.** `lock-status` now also reports the lock's age, whether it was written on this host, and
  whether its owner process still runs. A lock counts as abandoned only when it was written on this host and
  that process no longer exists; age alone never does. Across Windows and WSL this rule was wrong; see
  2.0.8. The new `clear-lock --nonce <nonce>` removes only such a
  lock, compares the nonce again just before removal, and records a `lock_cleared` event. `clear-lock --force`
  with the exact nonce (or, for an unreadable lock, the content hash that `lock-status` reports) is for a
  decision the user makes after checking the owner. `apply`, `recover`, and
  `status` never remove a lock; the lock error from `apply` now names both commands.
- **Release checks.** The helper's tests are now published under `tests/` together with a package consistency
  test, and a GitHub Actions workflow runs them on Windows, Ubuntu, and macOS with Python 3.10 and 3.15.

`2.0.6` adds the Systematic Debugging protocol from the user's saved Gemini Skill:
isolate the failure, form one evidence-based hypothesis, test it, and make a minimal repair.
Unexpected check or execution failures activate the protocol before another repair is attempted.
After two unsuccessful repairs of the same defect, stop patching that branch and reassess it.
Unknown external outcomes still require reconciliation, and reversal is limited to the agent's own
isolated repair edits when safe and authorized. The optional helper and its schemas are unchanged.

`2.0.4` fixed two correctness bugs in the optional `scripts/harness.py` helper, found by an independent
review of the installed 2.0.3 skill: `release_issues()` ignored a check's `required` flag entirely, so a
failed required check was invisible to `release-check` whenever another, non-required check covered the
same requirement; and `_check_issues()` only enforced the check-v2 schema's required fields when a check's
status was `passed`, so a bare `{id, status: planned}` record passed validation and an explicit
`requirement_ids: null` crashed with `TypeError` instead of producing a validation message.

`2.0.5` goes further: a systematic field-by-field audit of `validate_state()` and `_check_issues()` against
the project's own `schemas/state-v2.schema.json` and `schemas/check-v2.schema.json` found 12 places where
an input the schema declares invalid was silently accepted (malformed ID patterns, unexpected extra fields,
extra container keys, untyped `extensions`/`legacy`, missing pattern/minLength/uniqueItems enforcement on
list fields, and non-scalar `environment` values). A second-pass review also found that list or object
values in enum and reference fields crashed the validator with `TypeError`; those now produce a validation
issue. All cases are covered by regression tests; `SKILL.md` is unchanged in both releases.

## Install

Copy this directory into the Skills location supported by your AI host, preserving `SKILL.md`, `VERSION`, `LICENSE`, `MANIFEST.sha256`, `agents/`, `assets/`, `references/`, `schemas/`, and `scripts/`. Alternatively, extract [`project-harness-2.1.0.zip`](release/project-harness-2.1.0.zip) and copy its `project-harness/` directory. See [`SKILL.md`](SKILL.md) for activation and workflow instructions.

Explicit invocation example:

```text
Use $project-harness to continue this project from its current state to a verified handover.
```

The Skill works without Python. For optional project-local managed state, Python 3.10+ provides a standard-library helper:

```text
python /path/to/project-harness/scripts/harness.py init --root /path/to/project --name "Project name" --skill-version 2.1.0
python /path/to/project-harness/scripts/harness.py status --root /path/to/project
python /path/to/project-harness/scripts/harness.py validate --root /path/to/project
python /path/to/project-harness/scripts/harness.py recover --root /path/to/project
python /path/to/project-harness/scripts/harness.py release-check --root /path/to/project
python /path/to/project-harness/scripts/harness.py lock-status --root /path/to/project
python /path/to/project-harness/scripts/harness.py clear-lock --root /path/to/project --nonce <nonce from lock-status>
python /path/to/project-harness/scripts/harness.py loop status --root /path/to/project
```

The helper validates declared state and evidence. It does not prove semantic correctness, contact providers, deploy, send notifications, or authorize external actions.

## Evidence and limits

The [`2.1.0` validation report](release/validation-report-2.1.0.json) records the archive hashes and the local test runs on Windows 11 and on Ubuntu 26.04.1 under WSL2, including a real loop run on Windows. See the [compatibility matrix](release/compatibility-matrix-2.1.0.md). After the merge, the [CI run on the release commit](https://github.com/smmisha/project-harness/actions/runs/48978786242) passed the 236 public tests on Windows, Ubuntu, and macOS GitHub runners with Python 3.10 and 3.15. No model-behavior evaluation was performed for 2.1.0.

The [`2.0.8` validation report](release/validation-report-2.0.8.json) records the archive hashes, the local test runs on Windows 11 and on Ubuntu 26.04.1 under WSL2, and a run of the lock rule with live and exited owners on both sides of Windows and WSL. See the [compatibility matrix](release/compatibility-matrix-2.0.8.md). The CI workflow runs the public tests on Windows, Ubuntu, and macOS with Python 3.10 and 3.15 for every push and pull request; its results are on the repository's Actions page. No model-behavior evaluation was performed for 2.0.8; that change did not touch `SKILL.md`.

The [`2.0.7` validation report](release/validation-report-2.0.7.json) covers the helper hardening; after the merge, the [CI run on the 2.0.7 release commit](https://github.com/smmisha/project-harness/actions/runs/48788097558) passed its 85 public tests on all three CI systems.

The [`2.0.6` validation report](release/validation-report-2.0.6.json) covers the Systematic Debugging instructions: six public package checks on Linux x86_64 with Python 3.12.14 and a read-only consistency review, without a model-behavior evaluation.

Earlier beta-snapshot model evaluations did not establish a benefit over baseline. With the 2.0.2 description, natural prompting failed to discover the Skill in all three positive beta trials and in one Claude Code check. 2.0.3 rewrites only the description as trigger-oriented text; in Claude Code with Claude Opus 5.5 subagents it was invoked in 3 of 3 natural project prompts and not invoked for 1 simple question. These are small single-model samples and should not be read as claims of reliable automatic invocation or broad host compatibility.

Licensed under [MIT](LICENSE), Copyright (c) 2026 socialmediamisha.

## Reproduce public package checks

From this repository with Python 3.10 or newer, run:

```text
python -m unittest discover -s tests -v
```

The [public tests](tests/) cover the release archive and its report ([`test_release_package.py`](tests/test_release_package.py)), the package's version, manifest, frontmatter, word limit, and local links ([`test_package_consistency.py`](tests/test_package_consistency.py)), and the helper itself: state schema, checks, fingerprints, storage, migration, recovery, console output, evidence references, abandoned locks, and the loop (`test_loop_*.py`). They use only the Python standard library. The development workspace keeps further tests for its packaging and evaluation tools; they are not part of this repository.
