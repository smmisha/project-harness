# Project Harness 2.1.0 compatibility matrix

| Environment or check | Evidence for this version | Status |
| --- | --- | --- |
| Windows 11, Python 3.14.4 | Public tests and the development suite passed, the public tests also with TEMP and TMP set to an 8.3 spelling of the temp folder; helper console tests force cp1251 | Verified within those checks |
| Windows 11, Python 3.12.10 | Development suite passed | Verified within those checks |
| Ubuntu 26.04.1 under WSL2, Python 3.14.4 | Public tests and the development suite passed, including the POSIX process-group tests, the public tests also with TMPDIR set to a symlink | Verified in WSL2 |
| Real loop on Windows | `arm`, a failing `python -m unittest`, a fix, `done`, and `status` in a temporary project | Verified once |
| Package contents | Manifest and ZIP contents agree; two builds produce identical bytes; 20 entries | Verified |
| GitHub Actions: Windows, Ubuntu, macOS runners with Python 3.10 and 3.15 | 236 public tests passed in all six jobs on the release commit `4d95915`, with 10 skipped on Windows and 11 on Ubuntu and macOS (Python 3.10.11 on Windows and macOS, 3.10.22 on Ubuntu, 3.15.2 on all three) | Verified in CI |
| Python 3.11 and 3.13 | No run, locally or in CI | Unverified |
| Linux outside WSL2 on a local machine, and macOS on a local machine | No run; covered only by the CI runners | Unverified locally |
| Codex, Claude Code, Gemini, and local models following the loop section | No behavioral trial | Unverified |
| Host `/goal` with the printed goal text | Not run | Unverified |

2.1.0 adds the "Loop until verified" section to `SKILL.md`, the new `references/loop.md`, and the
helper's `loop` command. The state, check, and event schemas and the existing helper commands are
unchanged; `references/hosts.md` and `references/state-recovery.md` gain short loop notes.

See [the validation report](validation-report-2.1.0.json) for exact archive hashes,
commands, environment, timestamps, and observed test output.
