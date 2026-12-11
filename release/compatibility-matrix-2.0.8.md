# Project Harness 2.0.8 compatibility matrix

| Environment or check | Evidence for this version | Status |
| --- | --- | --- |
| Windows 11, Python 3.14.4 | 87 public tests passed with no skips; helper console tests force cp1251 | Verified within those checks |
| Ubuntu 26.04.1 under WSL2, Python 3.14.4 | 87 public tests passed with no skips | Verified in WSL2 |
| Locks across Windows and WSL2 on one machine | Live owner on the other side is not called abandoned; exited owner on the same side is | Verified in that setup |
| Package contents | Manifest and ZIP contents agree; two builds produce identical bytes | Verified |
| GitHub Actions: Windows, Ubuntu, macOS with Python 3.10 and 3.15 | Configured; results on the repository's Actions page | Not part of this report |
| Two WSL distributions, containers sharing a host name, Cygwin or MSYS Python | Covered by the process-table rule; no run | Unverified |
| Two computers with the same host name sharing the project folder | Cannot be told apart | Known limitation |
| Codex, Claude Code, Gemini, and local models executing 2.0.8 | No behavioral trial or host-specific execution | Unverified |

2.0.8 changes only the optional helper's abandoned-lock rule and its section of
`references/state-recovery.md`. `SKILL.md` and the schemas are unchanged from 2.0.7; no model-behavior
evaluation was run.

See [the validation report](validation-report-2.0.8.json) for exact archive hashes,
commands, environment, timestamps, and observed test output.
