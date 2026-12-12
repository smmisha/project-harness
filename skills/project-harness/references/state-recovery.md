# Managed state and recovery

Read this reference for multi-session work, durable coordination across executors, traceability, or an unfinished operation. Short safe work, including a bounded independent delegation, remains `compact` when its artifacts suffice for recovery and no other managed trigger applies; it does not need `.harness/`. A `.harness/` folder that holds only `loop/` belongs to a [verification loop](loop.md) and does not mean managed depth.

## Project-local records

Managed work uses `.harness/state.json` for current obligations and `.harness/events.jsonl` for the event log. Each successful helper `apply` also preserves the previous full state under `.harness/history/state-rev-<revision>.json`, so a removed or revised requirement can be inspected by content. Preserve these snapshots with the project; do not treat an event label as a reconstructable state. Evidence belongs under `.harness/evidence/` or in an authorized protected system. Project facts never belong in the installed Skill directory.

The current record includes the stage, active scope, active requirements and decisions, active tasks, current checks, open operations, active source dependencies, risks, permissions, blockers, and one next action. Detailed SPEC, architecture, roadmap, and logs remain separate files referenced from state.

History retains closed errors, removed requirements, cancelled attempts, and decision changes. A historical failure does not block release unless an active dependency still points to it.

## Single writer and proposals

Use one canonical-state writer. Workers return artifacts and proposed state changes under `.harness/proposals/` when durable proposals are useful. The writer reconciles them against the current revision.

The optional helper applies changes with expected-revision compare-and-swap, a local lock, validation, and atomic replacement. A revision conflict requires rereading and reconciliation. Do not force overwrite. Investigate a leftover lock through its owner and actual files; age alone does not prove abandonment.

A leftover `.harness/.lock` blocks every state write; `loop` commands use their own lock (see [the loop reference](loop.md)). `lock-status` reports the lock's owner, pid, host, nonce, age, whether it was written on this host and in the same process table, and whether the owner process still runs. WSL and Windows, like containers, can report the same host name while numbering processes separately, so the lock also records its process table. It counts as abandoned only when it was written on this host, in this process table, and that process no longer exists there. A lock that does not record its process table (written by helper 2.0.7 or older) is never called abandoned. The same holds for a lock left by a WSL distribution or container that has since restarted, because its process table has a new name; such a lock needs the user's decision and `--force`. Two different computers with the same host name that share the project folder cannot be told apart; this is a known limitation. `clear-lock --nonce <nonce>` removes only an abandoned lock, compares the nonce again just before removal, and records a `lock_cleared` event. A lock from another host or process table, a running owner, or an unreadable lock is never cleared automatically; `clear-lock --force` with the exact nonce (or the content hash that `lock-status` reports for an unreadable lock) is used only on the user's instruction after the owner was checked. `apply`, `recover`, and `status` never remove a lock.

## Operations

Use `not_started`, `in_progress`, `succeeded`, `failed`, `unknown`, and `cancelled`. A consequential operation also has a stable intended-effect ID. `failed` means a negative outcome was established. A timeout or lost response normally means `unknown` until the effect is inspected.

Before retrying `unknown`, use a read-only provider check, a receipt, or the same supported idempotency key. Otherwise keep the dependent branch blocked. A later confirmed attempt for the same intended effect may close the active blocker while the earlier failure remains in history.

## Recovery sequence

1. Reconcile state with files, processes, logs, evidence, deployed state, and external receipts that are actually accessible.
2. Classify every open operation from observations rather than the previous claim.
3. Preserve correct partial work and independent current checks.
4. Identify the smallest damaged or unfinished dependency set.
5. Continue from the first admissible step and rerun only affected checks plus justified integration checks.

If the effect cannot be established safely, stop that branch and return a continuation record. Do not reset the project to its last commit or delete partial data as a generic recovery action.

## Helper boundary

The helper validates record shape, explicit dependencies, hashes, revisions, and release gates. `release-check` requires final verification or handover stage, an explicit release-ready result, at least one active required requirement, and current passed coverage. `record-check` accepts a `passed` check only when each local evidence reference names an existing regular file inside the project root (text after `#` is ignored; `http` and `https` links are not checked), and `release-check` reports missing evidence the same way. `validate` does not check evidence files, so existing states keep loading. The state commands do not inspect a remote provider, terminate processes, retry an operation, prove evidence truth, or authorize release. Only `loop` commands start and stop the commands of a loop contract (see [the loop reference](loop.md)).
