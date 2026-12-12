# Project Harness 2.1.0 compatibility matrix

| Environment or check | Evidence for this version | Status |
| --- | --- | --- |
| Windows 11, Python 3.14.4 | Public tests and the development suite passed, the public tests also with TEMP and TMP set to an 8.3 spelling of the temp folder; helper console tests force cp1251 | Verified within those checks |
| Windows 11, Python 3.12.10 | Development suite passed | Verified within those checks |
| Ubuntu 26.04.1 under WSL2, Python 3.14.4 | Public tests and the development suite passed, including the POSIX process-group tests, the public tests also with TMPDIR set to a symlink | Verified in WSL2 |
| Real loop on Windows | `arm`, a failing `python -m unittest`, a fix, `done`, and `status` in a temporary project | Verified once |
| Package contents | Manifest and ZIP contents agree; two builds produce identical bytes; 20 entries | Verified |
| GitHub Actions: Windows, Ubuntu, macOS with Python 3.10 and 3.15 | The pushed candidate passed on Ubuntu and failed on Windows and macOS in one test (`test_16c`, a temp folder spelled differently from its real path); fixed since, and CI of the fixed tree has not run | Not passed yet |
| macOS (process start times through `proc_pidinfo`, process groups) | Code path exists; no local run | Unverified until CI |
| Python 3.10 | Checked by reading for 3.11+ APIs; no local interpreter | Unverified until CI |
| Python 3.11 and 3.13 | No run, locally or in CI | Unverified |
| Codex, Claude Code, Gemini, and local models following the loop section | No behavioral trial | Unverified |
| Host `/goal` with the printed goal text | Not run | Unverified |

2.1.0 adds the "Loop until verified" section to `SKILL.md`, the new `references/loop.md`, and the
helper's `loop` command. The state, check, and event schemas and the existing helper commands are
unchanged; `references/hosts.md` and `references/state-recovery.md` gain short loop notes.

See [the validation report](validation-report-2.1.0.json) for exact archive hashes,
commands, environment, timestamps, and observed test output.
