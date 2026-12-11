# Project Harness 2.0.7 compatibility matrix

| Environment or check | Evidence for this version | Status |
| --- | --- | --- |
| Windows 11, Python 3.14.4 | 85 public tests passed with no skips; helper console tests force cp1251 | Verified within those checks |
| Ubuntu 26.04.1 under WSL2, Python 3.14.4 | 85 public tests passed with no skips | Verified in WSL2 |
| Package contents | Manifest and ZIP contents agree; two builds produce identical bytes | Verified |
| macOS | No local run; CI workflow configured but not yet run | Unverified |
| Python 3.10 and 3.15 | Configured in the CI workflow only | Unverified |
| Native Linux outside WSL2 | No run | Unverified |
| Codex, Claude Code, Gemini, and local models executing 2.0.7 | No behavioral trial or host-specific execution | Unverified |

2.0.7 changes the optional helper: ASCII-escaped console output, evidence files checked by
`record-check` and `release-check`, and `lock-status`/`clear-lock` for abandoned locks. `SKILL.md`
and the schemas are unchanged from 2.0.6; no model-behavior evaluation was run.

See [the validation report](validation-report-2.0.7.json) for exact archive hashes,
commands, environment, timestamps, and observed test output.
