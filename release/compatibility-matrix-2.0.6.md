# Project Harness 2.0.6 compatibility matrix

| Environment or check | Evidence for this version | Status |
| --- | --- | --- |
| Linux x86_64, Python 3.12.14 | Six existing public package tests passed with no skips; includes the extracted helper init/status/validate cycle | Verified within those checks |
| Package contents | Manifest and ZIP contents agree; two builds produce identical bytes | Verified |
| Debugging instructions | Read-only consistency review against recovery, preservation, and rollback rules | Reviewed; model behavior unverified |
| Windows and macOS | No 2.0.6 run | Unverified |
| Codex, Claude Code, Gemini, and local models executing 2.0.6 | No behavioral trial or host-specific execution | Unverified |

2.0.6 adds the Systematic Debugging protocol and unexpected-failure trigger to
SKILL.md. The helper, schemas, references, and public tests are unchanged from 2.0.5.
The prior Windows and WSL2 development-suite results are historical evidence only;
they do not validate the new instructions. The full internal development suite and
regression-7/full-20-case behavioral evaluations were not run for this update.

See [the validation report](validation-report-2.0.6.json) for exact archive hashes,
commands, environment, timestamps, and observed test output.
