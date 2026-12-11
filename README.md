# Project Harness

Project Harness is a portable Agent Skill for planning, executing, continuing, recovering, verifying, and handing over multi-step projects. This repository contains the installable `2.0.7` Skill and its verified archive.

`2.0.7` changes only the optional `scripts/harness.py` helper, the helper section of
[`references/state-recovery.md`](references/state-recovery.md), and the public tests. `SKILL.md` is unchanged
from 2.0.6, and the state, check, and event schemas are unchanged.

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
  that process no longer exists; age alone never does. The new `clear-lock --nonce <nonce>` removes only such a
  lock, compares the nonce again just before removal, and records a `lock_cleared` event. `clear-lock --force`
  with the exact nonce (or, for an unreadable lock, the content hash that `lock-status` reports) is for a
  decision the user makes after checking the owner. `apply`, `recover`, and
  `status` never remove a lock; the lock error from `apply` now names both commands.
- **Release checks.** The helper's tests are now published under `tests/` together with a package consistency
  test, and a GitHub Actions workflow runs them on Windows, Ubuntu, and macOS with Python 3.10 and 3.15.

## Earlier changes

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

Copy this directory into the Skills location supported by your AI host, preserving `SKILL.md`, `VERSION`, `LICENSE`, `MANIFEST.sha256`, `agents/`, `assets/`, `references/`, `schemas/`, and `scripts/`. Alternatively, extract [`project-harness-2.0.7.zip`](release/project-harness-2.0.7.zip) and copy its `project-harness/` directory. See [`SKILL.md`](SKILL.md) for activation and workflow instructions.

Explicit invocation example:

```text
Use $project-harness to continue this project from its current state to a verified handover.
```

The Skill works without Python. For optional project-local managed state, Python 3.10+ provides a standard-library helper:

```text
python /path/to/project-harness/scripts/harness.py init --root /path/to/project --name "Project name" --skill-version 2.0.7
python /path/to/project-harness/scripts/harness.py status --root /path/to/project
python /path/to/project-harness/scripts/harness.py validate --root /path/to/project
python /path/to/project-harness/scripts/harness.py recover --root /path/to/project
python /path/to/project-harness/scripts/harness.py release-check --root /path/to/project
python /path/to/project-harness/scripts/harness.py lock-status --root /path/to/project
python /path/to/project-harness/scripts/harness.py clear-lock --root /path/to/project --nonce <nonce from lock-status>
```

The helper validates declared state and evidence. It does not prove semantic correctness, contact providers, deploy, send notifications, or authorize external actions.

## Evidence and limits

The [`2.0.7` validation report](release/validation-report-2.0.7.json) records the archive hashes and the test runs for this version: 85 public tests passed on Windows 11 and on Ubuntu 26.04.1 under WSL2, both with Python 3.14.4. See the [compatibility matrix](release/compatibility-matrix-2.0.7.md). After the merge, the [CI run on the release commit](https://github.com/smmisha/project-harness/actions/runs/48788097558) passed the same 85 tests on Windows, Ubuntu, and macOS GitHub runners with Python 3.10 and 3.15. No model-behavior evaluation was performed for 2.0.7; the change does not touch `SKILL.md`.

The [`2.0.6` validation report](release/validation-report-2.0.6.json) covers the Systematic Debugging instructions: six public package checks on Linux x86_64 with Python 3.12.14 and a read-only consistency review, without a model-behavior evaluation.

Earlier beta-snapshot model evaluations did not establish a benefit over baseline. With the 2.0.2 description, natural prompting failed to discover the Skill in all three positive beta trials and in one Claude Code check. 2.0.3 rewrites only the description as trigger-oriented text; in Claude Code with Claude Opus 5.5 subagents it was invoked in 3 of 3 natural project prompts and not invoked for 1 simple question. These are small single-model samples and should not be read as claims of reliable automatic invocation or broad host compatibility.

Licensed under [MIT](LICENSE), Copyright (c) 2026 socialmediamisha.

## Reproduce public package checks

From this repository with Python 3.10 or newer, run:

```text
python -m unittest discover -s tests -v
```

The [public tests](tests/) cover the release archive and its report ([`test_release_package.py`](tests/test_release_package.py)), the package's version, manifest, frontmatter, word limit, and local links ([`test_package_consistency.py`](tests/test_package_consistency.py)), and the helper itself: state schema, checks, fingerprints, storage, migration, recovery, console output, evidence references, and abandoned locks. They use only the Python standard library. The development workspace keeps further tests for its packaging and evaluation tools; they are not part of this repository.
