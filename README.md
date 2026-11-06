# Project Harness

Project Harness is a portable Agent Skill for planning, executing, continuing, recovering, verifying, and handing over multi-step projects. This repository contains the installable `2.0.6` Skill and its verified archive.

`2.0.6` adds the Systematic Debugging protocol from the user's saved Gemini Skill:
isolate the failure, form one evidence-based hypothesis, test it, and make a minimal repair.
Unexpected check or execution failures activate the protocol before another repair is attempted.
After two unsuccessful repairs of the same defect, stop patching that branch and reassess it.
Unknown external outcomes still require reconciliation, and reversal is limited to the agent's own
isolated repair edits when safe and authorized. The optional helper and its schemas are unchanged.

## Earlier changes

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

Copy this directory into the Skills location supported by your AI host, preserving `SKILL.md`, `VERSION`, `LICENSE`, `MANIFEST.sha256`, `agents/`, `assets/`, `references/`, `schemas/`, and `scripts/`. Alternatively, extract [`project-harness-2.0.6.zip`](release/project-harness-2.0.6.zip) and copy its `project-harness/` directory. See [`SKILL.md`](SKILL.md) for activation and workflow instructions.

Explicit invocation example:

```text
Use $project-harness to continue this project from its current state to a verified handover.
```

The Skill works without Python. For optional project-local managed state, Python 3.10+ provides a standard-library helper:

```text
python /path/to/project-harness/scripts/harness.py init --root /path/to/project --name "Project name" --skill-version 2.0.6
python /path/to/project-harness/scripts/harness.py status --root /path/to/project
python /path/to/project-harness/scripts/harness.py validate --root /path/to/project
python /path/to/project-harness/scripts/harness.py recover --root /path/to/project
python /path/to/project-harness/scripts/harness.py release-check --root /path/to/project
```

The helper validates declared state and evidence. It does not prove semantic correctness, contact providers, deploy, send notifications, or authorize external actions.

## Evidence and limits

The [`2.0.6` validation report](release/validation-report-2.0.6.json) records the current archive hashes and the six public package checks run on Linux x86_64 with Python 3.12.14. See the [compatibility matrix](release/compatibility-matrix-2.0.6.md). The protocol was reviewed for consistency with recovery and rollback rules; no model-behavior evaluation or Windows/macOS run was performed for 2.0.6.

Historical evidence for the unchanged helper remains in the [`2.0.5` validation report](release/validation-report-2.0.5.json): 112 development tests passed on Windows 11 with one expected symlink privilege skip; 112 passed without skips on Ubuntu under WSL2. Those runs do not verify the new 2.0.6 instructions.

Earlier beta-snapshot model evaluations did not establish a benefit over baseline. With the 2.0.2 description, natural prompting failed to discover the Skill in all three positive beta trials and in one Claude Code check. 2.0.3 rewrites only the description as trigger-oriented text; in Claude Code with Claude Opus 5.5 subagents it was invoked in 3 of 3 natural project prompts and not invoked for 1 simple question. These are small single-model samples and should not be read as claims of reliable automatic invocation or broad host compatibility.

Licensed under [MIT](LICENSE), Copyright (c) 2026 socialmediamisha.

## Reproduce public package checks

From this repository with Python 3.10 or newer, run:

```text
python -m unittest discover -s tests -v
```

The six [public tests](tests/test_release_package.py) verify the current version's manifest and ZIP bytes, the report hash, a packaged helper init/status/validate cycle, and the three fixed helper regressions. They use only the Python standard library. The 112-test development suite used additional internal historical fixtures and is not included here; its count is recorded as historical validation evidence, not represented as independently reproducible from this repository.
