#!/usr/bin/env python3
"""Optional standard-library helper for Project Harness managed state."""

from __future__ import annotations

import argparse
import copy
import errno
import fnmatch
import hashlib
import json
import math
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable


SCHEMA_VERSION = "2.0"
STAGES = {
    "sketch_clarify",
    "spec",
    "design",
    "roadmap_tasks",
    "implementation",
    "verification",
    "handover_launch",
}
RESULT_STATUSES = {
    "in_progress",
    "blocked",
    "implemented",
    "locally_verified",
    "ready_for_review",
    "ready_for_release",
    "released",
    "externally_accepted",
}
CHECK_STATUSES = {
    "planned",
    "running",
    "passed",
    "failed",
    "blocked",
    "skipped",
    "not_applicable",
    "stale",
}
OPERATION_STATUSES = {
    "not_started",
    "in_progress",
    "succeeded",
    "failed",
    "unknown",
    "cancelled",
}
COLLECTION_PREFIXES = {
    "requirements": "REQ-",
    "decisions": "DEC-",
    "tasks": "TASK-",
    "sources": "SRC-",
    "risks": "RSK-",
    "permissions": "PERM-",
    "blockers": "BLK-",
}
CHECK_PREFIX = "CHK-"
OPERATION_PREFIX = "OP-"


class HarnessError(RuntimeError):
    """Base error for invalid input, paths, or local I/O."""


class ConflictError(HarnessError):
    """Raised for existing state, locks, or revision conflicts."""


class ValidationError(HarnessError):
    """Raised when a state candidate violates computed invariants."""

    def __init__(self, issues: list[str]):
        super().__init__("; ".join(issues))
        self.issues = issues


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-._")
    return slug[:40] or "project"


def new_state(name: str, skill_version: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "skill_version": skill_version,
        "project_id": f"PROJECT-{_slug(name)}-{uuid.uuid4().hex[:8]}",
        "revision": 0,
        "updated_at": utc_now(),
        "depth": "managed",
        "stage": "sketch_clarify",
        "result_status": "in_progress",
        "capabilities": {
            "files": "available",
            "execution": "available",
            "network": "unknown",
            "visual": "unknown",
            "subagents": "unknown",
            "connectors": "unknown",
        },
        "scope": {"outcome": name, "exclusions": [], "artifact_refs": []},
        "requirements": {"active": []},
        "decisions": {"active": []},
        "tasks": {"active": []},
        "checks": {"current": []},
        "operations": {"open": []},
        "sources": {"active": []},
        "risks": {"active": []},
        "permissions": {"active": []},
        "blockers": {"active": []},
        "next_action": "Reconcile the requested outcome and active requirements.",
    }


def _is_datetime(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _ids(items: object, label: str, prefix: str, issues: list[str]) -> set[str]:
    result: set[str] = set()
    if not isinstance(items, list):
        issues.append(f"{label} must be a list")
        return result
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            issues.append(f"{label}[{index}] must be an object")
            continue
        value = item.get("id")
        if not isinstance(value, str) or not value.startswith(prefix):
            issues.append(f"{label}[{index}] ID must start with {prefix}")
            continue
        if value in result:
            issues.append(f"duplicate active ID: {value}")
        result.add(value)
    return result


CHECK_LIST_FIELDS = ("requirement_ids", "task_ids", "input_paths", "evidence_refs", "invalidated_by")
CHECK_ID_PATTERN_FIELDS = {
    "requirement_ids": r"REQ-[A-Za-z0-9._-]+",
    "task_ids": r"TASK-[A-Za-z0-9._-]+",
}
CHECK_ALLOWED_FIELDS = {
    "id", "status", "required", "requirement_ids", "task_ids", "method", "subject",
    "input_paths", "snapshot_fingerprint", "environment", "executed_at", "evidence_refs",
    "invalidated_by", "extensions",
}


def _check_issues(check: dict[str, Any], known_requirements: set[str], known_tasks: set[str]) -> list[str]:
    issues: list[str] = []
    check_id = check.get("id", "<missing-check-id>")
    if not isinstance(check_id, str) or not re.fullmatch(rf"{CHECK_PREFIX}[A-Za-z0-9._-]+", check_id):
        issues.append(f"check ID must match {CHECK_PREFIX}[A-Za-z0-9._-]+: {check_id}")
    unexpected = sorted(set(check) - CHECK_ALLOWED_FIELDS)
    if unexpected:
        issues.append(f"{check_id} has unexpected fields: {', '.join(unexpected)}")
    if "extensions" in check and not isinstance(check["extensions"], dict):
        issues.append(f"{check_id} extensions must be an object")
    status = check.get("status")
    if not isinstance(status, str) or status not in CHECK_STATUSES:
        issues.append(f"unsupported check status for {check_id}: {status}")
    if not isinstance(check.get("required"), bool):
        issues.append(f"{check_id} requires a boolean 'required' field")
    if not isinstance(check.get("subject"), str) or not check.get("subject"):
        issues.append(f"{check_id} requires a non-empty 'subject' field")
    if not isinstance(check.get("method"), str):
        issues.append(f"{check_id} requires a string 'method' field")
    environment = check.get("environment")
    if not isinstance(environment, dict):
        issues.append(f"{check_id} requires an 'environment' object")
    elif any(
        not isinstance(key, str) or not (value is None or isinstance(value, (str, int, float, bool)))
        for key, value in environment.items()
    ):
        issues.append(f"{check_id} environment values must be a string, number, boolean, or null")
    for field in CHECK_LIST_FIELDS:
        value = check.get(field)
        if not isinstance(value, list):
            issues.append(f"{check_id} requires a list '{field}' field")
            continue
        pattern = CHECK_ID_PATTERN_FIELDS.get(field)
        if pattern is not None:
            bad_items = [item for item in value if not isinstance(item, str) or not re.fullmatch(pattern, item)]
            if bad_items:
                issues.append(f"{check_id} {field} items must match {pattern}")
        else:
            bad_items = [item for item in value if not isinstance(item, str) or not item]
            if bad_items:
                issues.append(f"{check_id} {field} items must be non-empty strings")
        if not bad_items and len(value) != len(set(value)):
            issues.append(f"{check_id} {field} must not contain duplicate items")
    if "snapshot_fingerprint" not in check:
        issues.append(f"{check_id} is missing 'snapshot_fingerprint' (use null if not yet known)")
    fingerprint = check.get("snapshot_fingerprint")
    if fingerprint is not None and not (
        isinstance(fingerprint, str) and re.fullmatch(r"[0-9a-f]{64}", fingerprint)
    ):
        issues.append(f"{check_id} snapshot_fingerprint must be null or a 64-character hex string")
    if "executed_at" not in check:
        issues.append(f"{check_id} is missing 'executed_at' (use null if not yet known)")
    executed_at = check.get("executed_at")
    if executed_at is not None and not _is_datetime(executed_at):
        issues.append(f"{check_id} executed_at must be null or a timezone-aware timestamp")
    for field, known_ids, label in (
        ("requirement_ids", known_requirements, "requirement"),
        ("task_ids", known_tasks, "task"),
    ):
        references = check.get(field)
        if not isinstance(references, list):
            continue
        for reference in references:
            if not isinstance(reference, str) or not re.fullmatch(CHECK_ID_PATTERN_FIELDS[field], reference):
                continue
            if reference not in known_ids:
                issues.append(f"{check_id} references unknown {label}: {reference}")
    if status == "passed":
        if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            issues.append(f"passed check {check_id} requires a current fingerprint")
        if not check.get("method"):
            issues.append(f"passed check {check_id} requires a method")
        if not _is_datetime(executed_at):
            issues.append(f"passed check {check_id} requires timezone-aware executed_at")
        if not check.get("evidence_refs"):
            issues.append(f"passed check {check_id} requires evidence")
    return issues


def validate_state(state: object) -> list[str]:
    if not isinstance(state, dict):
        return ["state must be an object"]
    issues: list[str] = []
    required = {
        "schema_version", "skill_version", "project_id", "revision", "updated_at", "depth",
        "stage", "result_status", "capabilities", "scope", "requirements", "decisions",
        "tasks", "checks", "operations", "sources", "risks", "permissions", "blockers",
        "next_action",
    }
    missing = sorted(required.difference(state))
    issues.extend(f"missing top-level field: {field}" for field in missing)
    unexpected = sorted(set(state).difference(required | {"extensions", "legacy"}))
    issues.extend(f"unexpected top-level field: {field}" for field in unexpected)
    for optional_field in ("extensions", "legacy"):
        if optional_field in state and not isinstance(state[optional_field], dict):
            issues.append(f"{optional_field} must be an object")
    if missing:
        return issues
    if state.get("schema_version") != SCHEMA_VERSION:
        issues.append(f"unsupported schema_version: {state.get('schema_version')}")
    if not isinstance(state.get("skill_version"), str) or not state["skill_version"]:
        issues.append("skill_version must be a non-empty string")
    if not isinstance(state.get("project_id"), str) or not re.fullmatch(r"PROJECT-[A-Za-z0-9._-]+", state["project_id"]):
        issues.append("project_id must match PROJECT-[A-Za-z0-9._-]+")
    if type(state.get("revision")) is not int or state["revision"] < 0:
        issues.append("revision must be a non-negative integer")
    if not _is_datetime(state.get("updated_at")):
        issues.append("updated_at must be timezone-aware ISO 8601")
    if not isinstance(state.get("depth"), str) or state["depth"] not in {"compact", "managed"}:
        issues.append(f"unsupported depth: {state.get('depth')}")
    if not isinstance(state.get("stage"), str) or state["stage"] not in STAGES:
        issues.append(f"unsupported stage: {state.get('stage')}")
    if not isinstance(state.get("result_status"), str) or state["result_status"] not in RESULT_STATUSES:
        issues.append(f"unsupported result_status: {state.get('result_status')}")
    capabilities = state.get("capabilities")
    if not isinstance(capabilities, dict) or any(
        not isinstance(key, str) or not isinstance(value, str)
        or value not in {"unknown", "available", "unavailable"}
        for key, value in capabilities.items()
    ):
        issues.append("capabilities must be an object of availability values")

    active_ids: set[str] = set()
    collection_ids: dict[str, set[str]] = {}
    for name, prefix in COLLECTION_PREFIXES.items():
        container = state.get(name)
        if not isinstance(container, dict) or set(container).difference({"active"}):
            issues.append(f"{name} must contain only active")
            items: object = []
        else:
            items = container.get("active")
        ids = _ids(items, f"{name}.active", prefix, issues)
        duplicates = active_ids.intersection(ids)
        issues.extend(f"duplicate active ID: {value}" for value in sorted(duplicates))
        active_ids.update(ids)
        collection_ids[name] = ids

    checks_container = state.get("checks")
    if isinstance(checks_container, dict) and set(checks_container).difference({"current"}):
        issues.append("checks must contain only current")
    checks = checks_container.get("current") if isinstance(checks_container, dict) else None
    check_ids = _ids(checks, "checks.current", CHECK_PREFIX, issues)
    if isinstance(checks, list):
        for check in checks:
            if isinstance(check, dict):
                issues.extend(
                    _check_issues(check, collection_ids.get("requirements", set()), collection_ids.get("tasks", set()))
                )

    operations_container = state.get("operations")
    if isinstance(operations_container, dict) and set(operations_container).difference({"open"}):
        issues.append("operations must contain only open")
    operations = operations_container.get("open") if isinstance(operations_container, dict) else None
    operation_ids = _ids(operations, "operations.open", OPERATION_PREFIX, issues)
    if isinstance(operations, list):
        for operation in operations:
            if not isinstance(operation, dict):
                continue
            operation_id = operation.get("id", "<missing-operation-id>")
            status = operation.get("status")
            if not isinstance(status, str) or status not in OPERATION_STATUSES:
                issues.append(f"unsupported operation status for {operation_id}: {status}")
            if status == "unknown" and not operation.get("intended_effect_id"):
                issues.append(f"unknown operation {operation_id} requires intended_effect_id")
            task_id = operation.get("task_id")
            if task_id is not None and (
                not isinstance(task_id, str) or task_id not in collection_ids.get("tasks", set())
            ):
                issues.append(f"{operation_id} references unknown task: {task_id}")

    duplicates = active_ids.intersection(check_ids | operation_ids) | check_ids.intersection(operation_ids)
    issues.extend(f"duplicate active ID: {value}" for value in sorted(duplicates))

    scope = state.get("scope")
    if not isinstance(scope, dict) or not isinstance(scope.get("outcome"), str):
        issues.append("scope.outcome must be a string")
    elif set(scope) != {"outcome", "exclusions", "artifact_refs"} or any(
        not isinstance(scope.get(field), list)
        or any(not isinstance(item, str) or (field == "artifact_refs" and not item) for item in scope[field])
        or len(scope[field]) != len(set(scope[field]))
        for field in ("exclusions", "artifact_refs")
    ):
        issues.append("scope must contain unique string exclusions and artifact_refs")
    if not isinstance(state.get("next_action"), str):
        issues.append("next_action must be a string")
    return sorted(set(issues))


def _normalise_input_path(root: Path, raw: str, label: str = "snapshot") -> tuple[str, Path]:
    if not isinstance(raw, str) or not raw.strip():
        raise HarnessError(f"{label} paths must be non-empty strings")
    root = _root(root)
    portable = raw.replace("\\", "/")
    parts = portable.split("/")
    if Path(raw).is_absolute() or any(part in {"", ".", ".."} for part in parts):
        raise HarnessError(f"unsafe {label} path: {raw}")
    lexical = root.joinpath(*parts)
    cursor = root
    for part in parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise HarnessError(f"{label} path must not contain symlinks: {raw}")
    try:
        resolved = lexical.resolve(strict=True)
    except FileNotFoundError as exc:
        raise HarnessError(f"{label} file does not exist: {raw}") from exc
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise HarnessError(f"{label} path is not a regular file inside root: {raw}")
    return resolved.relative_to(root).as_posix(), resolved


def evidence_ref_issues(root: Path, check: dict[str, Any]) -> list[str]:
    """Return problems with the local evidence files of one check.

    Each local reference must name an existing regular file inside the project
    root. The part after ``#`` is ignored; ``http`` and ``https`` URLs are not
    checked. Absolute paths, ``..`` and symlinks are rejected.
    """
    check_id = check.get("id", "<missing-check-id>")
    references = check.get("evidence_refs")
    if not isinstance(references, list):
        return []
    issues: list[str] = []
    for reference in references:
        if isinstance(reference, str) and re.match(r"https?://", reference, re.IGNORECASE):
            continue
        local = reference.split("#", 1)[0] if isinstance(reference, str) else reference
        try:
            _normalise_input_path(root, local, "evidence")
        except (HarnessError, OSError, ValueError) as exc:
            # OSError/ValueError: names the platform cannot represent (":" or NUL).
            issues.append(f"{check_id} evidence reference {reference!r} is not usable: {exc}")
    return issues


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def build_snapshot_manifest(root: Path, input_paths: Iterable[str]) -> list[str]:
    files: dict[str, Path] = {}
    for raw in input_paths:
        relative, path = _normalise_input_path(root, raw)
        files[relative] = path
    if not files:
        raise HarnessError("snapshot requires at least one input file")
    return [
        f"{relative} | {path.stat().st_size} | {_sha256_file(path)}"
        for relative, path in sorted(files.items())
    ]


def snapshot_fingerprint(root: Path, input_paths: Iterable[str]) -> str:
    manifest = build_snapshot_manifest(root, input_paths)
    canonical = ("\n".join(manifest) + "\n").encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _paths_overlap(first: str, second: str) -> bool:
    first = first.replace("\\", "/").strip("/")
    second = second.replace("\\", "/").strip("/")
    return first == second or first.startswith(second + "/") or second.startswith(first + "/")


def invalidate_checks(
    checks: Iterable[dict[str, Any]], changed_paths: Iterable[str], reason: str
) -> list[dict[str, Any]]:
    changed = [path.replace("\\", "/").strip("/") for path in changed_paths]
    result = copy.deepcopy(list(checks))
    for check in result:
        if check.get("status") != "passed":
            continue
        inputs = check.get("input_paths", [])
        if any(_paths_overlap(item, changed_item) for item in inputs for changed_item in changed):
            check["status"] = "stale"
            invalidated = check.setdefault("invalidated_by", [])
            if reason not in invalidated:
                invalidated.append(reason)
    return result


def operation_retry_allowed(
    operation: dict[str, Any], *, observed_receipt: str | None = None, idempotency_key: str | None = None
) -> bool:
    if operation.get("status") != "unknown":
        return True
    if observed_receipt:
        return True
    stored_key = operation.get("idempotency_key")
    return bool(stored_key and idempotency_key and stored_key == idempotency_key)


def resolve_effect_blockers(state: dict[str, Any], intended_effect_id: str) -> list[str]:
    blockers = state.get("blockers", {}).get("active", [])
    closed = [
        blocker.get("id")
        for blocker in blockers
        if blocker.get("intended_effect_id") == intended_effect_id
    ]
    state["blockers"]["active"] = [
        blocker
        for blocker in blockers
        if blocker.get("intended_effect_id") != intended_effect_id
    ]
    return [value for value in closed if isinstance(value, str)]


def recovery_summary(state: dict[str, Any]) -> dict[str, Any]:
    operations = state.get("operations", {}).get("open", [])
    return {
        "reconcile": [
            "project files and artifact fingerprints",
            "running processes and local logs",
            "external receipts or provider state for open effects",
        ],
        "preserve_artifacts": list(state.get("scope", {}).get("artifact_refs", [])),
        "open_operations": [item.get("id") for item in operations],
        "unknown_effects": [item.get("id") for item in operations if item.get("status") == "unknown"],
        "active_blockers": [
            item.get("id") for item in state.get("blockers", {}).get("active", [])
        ],
        "next_action": state.get("next_action"),
    }


def release_issues(state: dict[str, Any], root: Path | None = None) -> list[str]:
    issues = validate_state(state)
    if issues:
        return [f"state invalid: {issue}" for issue in issues]
    if state["stage"] not in {"verification", "handover_launch"}:
        issues.append("release requires final verification or handover stage")
    if state["result_status"] not in {"ready_for_release", "released", "externally_accepted"}:
        issues.append("result is not marked ready for release")
    requirements = {
        item["id"]: item
        for item in state["requirements"]["active"]
        if item.get("required", True)
    }
    if not requirements:
        issues.append("release requires at least one active required requirement")
    covered: set[str] = set()
    for check in state["checks"]["current"]:
        if check.get("required") and check.get("status") not in {"passed", "not_applicable"}:
            issues.append(
                f"required check is not passed: {check.get('id')} ({check.get('status')})"
            )
        if check.get("status") == "passed":
            if root is not None:
                try:
                    current_fingerprint = snapshot_fingerprint(root, check.get("input_paths", []))
                except HarnessError as exc:
                    issues.append(f"cannot identify current subject for {check.get('id')}: {exc}")
                    continue
                if current_fingerprint != check.get("snapshot_fingerprint"):
                    issues.append(f"snapshot fingerprint is stale for check: {check.get('id')}")
                    continue
                evidence_issues = evidence_ref_issues(root, check)
                if evidence_issues:
                    issues.extend(evidence_issues)
                    continue
            covered.update(check.get("requirement_ids", []))
    for requirement_id in sorted(set(requirements).difference(covered)):
        issues.append(f"active requirement lacks a current passed check: {requirement_id}")

    for operation in state["operations"]["open"]:
        issues.append(
            f"open operation blocks release: {operation.get('id')} ({operation.get('status')})"
        )
    for blocker in state["blockers"]["active"]:
        issues.append(f"active blocker: {blocker.get('id')}")

    active_requirement_ids = set(requirements)
    for source in state["sources"]["active"]:
        used_by = set(source.get("used_by", []))
        if used_by.intersection(active_requirement_ids) and source.get("status") not in {
            "verified",
            "not_applicable",
        }:
            issues.append(
                f"active source dependency is not verified: {source.get('id')} ({source.get('status')})"
            )
    for permission in state["permissions"]["active"]:
        if permission.get("required", True) and permission.get("status") not in {
            "granted",
            "not_applicable",
        }:
            issues.append(f"required permission is not granted: {permission.get('id')}")
    return sorted(set(issues))


def upsert_check(state: dict[str, Any], check: dict[str, Any]) -> dict[str, Any]:
    updated = copy.deepcopy(state)
    check_id = check.get("id")
    if not isinstance(check_id, str) or not check_id.startswith(CHECK_PREFIX):
        raise ValidationError([f"check ID must start with {CHECK_PREFIX}"])
    current = updated["checks"]["current"]
    current[:] = [item for item in current if item.get("id") != check_id]
    current.append(copy.deepcopy(check))
    issues = validate_state(updated)
    if issues:
        raise ValidationError(issues)
    return updated


def upsert_operation(state: dict[str, Any], operation: dict[str, Any]) -> dict[str, Any]:
    updated = copy.deepcopy(state)
    operation_id = operation.get("id")
    if not isinstance(operation_id, str) or not operation_id.startswith(OPERATION_PREFIX):
        raise ValidationError([f"operation ID must start with {OPERATION_PREFIX}"])
    status = operation.get("status")
    if not isinstance(status, str) or status not in OPERATION_STATUSES:
        raise ValidationError([f"unsupported operation status for {operation_id}: {status}"])
    intended_effect_id = operation.get("intended_effect_id")
    if status == "unknown" and not intended_effect_id:
        raise ValidationError([f"unknown operation {operation_id} requires intended_effect_id"])
    opened = updated["operations"]["open"]
    opened[:] = [item for item in opened if item.get("id") != operation_id]
    if status in {"not_started", "in_progress", "unknown"}:
        opened.append(copy.deepcopy(operation))
    elif status == "failed" and intended_effect_id:
        blocker_id = f"BLK-{operation_id}"
        blockers = updated["blockers"]["active"]
        if not any(item.get("id") == blocker_id for item in blockers):
            blockers.append(
                {
                    "id": blocker_id,
                    "intended_effect_id": intended_effect_id,
                    "reason": f"Operation {operation_id} failed",
                }
            )
    elif status == "succeeded" and intended_effect_id:
        resolve_effect_blockers(updated, intended_effect_id)
    issues = validate_state(updated)
    if issues:
        raise ValidationError(issues)
    return updated


def _root(root: Path) -> Path:
    try:
        resolved = root.resolve(strict=True)
    except FileNotFoundError as exc:
        raise HarnessError(f"project root does not exist: {root}") from exc
    if not resolved.is_dir():
        raise HarnessError(f"project root is not a directory: {resolved}")
    return resolved


def _harness_dir(root: Path) -> Path:
    root = _root(root)
    path = root / ".harness"
    if path.exists() and path.is_symlink():
        raise HarnessError(".harness must not be a symlink")
    return path


def _write_json_atomic(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def _append_event(path: Path, event: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def _event(kind: str, actor: str, reason: str, subject_id: str | None = None) -> dict[str, Any]:
    return {
        "event_id": f"EVT-{uuid.uuid4().hex}",
        "recorded_at": utc_now(),
        "actor": actor,
        "kind": kind,
        "subject_id": subject_id,
        "intended_effect_id": None,
        "previous_status": None,
        "new_status": None,
        "reason": reason,
        "references": [],
    }


def init_project(root: Path, name: str, skill_version: str) -> Path:
    harness_dir = _harness_dir(root)
    state_path = harness_dir / "state.json"
    if state_path.exists():
        raise ConflictError(f"managed state already exists: {state_path}")
    harness_dir.mkdir(parents=True, exist_ok=True)
    (harness_dir / "evidence").mkdir(exist_ok=True)
    (harness_dir / "proposals").mkdir(exist_ok=True)
    state = new_state(name, skill_version)
    issues = validate_state(state)
    if issues:
        raise ValidationError(issues)
    _write_json_atomic(state_path, state)
    events_path = harness_dir / "events.jsonl"
    events_path.touch(exist_ok=False)
    _append_event(events_path, _event("project_initialized", "helper", "Created managed state", state["project_id"]))
    return state_path


def load_state(root: Path) -> dict[str, Any]:
    state_path = _harness_dir(root) / "state.json"
    try:
        value = json.loads(state_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise HarnessError(f"managed state does not exist: {state_path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise HarnessError(f"cannot read managed state: {exc}") from exc
    if not isinstance(value, dict):
        raise ValidationError(["state must be an object"])
    return value


def status_summary(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "project_id": state.get("project_id"),
        "revision": state.get("revision"),
        "stage": state.get("stage"),
        "result_status": state.get("result_status"),
        "active_blockers": [item.get("id") for item in state.get("blockers", {}).get("active", [])],
        "open_operations": [item.get("id") for item in state.get("operations", {}).get("open", [])],
        "next_action": state.get("next_action"),
    }


def acquire_lock(root: Path, owner: str) -> str:
    harness_dir = _harness_dir(root)
    if not harness_dir.is_dir():
        raise HarnessError("managed state is not initialized")
    lock_path = harness_dir / ".lock"
    token = uuid.uuid4().hex
    payload = {
        "owner": owner,
        "pid": os.getpid(),
        "host": socket.gethostname(),
        "created_at": utc_now(),
        "nonce": token,
    }
    process_table = process_table_id()
    if process_table is not None:
        payload["process_table"] = process_table
    try:
        with lock_path.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except FileExistsError as exc:
        raise ConflictError(
            f"state lock already exists: {lock_path}; inspect it with 'lock-status' and, "
            "only if it is abandoned, remove it with 'clear-lock --nonce <nonce>'"
        ) from exc
    return token


def release_lock(root: Path, token: str) -> None:
    lock_path = _harness_dir(root) / ".lock"
    try:
        payload = json.loads(lock_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConflictError("state lock disappeared before release") from exc
    if payload.get("nonce") != token:
        raise ConflictError("state lock belongs to another writer")
    lock_path.unlink()


def process_table_id() -> str | None:
    """Name the process table that this process's pid belongs to.

    WSL and Windows report the same host name but number their processes
    separately, as do containers and other pid namespaces. A pid can only be
    looked up in the table it came from. None means the table cannot be named
    on this platform, and then no lock is ever treated as abandoned.
    """
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("linux"):
        try:
            return "linux:" + os.readlink("/proc/self/ns/pid")
        except OSError:
            return None
    return None


def _process_alive(pid: object) -> bool | None:
    """Return whether a local process exists; None when it cannot be determined."""
    if type(pid) is not int or not 0 < pid <= 0xFFFFFFFF:
        return None
    if os.name == "nt":
        import ctypes

        # os.kill(pid, 0) sends CTRL_C_EVENT on Windows, so query the process instead.
        process_query_limited_information = 0x1000
        still_active = 259
        error_access_denied = 5
        error_invalid_parameter = 87
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32))
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        kernel32.CloseHandle.restype = ctypes.c_int
        handle = kernel32.OpenProcess(process_query_limited_information, 0, pid)
        if not handle:
            error = ctypes.get_last_error()
            if error == error_access_denied:
                return True
            if error == error_invalid_parameter:
                return False
            return None
        try:
            exit_code = ctypes.c_uint32()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return None
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return None
    return True


def inspect_lock(root: Path) -> dict[str, Any]:
    """Describe the state lock without changing it.

    A lock is abandoned only when it was written on this host, in the same
    process table as this process, and its owner process no longer exists
    there. Age alone never makes a lock abandoned.
    """
    lock_path = _harness_dir(root) / ".lock"
    try:
        raw = lock_path.read_bytes()
    except FileNotFoundError:
        return {"status": "absent"}
    try:
        lock = json.loads(raw.decode("utf-8"))
        if not isinstance(lock, dict) or not isinstance(lock.get("nonce"), str) or not lock["nonce"]:
            raise ValueError("lock has no nonce")
    except (UnicodeDecodeError, ValueError):
        return {
            "status": "present",
            "readable": False,
            "content_sha256": hashlib.sha256(raw).hexdigest(),
            "same_host": None,
            "same_process_table": None,
            "local_process_table": process_table_id(),
            "owner_alive": None,
            "abandoned": False,
            "age_seconds": None,
        }
    host = lock.get("host")
    same_host = host.casefold() == socket.gethostname().casefold() if isinstance(host, str) else None
    local_table = process_table_id()
    lock_table = lock.get("process_table")
    if not isinstance(lock_table, str) or not lock_table or local_table is None:
        same_process_table = None  # written by helper 2.0.7 or older, or not identifiable here
    else:
        same_process_table = lock_table == local_table
    owner_alive = _process_alive(lock.get("pid")) if same_host and same_process_table else None
    age_seconds = None
    created_at = lock.get("created_at")
    if _is_datetime(created_at):
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        age_seconds = round((datetime.now(timezone.utc) - created).total_seconds(), 3)
    return {
        "status": "present",
        "lock": lock,
        "readable": True,
        "same_host": same_host,
        "same_process_table": same_process_table,
        "local_process_table": local_table,
        "owner_alive": owner_alive,
        "abandoned": same_host is True and same_process_table is True and owner_alive is False,
        "age_seconds": age_seconds,
    }


def clear_lock(root: Path, nonce: str, actor: str, force: bool = False) -> dict[str, Any]:
    """Remove the state lock identified by ``nonce``.

    Without ``force`` only an abandoned lock is removed. ``force`` is for an
    explicit user decision and still requires the exact nonce, or the content
    hash reported by ``lock-status`` for an unreadable lock.
    """
    harness_dir = _harness_dir(root)
    lock_path = harness_dir / ".lock"
    described = inspect_lock(root)
    if described["status"] == "absent":
        raise ConflictError("no state lock to clear")
    expected = described["lock"]["nonce"] if described["readable"] else described["content_sha256"]
    if nonce != expected:
        raise ConflictError("lock nonce does not match; run 'lock-status' and pass the current nonce")
    if not force and not described["abandoned"]:
        if described["same_host"] is False:
            reason = "the lock was written on another host"
        elif described["readable"] and described["same_process_table"] is False:
            reason = "the lock was written in another process table (for example WSL versus Windows)"
        elif described["readable"] and described["same_process_table"] is None and described["same_host"]:
            reason = (
                "the lock does not name a process table this helper can compare "
                "(it was written by helper 2.0.7 or older, or the table cannot be identified here)"
            )
        elif described["owner_alive"] is True:
            reason = "its owner process is still running"
        else:
            reason = "its owner cannot be identified"
        raise ConflictError(
            f"state lock is not abandoned: {reason}; clear it with --force only on the user's instruction"
        )
    try:
        current = lock_path.read_bytes()
    except FileNotFoundError as exc:
        raise ConflictError("state lock disappeared before it was cleared") from exc
    if described["readable"]:
        try:
            current_nonce = json.loads(current.decode("utf-8")).get("nonce")
        except (UnicodeDecodeError, ValueError, AttributeError):
            current_nonce = None
    else:
        current_nonce = hashlib.sha256(current).hexdigest()
    if current_nonce != nonce:
        raise ConflictError("state lock changed before it was cleared")
    lock_path.unlink()
    mode = "forced" if force else "abandoned"
    owner = described["lock"] if described["readable"] else {}
    event = _event(
        "lock_cleared",
        actor,
        f"Cleared {mode} state lock of {owner.get('owner', 'unknown owner')} "
        f"(pid {owner.get('pid')}, host {owner.get('host')})",
    )
    event["previous_status"] = mode
    event["references"] = [nonce]
    _append_event(harness_dir / "events.jsonl", event)
    return {"status": "ok", "mode": mode, "cleared": described, "event_id": event["event_id"]}


def apply_candidate(
    root: Path,
    candidate: dict[str, Any],
    expected_revision: int,
    actor: str,
    event_details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    token = acquire_lock(root, actor)
    try:
        current = load_state(root)
        current_revision = current.get("revision")
        if current_revision != expected_revision:
            raise ConflictError(
                f"revision conflict: expected {expected_revision}, current {current_revision}"
            )
        if candidate.get("revision") != expected_revision:
            raise ConflictError(
                f"candidate revision {candidate.get('revision')} does not match expected {expected_revision}"
            )
        updated = copy.deepcopy(candidate)
        updated["revision"] = expected_revision + 1
        updated["updated_at"] = utc_now()
        issues = validate_state(updated)
        if issues:
            raise ValidationError(issues)
        harness_dir = _harness_dir(root)
        history_dir = harness_dir / "history"
        if history_dir.is_symlink():
            raise HarnessError(".harness/history must not be a symlink")
        history_path = history_dir / f"state-rev-{current_revision:08d}.json"
        if history_path.is_symlink():
            raise HarnessError(f"history snapshot must not be a symlink: {history_path}")
        if history_path.exists():
            if json.loads(history_path.read_text(encoding="utf-8")) != current:
                raise ConflictError(f"history snapshot differs from current revision: {history_path}")
        else:
            _write_json_atomic(history_path, current)
        _write_json_atomic(harness_dir / "state.json", updated)
        event = _event(
            "state_applied",
            actor,
            f"Applied state revision {updated['revision']}",
            updated["project_id"],
        )
        event["previous_status"] = str(current_revision)
        event["new_status"] = str(updated["revision"])
        if event_details:
            for key in (
                "kind",
                "subject_id",
                "intended_effect_id",
                "previous_status",
                "new_status",
                "reason",
                "references",
            ):
                if key in event_details:
                    event[key] = event_details[key]
        try:
            _append_event(harness_dir / "events.jsonl", event)
        except OSError as exc:
            _write_json_atomic(harness_dir / f"event-recovery-{event['event_id']}.json", event)
            raise HarnessError(f"state changed but event append failed; recovery marker written: {exc}") from exc
        return updated
    finally:
        release_lock(root, token)


def _load_candidate(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HarnessError(f"cannot read candidate: {exc}") from exc
    if not isinstance(value, dict):
        raise ValidationError(["candidate must be an object"])
    return value


def record_check(
    root: Path, check: dict[str, Any], expected_revision: int, actor: str
) -> dict[str, Any]:
    current = load_state(root)
    candidate = upsert_check(current, check)
    if check.get("status") == "passed":
        evidence_issues = evidence_ref_issues(root, check)
        if evidence_issues:
            raise ValidationError(evidence_issues)
    return apply_candidate(
        root,
        candidate,
        expected_revision,
        actor,
        {
            "kind": "check_recorded",
            "subject_id": check["id"],
            "new_status": check.get("status"),
            "reason": f"Recorded check {check['id']}",
            "references": list(check.get("evidence_refs", [])),
        },
    )


def record_operation(
    root: Path, operation: dict[str, Any], expected_revision: int, actor: str
) -> dict[str, Any]:
    current = load_state(root)
    previous = next(
        (item.get("status") for item in current["operations"]["open"] if item.get("id") == operation.get("id")),
        None,
    )
    candidate = upsert_operation(current, operation)
    return apply_candidate(
        root,
        candidate,
        expected_revision,
        actor,
        {
            "kind": "operation_recorded",
            "subject_id": operation["id"],
            "intended_effect_id": operation.get("intended_effect_id"),
            "previous_status": previous,
            "new_status": operation.get("status"),
            "reason": f"Recorded operation {operation['id']}",
            "references": list(operation.get("observations", [])),
        },
    )


def _migrated_id(prefix: str, value: object) -> str:
    raw = str(value or uuid.uuid4().hex[:8])
    if raw.startswith(prefix):
        return raw
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-._") or uuid.uuid4().hex[:8]
    return f"{prefix}{safe}"


def _convert_v1_state(v1: dict[str, Any], target_version: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if v1.get("schema_version") != 1:
        raise HarnessError(f"unsupported v1 schema_version: {v1.get('schema_version')}")
    project = v1.get("project")
    scope = v1.get("scope")
    if not isinstance(project, dict) or not isinstance(scope, dict):
        raise HarnessError("v1 project and scope must be objects")
    name = project.get("name")
    if not isinstance(name, str) or not name.strip():
        raise HarnessError("v1 project.name must be non-empty")

    state = new_state(name, target_version)
    stage_map = {
        "sketches": "sketch_clarify",
        "clarification": "sketch_clarify",
        "spec": "spec",
        "design": "design",
        "roadmap": "roadmap_tasks",
        "tasks": "roadmap_tasks",
        "implementation": "implementation",
        "verification": "verification",
        "handover": "handover_launch",
    }
    state["stage"] = stage_map.get(project.get("stage"), "sketch_clarify")
    state["capabilities"].update(
        {
            key: value
            for key, value in v1.get("capabilities", {}).items()
            if value in {"unknown", "available", "unavailable"}
        }
    )
    state["scope"] = {
        "outcome": str(scope.get("outcome") or name),
        "exclusions": [str(item) for item in scope.get("exclusions", []) if isinstance(item, str)],
        "artifact_refs": [],
    }
    state["next_action"] = str(v1.get("next_action") or "Reconcile migrated state.")

    events: list[dict[str, Any]] = []
    requirement_ids: set[str] = set()
    for item in v1.get("requirements", []):
        if not isinstance(item, dict):
            continue
        requirement = copy.deepcopy(item)
        requirement["id"] = _migrated_id("REQ-", item.get("id"))
        requirement.setdefault("status", "active")
        state["requirements"]["active"].append(requirement)
        requirement_ids.add(requirement["id"])

    task_id_map: dict[str, str] = {}
    active_task_ids: set[str] = set()
    for item in v1.get("tasks", []):
        if not isinstance(item, dict):
            continue
        old_id = str(item.get("id") or "")
        new_id = _migrated_id("TASK-", old_id)
        task_id_map[old_id] = new_id
        if item.get("status") in {"verified", "cancelled"}:
            event = _event("v1_task_archived", "migration", f"Archived v1 task {old_id}", new_id)
            event["previous_status"] = item.get("status")
            events.append(event)
            continue
        task = copy.deepcopy(item)
        task["id"] = new_id
        task["requirement_ids"] = [
            _migrated_id("REQ-", value)
            for value in item.get("requirement_ids", [])
            if _migrated_id("REQ-", value) in requirement_ids
        ]
        state["tasks"]["active"].append(task)
        active_task_ids.add(new_id)

    for item in v1.get("checks", []):
        if not isinstance(item, dict):
            continue
        old_status = item.get("status")
        fingerprint = item.get("snapshot_fingerprint")
        bound = isinstance(fingerprint, str) and bool(re.fullmatch(r"[0-9a-f]{64}", fingerprint))
        status = old_status if old_status in CHECK_STATUSES else "planned"
        invalidated_by: list[str] = []
        if status == "passed" and not bound:
            status = "stale"
            invalidated_by.append("migration-unbound-v1-evidence")
        evidence_refs = [
            value.get("path")
            for value in item.get("evidence", [])
            if isinstance(value, dict) and isinstance(value.get("path"), str)
        ]
        check = {
            "id": _migrated_id("CHK-", item.get("id")),
            "status": status,
            "required": bool(item.get("required", True)),
            "requirement_ids": [
                _migrated_id("REQ-", value)
                for value in item.get("requirement_ids", [])
                if _migrated_id("REQ-", value) in requirement_ids
            ],
            "task_ids": [
                task_id_map[str(value)]
                for value in item.get("task_ids", [])
                if str(value) in task_id_map and task_id_map[str(value)] in active_task_ids
            ],
            "method": str(item.get("method") or ""),
            "subject": str(item.get("version") or project.get("version") or "v1 subject"),
            "input_paths": list(item.get("input_paths", [])) if bound else [],
            "snapshot_fingerprint": fingerprint if bound else None,
            "environment": {"migrated_from": "1"},
            "executed_at": item.get("executed_at"),
            "evidence_refs": evidence_refs,
            "invalidated_by": invalidated_by,
        }
        state["checks"]["current"].append(check)

    operations = [item for item in v1.get("operations", []) if isinstance(item, dict)]
    successful_effects = {
        f"EFF-{item.get('task_id') or item.get('id')}"
        for item in operations
        if item.get("status") in {"completed", "succeeded"}
    }
    status_map = {
        "planned": "not_started",
        "running": "in_progress",
        "partial": "unknown",
        "unknown": "unknown",
        "completed": "succeeded",
        "failed": "failed",
        "cancelled": "cancelled",
    }
    for item in operations:
        operation_id = _migrated_id("OP-", item.get("id"))
        effect_id = f"EFF-{item.get('task_id') or item.get('id')}"
        status = status_map.get(item.get("status"), "unknown")
        operation = {
            "id": operation_id,
            "status": status,
            "intended_effect_id": effect_id,
            "task_id": task_id_map.get(str(item.get("task_id"))),
            "idempotency_key": item.get("idempotency_key"),
            "observations": [str(value) for value in item.get("observations", [])],
        }
        if status in {"not_started", "in_progress", "unknown"}:
            state["operations"]["open"].append(operation)
        event = _event("v1_operation_migrated", "migration", f"Migrated v1 operation {operation_id}", operation_id)
        event["intended_effect_id"] = effect_id
        event["previous_status"] = item.get("status")
        event["new_status"] = status
        event["references"] = operation["observations"]
        events.append(event)
        if status in {"failed", "unknown"} and effect_id not in successful_effects:
            state["blockers"]["active"].append(
                {
                    "id": f"BLK-{operation_id}",
                    "intended_effect_id": effect_id,
                    "reason": f"Migrated unresolved operation {operation_id}",
                }
            )

    for item in v1.get("sources", []):
        if not isinstance(item, dict):
            continue
        source = copy.deepcopy(item)
        source["id"] = _migrated_id("SRC-", item.get("id"))
        used_by = [
            _migrated_id("REQ-", value)
            for value in item.get("used_by", [])
            if _migrated_id("REQ-", value) in requirement_ids
        ]
        source["used_by"] = used_by
        if used_by:
            state["sources"]["active"].append(source)
        else:
            events.append(
                _event("v1_source_archived", "migration", "Archived source without active dependency", source["id"])
            )

    for item in v1.get("gates", []):
        if not isinstance(item, dict) or item.get("kind") != "approval" or not item.get("required", True):
            continue
        permission = {
            "id": _migrated_id("PERM-", item.get("id")),
            "title": str(item.get("title") or item.get("id")),
            "required": True,
            "status": "granted" if item.get("status") == "passed" else "pending",
            "approval_ref": item.get("approval_ref"),
        }
        state["permissions"]["active"].append(permission)

    for item in v1.get("blockers", []):
        if not isinstance(item, dict):
            continue
        blocker = copy.deepcopy(item)
        blocker["id"] = _migrated_id("BLK-", item.get("id"))
        if not any(existing.get("id") == blocker["id"] for existing in state["blockers"]["active"]):
            state["blockers"]["active"].append(blocker)

    known_top = {
        "schema_version", "skill_version", "revision", "updated_at", "project", "scope",
        "capabilities", "requirements", "tasks", "checks", "operations", "sources", "gates",
        "blockers", "notes", "next_action",
    }
    unknown_top = {key: copy.deepcopy(value) for key, value in v1.items() if key not in known_top}
    notes = v1.get("notes") if isinstance(v1.get("notes"), dict) else {}
    unknown_notes = {
        key: copy.deepcopy(value)
        for key, value in notes.items()
        if key not in {"decisions", "questions", "hazards", "approvals", "incidents", "data_update_history"}
    }
    state["legacy"] = {
        "source_schema_version": 1,
        "source_revision": v1.get("revision"),
        "project_context": {
            key: copy.deepcopy(project.get(key))
            for key in ("profile", "risk", "lifecycle", "version")
        },
        "preferences": {"sales_page": scope.get("sales_page")},
        "unmapped": {**unknown_top, "notes": unknown_notes} if unknown_notes else unknown_top,
    }
    migration_event = _event("state_migrated", "migration", "Migrated state schema 1 to 2", state["project_id"])
    migration_event["previous_status"] = "schema-1"
    migration_event["new_status"] = "schema-2"
    events.append(migration_event)
    return state, events


def migrate_project(root: Path, target_version: str) -> dict[str, Any]:
    root = _root(root)
    harness_dir = _harness_dir(root)
    state_path = harness_dir / "state.json"
    try:
        raw = state_path.read_bytes()
        v1 = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HarnessError(f"cannot read v1 state: {exc}") from exc
    if not isinstance(v1, dict):
        raise HarnessError("v1 state must be an object")
    candidate, events = _convert_v1_state(v1, target_version)
    issues = validate_state(candidate)
    if issues:
        raise ValidationError(issues)

    token = acquire_lock(root, "migration")
    try:
        current_raw = state_path.read_bytes()
        if current_raw != raw:
            raise ConflictError("v1 state changed during migration preparation")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_dir = harness_dir / "migration" / f"{stamp}-{uuid.uuid4().hex[:8]}"
        backup_dir.mkdir(parents=True, exist_ok=False)
        backup_state = backup_dir / "state-v1.json"
        backup_state.write_bytes(raw)
        backup_sha = backup_dir / "state-v1.sha256"
        backup_sha.write_text(hashlib.sha256(raw).hexdigest() + "\n", encoding="utf-8", newline="\n")
        old_events = harness_dir / "events.jsonl"
        if old_events.exists():
            shutil.copy2(old_events, backup_dir / "events-v1.jsonl")
        _write_json_atomic(state_path, candidate)
        event_text = "".join(
            json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
            for event in events
        )
        _write_text_atomic(harness_dir / "events.jsonl", event_text)
        (harness_dir / "evidence").mkdir(exist_ok=True)
        (harness_dir / "proposals").mkdir(exist_ok=True)
        return {
            "status": "ok",
            "backup_state": str(backup_state),
            "backup_sha256": str(backup_sha),
            "active_requirements": len(candidate["requirements"]["active"]),
            "stale_checks": sum(
                item.get("status") == "stale" for item in candidate["checks"]["current"]
            ),
            "open_operations": len(candidate["operations"]["open"]),
            "active_blockers": len(candidate["blockers"]["active"]),
        }
    finally:
        release_lock(root, token)


# ---------------------------------------------------------------------------
# Loop until verified (2.1.0).
#
# The loop keeps its own files under .harness/loop/ and never reads or writes
# the managed state (state.json, events.jsonl, history/) or its lock. It runs
# only the commands of the recorded contract, only on an explicit `loop tick`,
# and plans nothing in the background.
# ---------------------------------------------------------------------------

LOOP_SCHEMA = "loop-1"
LOOP_ID_RE = re.compile(r"^L-[0-9a-f]{8}$")
LOOP_CHECK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
LOOP_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
LOOP_BUILTIN_IGNORE = (
    ".git", ".harness", "__pycache__", "node_modules", ".venv", "venv", ".tox",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", "*.pyc", "*.pyo",
)
LOOP_MAX_FILES = 2000
LOOP_MAX_BYTES = 64 * 1024 * 1024
LOOP_OUTPUT_LIMIT = 64 * 1024 * 1024
LOOP_OUTPUT_KEEP = 1024 * 1024
LOOP_KILL_WAIT_S = 2.0
LOOP_WRITE_RETRY_S = 2.0
LOOP_RECHECK_S = 0.2
LOOP_WRITE_ATTEMPTS = 3
LOOP_SLOW_WALK_S = 5.0
LOOP_TAIL_CHECKS = 3
LOOP_TAIL_LINES = 30
LOOP_TAIL_CHARS = 3000
LOOP_LIST_PRINT = 10
LOOP_TICK_MARGIN_S = 30
LOOP_BUDGET_DEFAULTS = {
    "max_iterations": 8,
    "minutes": 60,
    "tick_budget_s": 90,
    "max_wait_min": 30,
    "reassess_at": 3,
    "ask_at": 5,
}
LOOP_BUDGET_MAX = 1_000_000
LOOP_STATUSES = ("active", "done", "budget_exhausted", "stalled", "stopped")
LOOP_TERMINAL = ("done", "budget_exhausted", "stalled", "stopped")
LOOP_WIN_EXTS = (".com", ".exe", ".bat", ".cmd")
LOOP_BATCH_FORBIDDEN = frozenset('"%^!&|<>()\r\n')
LOOP_BATCH_PATH_FORBIDDEN = LOOP_BATCH_FORBIDDEN - frozenset("()")
LOOP_SECRET_RE = re.compile(r"TOKEN|SECRET|KEY|PASS|AUTH|CRED", re.IGNORECASE)
LOOP_NO_CWD_VAR = "NoDefaultCurrentDirectoryInExePath"
LOOP_ASK = "End this turn and ask the owner"


class LoopConflictError(HarnessError):
    """loop.json was written by another command after this one read it."""


class _LoopUnreadable(Exception):
    def __init__(self, kind: str, detail: str):
        super().__init__(detail)
        self.kind = kind


class _LoopStopWalk(Exception):
    pass


def _loop_now() -> datetime:
    """Wall clock for deadlines, the wait window and log times (tests patch it)."""
    return datetime.now(timezone.utc)


def _loop_monotonic() -> float:
    """Monotonic clock for command timeouts and the tick budget (tests patch it)."""
    return time.monotonic()


def _loop_sleep(seconds: float) -> None:
    time.sleep(seconds)


def _loop_iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _loop_parse_time(text: str) -> datetime:
    # datetime.fromisoformat accepts a trailing Z only from Python 3.11.
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("time without offset")
    return value.astimezone(timezone.utc)


def _loop_local(moment: datetime) -> str:
    return moment.astimezone().isoformat(timespec="minutes")


def _loop_parse_until(text: str, now: datetime) -> datetime:
    raw = str(text).strip()
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour > 23 or minute > 59:
            raise HarnessError(f"until: no such local time: {raw}")
        local_now = now.astimezone()
        moment = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if moment <= local_now:
            moment += timedelta(days=1)
        return moment.astimezone(timezone.utc)
    try:
        # Python 3.10 reads an offset only with a colon.
        value = datetime.fromisoformat(re.sub(r"(T.*[+-]\d\d)(\d\d)$", r"\1:\2", raw.replace("Z", "+00:00")))
    except ValueError as exc:
        raise HarnessError(
            "until must be ISO 8601 with an offset (2026-12-12T07:00:00+02:00) or local HH:MM"
        ) from exc
    if value.tzinfo is None:
        raise HarnessError("until needs an offset, for example 2026-12-12T07:00:00+02:00, or local HH:MM")
    if value <= now:
        raise HarnessError("until is already in the past")
    if value.year > 2999:  # Windows cannot show a later moment in local time
        raise HarnessError("until is too far ahead")
    return value.astimezone(timezone.utc)


def _loop_clean(value: Any) -> Any:
    """Defuse text that did not come from the helper before it is printed."""
    if isinstance(value, str):
        value = re.sub(r"(?i)harness-loop", "HARNESS_LOOP", value)
        value = re.sub(r"(?i)verdict=", "verdict:", value)
        return re.sub(r"(?i)loop=L-", "loop:L-", value)
    if isinstance(value, list):
        return [_loop_clean(item) for item in value]
    if isinstance(value, dict):
        return {_loop_clean(key): _loop_clean(item) for key, item in value.items()}
    return value


def _loop_few(items: list[Any]) -> list[Any]:
    items = list(items)
    if len(items) <= LOOP_LIST_PRINT:
        return items
    return items[:LOOP_LIST_PRINT] + [f"+{len(items) - LOOP_LIST_PRINT}"]


def _loop_mask_env(env: dict[str, str]) -> dict[str, str]:
    return {name: ("***" if LOOP_SECRET_RE.search(name) else value) for name, value in env.items()}


# --- files and links -------------------------------------------------------

def _loop_is_link(st: os.stat_result) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    attributes = getattr(st, "st_file_attributes", 0) or 0
    tag = getattr(st, "st_reparse_tag", 0) or 0
    # A name-surrogate reparse point: a Windows symlink or junction.
    return bool(attributes & 0x400 and tag & 0x20000000)


def _loop_lstat(path: Path | str) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)


class _LoopPaths:
    def __init__(self, root: Path):
        self.root = _root(root)
        self.harness = self.root / ".harness"
        self.dir = self.harness / "loop"
        self.file = self.dir / "loop.json"
        self.log = self.dir / "log.jsonl"
        self.out = self.dir / "out"
        self.archive = self.dir / "archive"
        self.lock = self.dir / ".lock"
        self.gitignore = self.dir / ".gitignore"

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def check(self, create: bool = False) -> None:
        for directory in (self.harness, self.dir, self.out, self.archive):
            st = _loop_lstat(directory)
            if st is None:
                if not create:
                    continue
                directory.mkdir()
                st = os.lstat(directory)
            if _loop_is_link(st) or not stat.S_ISDIR(st.st_mode):
                raise HarnessError(f"{self.rel(directory)} must be a real directory, not a link; ask the owner")
        for item in (self.lock, self.gitignore, self.file, self.log):
            self.check_file(item)

    def check_file(self, path: Path) -> None:
        st = _loop_lstat(path)
        if st is not None and (_loop_is_link(st) or not stat.S_ISREG(st.st_mode)):
            raise HarnessError(f"{self.rel(path)} must be a regular file, not a link; ask the owner")
        if st is not None and st.st_nlink > 1:  # writing in place would change the other name too
            raise HarnessError(f"{self.rel(path)} has a second name (a hard link); ask the owner")

    def open(self, path: Path, flags: int) -> int:
        self.check_file(path)
        return os.open(path, flags | _O_NOFOLLOW | _O_BINARY, 0o600)


def _loop_lock_byte(fd: int) -> None:
    """Take the operating-system lock on the open .lock file without waiting."""
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


_LOOP_BUSY_ERRNOS = {
    errno.EACCES,
    errno.EAGAIN,
    getattr(errno, "EWOULDBLOCK", errno.EAGAIN),
    getattr(errno, "EDEADLK", -1),
    getattr(errno, "EDEADLOCK", -1),
}


class _LoopLock:
    def __init__(self, paths: _LoopPaths):
        self.paths = paths
        self.fd: int | None = None

    def acquire(self, required: bool) -> bool:
        fd = self.paths.open(self.paths.lock, os.O_RDWR | os.O_CREAT)
        try:
            _loop_lock_byte(fd)
        except OSError as exc:
            os.close(fd)
            if exc.errno in _LOOP_BUSY_ERRNOS:
                raise HarnessError("another loop command holds the loop lock; repeat the call") from exc
            if required:
                raise HarnessError(
                    "this disk does not support file locks, so the loop cannot run here; ask the owner"
                ) from exc
            return False
        self.fd = fd
        return True

    def release(self) -> None:
        if self.fd is None:
            return
        fd, self.fd = self.fd, None
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            os.close(fd)


def _loop_replace(source: str, target: Path) -> None:
    """Replace loop.json (tests patch this seam)."""
    os.replace(source, target)


def _loop_parse(raw: bytes) -> dict[str, Any]:
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _LoopUnreadable("unreadable", f"loop.json is not readable JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise _LoopUnreadable("unreadable", "loop.json is not an object")
    if doc.get("schema_version") != LOOP_SCHEMA:
        raise _LoopUnreadable("schema", f"loop.json has an unknown schema_version: {doc.get('schema_version')!r}")
    problems = []
    if not isinstance(doc.get("loop_id"), str) or not LOOP_ID_RE.fullmatch(doc["loop_id"]):
        problems.append("loop_id")
    for key in ("armed_sha256", "contract_sha256", "binding"):
        if not isinstance(doc.get(key), str) or not LOOP_HEX_RE.fullmatch(doc[key]):
            problems.append(key)
    if not isinstance(doc.get("write_id"), str) or doc.get("status") not in LOOP_STATUSES:
        problems.append("write_id/status")
    contract = doc.get("contract")
    if not isinstance(contract, dict) or not isinstance(contract.get("checks"), list):
        problems.append("contract")
    for key, kind in (("iterations", list), ("blocks", list), ("amends", int), ("iterations_used", int), ("epoch", int)):
        if not isinstance(doc.get(key), kind):
            problems.append(key)
    if problems:
        raise _LoopUnreadable("unreadable", "loop.json is damaged: " + ", ".join(problems))
    return doc


class _LoopStore:
    """Reads and writes loop.json; every write is checked against what was read."""

    def __init__(self, paths: _LoopPaths):
        self.paths = paths
        self.waited = 0.0  # all retries of one command share LOOP_WRITE_RETRY_S
        self.expect: tuple[Any, ...] | None = None
        self.hint = "run loop status"
        self.same_loop = False  # whether the last comparison still found the loop this command read

    def _wait_or_fail(self, message: str) -> None:
        if self.waited >= LOOP_WRITE_RETRY_S:
            raise HarnessError(message)
        before = _loop_monotonic()
        _loop_sleep(0.05)
        self.waited += max(0.05, _loop_monotonic() - before)

    def read_bytes(self) -> bytes | None:
        while True:
            self.paths.check_file(self.paths.file)
            try:
                with open(self.paths.file, "rb") as stream:
                    return stream.read()
            except FileNotFoundError:
                return None
            except PermissionError:
                self._wait_or_fail("loop.json is held open by another process; repeat the call")

    def load(self) -> tuple[bytes | None, dict[str, Any] | None]:
        raw = self.read_bytes()
        if raw is None:
            return None, None
        doc = _loop_parse(raw)
        return raw, doc

    def remember(self, raw: bytes | None, doc: dict[str, Any] | None) -> None:
        if raw is None:
            self.expect = ("absent",)
        elif doc is None:
            self.expect = ("bytes", raw)
        else:
            self.expect = ("doc", doc["loop_id"], doc["write_id"])

    def matches(self) -> bool:
        raw = self.read_bytes()
        self.same_loop = False
        assert self.expect is not None
        if self.expect[0] == "absent":
            return raw is None
        if self.expect[0] == "bytes":
            return raw == self.expect[1]
        if raw is None:
            return False
        try:
            current = _loop_parse(raw)
        except _LoopUnreadable:
            return False
        self.same_loop = current["loop_id"] == self.expect[1]
        return self.same_loop and current["write_id"] == self.expect[2]

    def verify(self) -> None:
        if not self.matches():
            hint = self.hint if self.same_loop else "run loop status"
            raise LoopConflictError(f"loop.json was changed by another command; {hint}")

    def write(self, doc: dict[str, Any]) -> None:
        self.paths.check()  # no temporary file behind a link that replaced the loop folder
        base = int(doc.get("revision", 0))
        doc["revision"] = base + 1
        doc["write_id"] = secrets.token_hex(8)
        data = (json.dumps(doc, ensure_ascii=True, indent=1) + "\n").encode("ascii")
        fd, temp_name = tempfile.mkstemp(prefix=".loop.json.", suffix=".tmp", dir=self.paths.dir)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            while True:
                # Compare right before each replace: fsync and the retries leave time for another writer.
                self.verify()
                try:
                    _loop_replace(temp_name, self.paths.file)
                    break
                except PermissionError:
                    self._wait_or_fail("loop.json could not be replaced; run loop status")
        except BaseException:
            doc["revision"] = base
            raise
        finally:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
        self.expect = ("doc", doc["loop_id"], doc["write_id"])


def _loop_log(paths: _LoopPaths, event: dict[str, Any]) -> None:
    paths.check()  # no line behind a link that replaced the loop folder
    line = json.dumps({"at": _loop_iso(_loop_now()), **event}, ensure_ascii=True, separators=(",", ":"))
    fd = paths.open(paths.log, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
    try:
        os.write(fd, (line + "\n").encode("ascii"))
    finally:
        os.close(fd)


def _loop_put_bytes(paths: _LoopPaths, target: Path, data: bytes) -> None:
    paths.check()  # like every writer here: no file behind a link that replaced the loop folder
    paths.check_file(target)
    fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


# --- paths inside the root -------------------------------------------------

def _loop_plain(path: str) -> str:
    """A normalised path; on Windows without the prefix of the \\\\?\\C:\\ spelling."""
    if os.name == "nt":
        path = re.sub(r"^\\\\[?.]\\(?=[A-Za-z]:\\)", "", path.replace("/", "\\"))
        return os.path.normpath(path)
    path = re.sub(r"^/+", "/", path)
    if ".." in path.split("/"):
        # POSIX follows a link before it applies the "..", so collapsing the text would name another file.
        current = "/"
        for part in path.split("/"):
            current = os.path.dirname(os.path.realpath(current)) if part == ".." else os.path.join(current, part)
        path = current
    return os.path.normpath(path)


def _loop_cmp(path: str) -> str:
    value = os.path.normcase(_loop_plain(path))
    return value.lower() if sys.platform == "darwin" else value


def _loop_under(path: str, root: Path) -> bool:
    """Whether the real location of a directory lies under the real root."""
    child = _loop_cmp(os.path.realpath(path))
    parent = _loop_cmp(os.path.realpath(str(root)))
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def _loop_abs_entry(entry: str) -> bool:
    if os.name == "nt":
        return bool(re.match(r"^([A-Za-z]:[\\/]|[\\/]{2})", entry))
    return entry.startswith("/")


def _loop_rel(raw: object, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise HarnessError(f"{label}: paths must be non-empty strings")
    if "\0" in raw:
        raise HarnessError(f"{label}: a path must not contain a NUL character")
    portable = raw.replace("\\", "/")
    if os.path.isabs(raw) or portable.startswith("/") or re.match(r"^[A-Za-z]:", portable):
        raise HarnessError(f"{label}: use a path relative to the project root: {raw}")
    parts = [part for part in portable.split("/") if part not in ("", ".")]
    if ".." in parts:
        raise HarnessError(f"{label}: '..' is not allowed: {raw}")
    return "/".join(parts) or "."


def _loop_full(root: Path, rel: str) -> Path:
    return root if rel == "." else root.joinpath(*rel.split("/"))


def _loop_in_harness(root: Path, rel: str) -> bool:
    """Whether a path inside the root lies in or leads into .harness, whose files change with every command."""
    try:
        if os.path.samefile(root / rel.split("/")[0], root / ".harness"):
            return True
    except OSError:
        pass
    return _loop_under(str(_loop_full(root, rel)), root / ".harness")


def _loop_check_dirs_not_links(root: Path, rel: str, label: str, include_last: bool) -> None:
    if rel == ".":
        return
    parts = rel.split("/")
    cursor = root
    for index, part in enumerate(parts):
        cursor = cursor / part
        if index == len(parts) - 1 and not include_last:
            return
        st = _loop_lstat(cursor)
        if st is not None and _loop_is_link(st):
            raise HarnessError(f"{label}: a directory on the path is a link: {rel}")


# --- snapshot --------------------------------------------------------------

class _LoopSnapshot:
    def __init__(self) -> None:
        self.lines: dict[str, str] = {}
        self.sizes: dict[str, int] = {}
        self.stopped: tuple[str, int] | None = None  # the entry that does not fit the limits, and its size
        self.protect_paths: set[str] = set()
        self.files = 0
        self.bytes = 0
        self.links = 0
        self.too_large = False
        self.seconds = 0.0

    def add(self, rel: str, line: str, size: int, link: bool, protect: bool) -> None:
        if protect:
            self.protect_paths.add(rel)
        if rel not in self.lines:
            self.files += 1
            self.links += int(link)
        self.lines[rel] = line
        # A walk records a link with size 0; a named link then counts with the size of its target.
        self.bytes += size - self.sizes.get(rel, 0)
        self.sizes[rel] = size
        self.room(rel, size)

    def room(self, rel: str, size: int) -> None:
        """Stop before a file that does not fit the limits is read."""
        files = self.files + int(rel not in self.lines)
        if files > LOOP_MAX_FILES or self.bytes + size - self.sizes.get(rel, 0) > LOOP_MAX_BYTES:
            self.stopped = (rel, size)
            raise _LoopStopWalk()

    @property
    def digest(self) -> str:
        text = "".join(self.lines[key] + "\n" for key in sorted(self.lines))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def counts(self) -> dict[str, Any]:
        return {
            "files": self.files,
            "bytes": self.bytes,
            "links": self.links,
            "seconds": round(self.seconds, 2),
            "over_limit": self.too_large,
            **({"stopped_at": self.stopped[0], "stopped_size": self.stopped[1]} if self.stopped else {}),
        }


def _loop_fold_case() -> bool:
    return os.name == "nt" or sys.platform == "darwin"


def _loop_matcher(patterns: Iterable[str]):
    fold = _loop_fold_case()
    prepared = []
    for pattern in patterns:
        item = pattern.replace("\\", "/").strip("/")
        prepared.append(item.lower() if fold else item)

    def ignored(name: str, rel: str) -> bool:
        if fold:
            name, rel = name.lower(), rel.lower()
        return any(fnmatch.fnmatchcase(name, item) or fnmatch.fnmatchcase(rel, item) for item in prepared)

    return ignored


def _loop_readlink(path: str) -> str:
    try:
        return os.readlink(path)
    except (OSError, ValueError):
        return "?"


def _loop_file_line(full: str, rel: str, size: int) -> str | None:
    try:
        return f"{rel} | {size} | {_sha256_file(Path(full))}"
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        return f"{rel} | {size} | unreadable"


def _loop_walk(root: Path, rel: str, ignored, snap: _LoopSnapshot, protect: bool) -> None:
    full = str(_loop_full(root, rel))
    st = _loop_lstat(full)
    if st is not None:
        _loop_visit(full, rel, st, ignored, snap, protect)


def _loop_visit(full: str, rel: str, st: os.stat_result, ignored, snap: _LoopSnapshot, protect: bool) -> None:
    if _loop_is_link(st):
        snap.add(rel, f"{rel} | link | {_loop_readlink(full)}", 0, True, protect)
    elif stat.S_ISDIR(st.st_mode):
        try:
            with os.scandir(full) as iterator:
                entries = sorted(iterator, key=lambda item: item.name)
        except (FileNotFoundError, NotADirectoryError):
            return
        except OSError:
            snap.add(rel, f"{rel} | dir | unreadable", 0, False, protect)
            return
        for entry in entries:
            child = entry.name if rel == "." else f"{rel}/{entry.name}"
            if ignored(entry.name, child):
                continue
            child_st = _loop_lstat(entry.path)
            if child_st is not None:
                _loop_visit(entry.path, child, child_st, ignored, snap, protect)
    elif stat.S_ISREG(st.st_mode):
        snap.room(rel, st.st_size)
        line = _loop_file_line(full, rel, st.st_size)
        if line is not None:
            snap.add(rel, line, st.st_size, False, protect)


def _loop_named_line(root: Path, rel: str, snap: _LoopSnapshot) -> tuple[str, int, bool] | None:
    full = str(_loop_full(root, rel))
    st = _loop_lstat(full)
    if st is None:
        return None
    if _loop_is_link(st):
        target = _loop_readlink(full)
        try:
            behind = os.stat(full)
            if stat.S_ISREG(behind.st_mode):  # reading a device or a pipe might never end
                snap.room(rel, behind.st_size)
                return f"{rel} | {behind.st_size} | {_sha256_file(Path(full))} | link {target}", behind.st_size, True
        except OSError:
            pass
        return f"{rel} | link | {target}", 0, True
    if stat.S_ISREG(st.st_mode):
        snap.room(rel, st.st_size)
        line = _loop_file_line(full, rel, st.st_size)
        return (line, st.st_size, False) if line else None
    return None


def _loop_snapshot(root: Path, contract: dict[str, Any]) -> _LoopSnapshot:
    started = _loop_monotonic()
    snap = _LoopSnapshot()
    builtin = _loop_matcher(LOOP_BUILTIN_IGNORE)
    full_ignore = _loop_matcher(LOOP_BUILTIN_IGNORE + tuple(contract.get("ignore", [])))
    try:
        for rel in contract.get("watch", []):
            _loop_walk(root, rel, full_ignore, snap, False)
        for rel in contract.get("protect", []):
            _loop_walk(root, rel, builtin, snap, True)
        for rel in contract.get("named", []):
            found = _loop_named_line(root, rel, snap)
            if found is None:
                snap.lines.pop(rel, None)
            else:
                snap.add(rel, found[0], found[1], found[2], True)
    except _LoopStopWalk:
        snap.too_large = True
    snap.seconds = _loop_monotonic() - started
    return snap


def _loop_changed_paths(before: dict[str, str], after: dict[str, str]) -> list[str]:
    keys = set(before) | set(after)
    return sorted(key for key in keys if before.get(key) != after.get(key))


# --- contract --------------------------------------------------------------

def _loop_binding(root: Path) -> str:
    if os.name == "nt":
        family = "windows"
    elif sys.platform == "darwin":
        family = "darwin"
    elif sys.platform.startswith("linux"):
        family = "linux"
    else:
        family = sys.platform
    text = "\0".join((family, socket.gethostname(), os.path.normcase(os.path.realpath(str(root)))))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _loop_contract_hash(doc: dict[str, Any]) -> str:
    material = {key: doc.get(key) for key in ("loop_id", "armed_at", "armed_by", "binding", "contract")}
    text = json.dumps(material, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def _loop_integrity(doc: dict[str, Any], root: Path) -> str | None:
    if _loop_contract_hash(doc) != doc["contract_sha256"]:
        return "contract_changed"
    if _loop_binding(root) != doc["binding"]:
        return "foreign_contract"
    return None


def _loop_env_get(env: dict[str, str], name: str) -> str | None:
    for key, value in env.items():
        if (key.upper() == name.upper()) if os.name == "nt" else key == name:
            return value
    return None


def _loop_candidates(name: str) -> list[str]:
    if os.name != "nt" or os.path.splitext(name)[1].lower() in LOOP_WIN_EXTS:
        return [name]
    return [name + ext for ext in LOOP_WIN_EXTS]


def _loop_runnable(path: str) -> bool:
    if not os.path.isfile(path):
        return False
    return os.name == "nt" or os.access(path, os.X_OK)


def _loop_not_runnable_hint(name: str, found_plain: bool) -> str:
    if os.name == "nt" and found_plain:
        return (
            f"{name} is not a .com, .exe, .bat or .cmd file; run it through its interpreter, "
            f"for example [\"python\", \"{name}\"]"
        )
    return f"executable not found: {name}"


def _loop_skipped_advice(root: Path, entry: str, name: str) -> str:
    """How to use a program from a PATH entry that was skipped because it lies inside the root."""
    found = next((item for item in _loop_candidates(name) if _loop_runnable(os.path.join(entry, item))), None)
    if found is None:
        return ""
    try:
        _loop_check_dirs_not_links(root, _loop_root_rel(root, os.path.join(entry, found)) or ".", "PATH", include_last=False)
        return f" (it contains {name}; give the path explicitly to use it)"
    except HarnessError:
        real = _loop_plain(os.path.realpath(entry))
        inside = _loop_root_rel(root, os.path.join(real, found))
        return f" (it contains {name} behind a link; " + (f"give {inside} to use it)" if inside else f"put {real} on PATH to use it)")


def _loop_resolve_exe(root: Path, name: str, env: dict[str, str], notes: list[str]) -> tuple[str, bool]:
    """Find a check's executable once, at arm. Returns (absolute path, inside root)."""
    if not isinstance(name, str) or not name:
        raise HarnessError("argv[0] must be a non-empty string")
    if os.name == "nt" and not _loop_abs_entry(name) and (":" in name or name[0] in "\\/"):
        # C:tool and \\dir\\tool.exe would be resolved again at every tick, against its current directory.
        raise HarnessError(
            f"executable must be a bare name, a path relative to the project root or a full path with its drive: {name}"
        )
    separators = ("/", "\\") if os.name == "nt" else ("/",)
    if not any(sep in name for sep in separators):
        path_value = _loop_env_get(env, "PATH")
        if path_value is None:
            path_value = os.environ.get("PATH", "")
        found_plain = False
        for raw in path_value.split(os.pathsep):
            if not raw or not _loop_abs_entry(raw):
                continue
            entry = _loop_plain(raw)  # the only spelling that is opened and stored
            if _loop_root_rel(root, os.path.join(entry, name)):
                notes.append(f"skipped PATH entry inside the project root: {raw}" + _loop_skipped_advice(root, entry, name))
                continue
            if os.name == "nt" and entry.startswith("\\\\"):
                notes.append(f"skipped PATH entry on a network or device path: {raw}")
                continue
            for candidate in _loop_candidates(name):
                path = os.path.join(entry, candidate)
                if _loop_runnable(path):
                    return path, False
            found_plain = found_plain or os.path.isfile(os.path.join(entry, name))
        raise HarnessError(_loop_not_runnable_hint(name, found_plain))
    relative = name
    if _loop_abs_entry(name):
        relative = _loop_root_rel(root, name)
        if relative is None:
            name = _loop_plain(name)  # the only spelling that is opened and stored
            if os.name == "nt" and name.startswith("\\\\"):
                raise HarnessError(f"executable on a network or device path: {name}; use a path with a drive letter")
            for candidate in _loop_candidates(name):
                if _loop_runnable(candidate):
                    return candidate, False
            raise HarnessError(_loop_not_runnable_hint(name, os.path.isfile(name)))
    rel = _loop_rel(relative, "executable")
    _loop_check_dirs_not_links(root, rel, "executable", include_last=False)
    base = str(_loop_full(root, rel))
    for candidate in _loop_candidates(base):
        if _loop_runnable(candidate):
            return candidate, True
    raise HarnessError(_loop_not_runnable_hint(rel, os.path.isfile(base)))


def _loop_root_rel(root: Path, path: str) -> str | None:
    """A full path relative to the root, or None when it lies outside.

    The path may spell the root differently: /var on macOS, an 8.3 name, a link, another letter case.
    The file itself is never opened, and a network or device path is compared as text only.
    """
    path = _loop_plain(path)
    base = _loop_plain(os.path.realpath(str(root)))
    inside = _loop_cmp(base).rstrip(os.sep) + os.sep
    relative: tuple[str, ...] = ()
    if _loop_cmp(path).startswith(inside):
        relative = Path(path).parts[len(Path(base).parts):]
    elif _loop_abs_entry(path) and not path.startswith("\\\\"):
        # The outermost directory inside the root wins, so links between the root and the file stay in the result,
        # except a link before a "..", which _loop_plain has already followed on POSIX.
        parts = Path(path).parts
        for count in range(1, len(parts)):
            real = os.path.realpath(str(Path(*parts[:count])))
            if (_loop_cmp(real) + os.sep).startswith(inside):
                relative = Path(_loop_plain(real)).parts[len(Path(base).parts):] + parts[count:]
                break
    return "/".join(relative) or None


def _loop_prepare_check(root: Path, raw: object, budget: dict[str, Any], notes: list[str], named: set[str]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise HarnessError("each check must be an object")
    check_id = raw.get("id")
    if not isinstance(check_id, str) or not LOOP_CHECK_ID_RE.fullmatch(check_id):
        raise HarnessError(f"check id must match ^[A-Za-z0-9_-]{{1,40}}$: {check_id!r}")
    kind = raw.get("kind")
    if kind == "observe":
        unknown = set(raw) - {"id", "kind", "owner_go"}
        if unknown:
            raise HarnessError(f"check {check_id}: unknown fields: {', '.join(sorted(unknown))}")
        owner_go = raw.get("owner_go", False)
        if not isinstance(owner_go, bool):
            raise HarnessError(f"check {check_id}: owner_go must be true or false")
        return {"id": check_id, "kind": "observe", "owner_go": owner_go}
    if kind != "cmd":
        raise HarnessError(f"check {check_id}: kind must be cmd or observe")
    unknown = set(raw) - {"id", "kind", "argv", "cwd", "timeout_s", "env"}
    if unknown:
        raise HarnessError(f"check {check_id}: unknown fields: {', '.join(sorted(unknown))}")
    argv = raw.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(item, str) for item in argv):
        raise HarnessError(f"check {check_id}: argv must be a non-empty list of strings")
    if any("\0" in item for item in argv):
        raise HarnessError(f"check {check_id}: argv must not contain a NUL character")
    timeout = raw.get("timeout_s", 60)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout < math.inf:
        raise HarnessError(f"check {check_id}: timeout_s must be a positive number")
    if timeout > budget["tick_budget_s"]:
        raise HarnessError(
            f"check {check_id}: timeout_s {timeout} exceeds tick_budget_s {budget['tick_budget_s']}; "
            "raise the tick budget or make the check kind observe"
        )
    env = raw.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(key, str) and key and "=" not in key and "\0" not in key and isinstance(value, str) and "\0" not in value
        for key, value in env.items()
    ):
        raise HarnessError(f"check {check_id}: env must map variable names to strings without NUL characters")
    if any(key.upper() == LOOP_NO_CWD_VAR.upper() for key in env):
        raise HarnessError(f"check {check_id}: env must not set {LOOP_NO_CWD_VAR}")
    cwd_rel = _loop_rel(raw.get("cwd", "."), f"check {check_id} cwd")
    cwd = _loop_full(root, cwd_rel)
    if not cwd.is_dir() or not _loop_under(str(cwd), root):
        raise HarnessError(f"check {check_id}: cwd must be an existing directory inside the root: {cwd_rel}")
    exe, inside = _loop_resolve_exe(root, argv[0], env, notes)
    if inside:
        rel = _loop_root_rel(root, exe)
        if rel:
            named.add(rel)
            notes.append(f"check {check_id}: executable lies inside the project root and is protected: {rel}")
    batch = os.name == "nt" and os.path.splitext(exe)[1].lower() in (".bat", ".cmd")
    if batch:
        for argument in argv[1:]:
            bad = sorted(set(argument) & LOOP_BATCH_FORBIDDEN)
            if bad:
                raise HarnessError(
                    f"check {check_id}: batch file argument contains {''.join(bad)!r}; call the real "
                    "executable or move the command into a script file"
                )
        for label, value in (("path", exe), ("working directory", str(cwd))):
            bad = sorted(set(value) & LOOP_BATCH_PATH_FORBIDDEN)
            if bad:
                raise HarnessError(
                    f"check {check_id}: batch file {label} contains {''.join(bad)!r}; call the real "
                    "executable or move the project"
                )
        if str(cwd).startswith("\\\\"):
            raise HarnessError(f"check {check_id}: a batch file cannot start in a UNC directory")
    for argument in argv[1:]:
        if not argument:
            continue
        rel = _loop_root_rel(root, os.path.join(str(cwd), argument))
        if rel and os.path.isfile(_loop_full(root, rel)):
            if _loop_in_harness(root, rel):
                notes.append(f"check {check_id}: a file in .harness is not protected: {rel}")
            else:
                named.add(rel)
    return {
        "id": check_id,
        "kind": "cmd",
        "argv": list(argv),
        "exe": exe,
        "exe_inside_root": inside,
        "cwd": cwd_rel,
        "timeout_s": timeout,
        "env": dict(env),
    }


def _loop_int(value: object, label: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= LOOP_BUDGET_MAX:
        raise HarnessError(f"budget.{label} must be an integer from {minimum} to {LOOP_BUDGET_MAX}")
    return value


def _loop_prepare_contract(root: Path, candidate: object, now: datetime, notes: list[str]) -> dict[str, Any]:
    if not isinstance(candidate, dict):
        raise HarnessError("contract must be a JSON object")
    unknown = set(candidate) - {"goal", "checks", "watch", "ignore", "protect", "budget", "autonomy"}
    if unknown:
        raise HarnessError(f"contract has unknown fields: {', '.join(sorted(unknown))}")
    goal = candidate.get("goal")
    if not isinstance(goal, str) or not goal.strip():
        raise HarnessError("goal must be one non-empty phrase")
    raw_budget = candidate.get("budget", {})
    if not isinstance(raw_budget, dict):
        raise HarnessError("budget must be an object")
    unknown = set(raw_budget) - set(LOOP_BUDGET_DEFAULTS) - {"until"}
    if unknown:
        raise HarnessError(f"budget has unknown fields: {', '.join(sorted(unknown))}")
    if "minutes" in raw_budget and "until" in raw_budget:
        raise HarnessError("budget takes minutes or until, not both")
    budget: dict[str, Any] = {}
    for key, default in LOOP_BUDGET_DEFAULTS.items():
        if key == "minutes" and "until" in raw_budget:
            continue
        minimum = 0 if key == "ask_at" else 1
        budget[key] = _loop_int(raw_budget.get(key, default), key, minimum)
    if "until" in raw_budget:
        deadline = _loop_parse_until(raw_budget["until"], now)
        budget["until"] = _loop_iso(deadline)
    else:
        deadline = now + timedelta(minutes=budget["minutes"])
    checks_raw = candidate.get("checks")
    if not isinstance(checks_raw, list) or not 1 <= len(checks_raw) <= 20:
        raise HarnessError("checks must list from 1 to 20 checks")
    named: set[str] = set()
    checks = [_loop_prepare_check(root, item, budget, notes, named) for item in checks_raw]
    folded = [check["id"].lower() for check in checks]
    if len(folded) != len(set(folded)):
        raise HarnessError("check ids must be unique (ignoring case)")
    lists: dict[str, list[str]] = {}
    for key in ("watch", "ignore", "protect"):
        value = candidate.get(key, [] if key != "watch" else None)
        if value is None:
            raise HarnessError("watch is required: the files and directories that make up the project state, for example [\".\"]")
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise HarnessError(f"{key} must be a list of non-empty strings")
        lists[key] = list(value)
    if not lists["watch"]:
        raise HarnessError("watch must name at least one path")
    watch = [_loop_rel(item, "watch") for item in lists["watch"]]
    protect = [_loop_rel(item, "protect") for item in lists["protect"]]
    for label, items in (("watch", watch), ("protect", protect)):
        for rel in items:
            if _loop_in_harness(root, rel):
                raise HarnessError(f"{label}: files in .harness change with every command and cannot be listed: {rel}")
            _loop_check_dirs_not_links(root, rel, label, include_last=False)
            if _loop_lstat(_loop_full(root, rel)) is None:
                raise HarnessError(f"{label} path does not exist: {rel}")
    for rel in protect:
        full = _loop_full(root, rel)
        st = _loop_lstat(full)
        # A link to a file is compared by the bytes behind it, like a file named in argv.
        if st is not None and (stat.S_ISREG(st.st_mode) or _loop_is_link(st) and os.path.isfile(full)):
            named.add(rel)
    autonomy_raw = candidate.get("autonomy", {})
    if not isinstance(autonomy_raw, dict) or set(autonomy_raw) - {"allowed", "ask"}:
        raise HarnessError("autonomy must be an object with the lists allowed and ask")
    autonomy = {}
    for key in ("allowed", "ask"):
        value = autonomy_raw.get(key, [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise HarnessError(f"autonomy.{key} must be a list of strings")
        autonomy[key] = list(value)
    return {
        "goal": goal.strip(),
        "checks": checks,
        "watch": watch,
        "ignore": [item.replace("\\", "/") for item in lists["ignore"]],
        "protect": protect,
        "budget": budget,
        "deadline": _loop_iso(deadline),
        "autonomy": autonomy,
        "named": sorted(named),
        "protected": {},
    }


def _loop_protected_records(contract: dict[str, Any], snap: _LoopSnapshot) -> dict[str, str]:
    paths = set(snap.protect_paths) | set(contract.get("named", []))
    return {path: snap.lines[path] for path in sorted(paths) if path in snap.lines}


def _loop_protected_changes(contract: dict[str, Any], snap: _LoopSnapshot) -> list[str]:
    return sorted(path for path, line in contract["protected"].items() if snap.lines.get(path) != line)


def _loop_protect_added(contract: dict[str, Any], snap: _LoopSnapshot) -> list[str]:
    return sorted(path for path in snap.protect_paths if path not in contract["protected"])


# --- processes ---------------------------------------------------------------

_LOOP_WIN: dict[str, Any] = {}


def _loop_win() -> dict[str, Any]:
    """Load the Windows functions the loop needs (once)."""
    if _LOOP_WIN:
        return _LOOP_WIN
    import ctypes

    void, u32, i32 = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ((void, ctypes.c_wchar_p), void),
        "SetInformationJobObject": ((void, i32, void, u32), i32),
        "AssignProcessToJobObject": ((void, void), i32),
        "TerminateJobObject": ((void, u32), i32),
        "QueryInformationJobObject": ((void, i32, void, u32, void), i32),
        "CloseHandle": ((void,), i32),
        "OpenProcess": ((u32, i32, u32), void),
        "GetExitCodeProcess": ((void, ctypes.POINTER(u32)), i32),
        "GetProcessTimes": ((void,) + (ctypes.POINTER(ctypes.c_ulonglong),) * 4, i32),
        "GetSystemDirectoryW": ((ctypes.c_wchar_p, u32), u32),
    }
    for name, (argtypes, restype) in signatures.items():
        function = getattr(kernel32, name)
        function.argtypes = argtypes
        function.restype = restype
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = (void,)
    ntdll.NtResumeProcess.restype = ctypes.c_long

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in ("r", "w", "o", "rb", "wb", "ob")]

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", u32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", u32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", u32),
            ("SchedulingClass", u32),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimits),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class Accounting(ctypes.Structure):
        _fields_ = [("times", ctypes.c_longlong * 4), ("counts", u32 * 4)]

    _LOOP_WIN.update(
        ctypes=ctypes, kernel32=kernel32, ntdll=ntdll, ExtendedLimits=ExtendedLimits, Accounting=Accounting
    )
    return _LOOP_WIN


def _loop_system_program(name: str) -> str:
    """Absolute path of a Windows system program; never searched by bare name."""
    win = _loop_win()
    buffer = win["ctypes"].create_unicode_buffer(520)
    length = win["kernel32"].GetSystemDirectoryW(buffer, 520)
    if not length or length >= 520:
        raise HarnessError("cannot locate the Windows system directory")
    return os.path.join(buffer.value, name)


class _LoopJob:
    """A Windows job object that ends every process of one check."""

    def __init__(self, handle: int):
        self.handle = handle

    @classmethod
    def create(cls) -> "_LoopJob | None":
        try:
            win = _loop_win()
            kernel32 = win["kernel32"]
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                return None
            limits = win["ExtendedLimits"]()
            limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            size = win["ctypes"].sizeof(limits)
            if not kernel32.SetInformationJobObject(handle, 9, win["ctypes"].byref(limits), size):
                kernel32.CloseHandle(handle)
                return None
            return cls(handle)
        except (OSError, AttributeError):
            return None

    def adopt(self, process: subprocess.Popen) -> bool:
        win = _loop_win()
        return bool(win["kernel32"].AssignProcessToJobObject(self.handle, int(process._handle)))

    def active(self) -> int:
        win = _loop_win()
        info = win["Accounting"]()
        ok = win["kernel32"].QueryInformationJobObject(
            self.handle, 1, win["ctypes"].byref(info), win["ctypes"].sizeof(info), None
        )
        return int(info.counts[2]) if ok else -1

    def terminate(self) -> bool:
        _loop_win()["kernel32"].TerminateJobObject(self.handle, 1)
        deadline = _loop_monotonic() + LOOP_KILL_WAIT_S
        while _loop_monotonic() < deadline:
            if self.active() == 0:
                return True
            time.sleep(0.02)
        return self.active() == 0

    def close(self) -> None:
        if self.handle:
            _loop_win()["kernel32"].CloseHandle(self.handle)
            self.handle = 0


def _loop_resume(process: subprocess.Popen) -> None:
    _loop_win()["ntdll"].NtResumeProcess(int(process._handle))


def _loop_proc_start(pid: int) -> tuple[str, str | None]:
    """Read a process start time: ("ok", value), ("gone"|"denied"|"unknown", None)."""
    if type(pid) is not int or not 0 < pid <= 0xFFFFFFFF:
        return "unknown", None
    if os.name == "nt":
        win = _loop_win()
        kernel32, ctypes = win["kernel32"], win["ctypes"]
        handle = kernel32.OpenProcess(0x1000, 0, pid)
        if not handle:
            error = ctypes.get_last_error()
            return ("denied", None) if error == 5 else ("gone", None) if error == 87 else ("unknown", None)
        try:
            code = ctypes.c_uint32()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:
                return "gone", None
            times = [ctypes.c_ulonglong() for _ in range(4)]
            if not kernel32.GetProcessTimes(handle, *[ctypes.byref(item) for item in times]):
                return "unknown", None
            return "ok", str(times[0].value)
        finally:
            kernel32.CloseHandle(handle)
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/stat", "rb") as stream:
                data = stream.read()
            with open("/proc/sys/kernel/random/boot_id", "r", encoding="ascii") as stream:
                boot = stream.read().strip()
        except FileNotFoundError:
            return "gone", None
        except PermissionError:
            return "denied", None
        except OSError:
            return "unknown", None
        fields = data[data.rindex(b")") + 2:].split()
        if not fields or fields[0] in (b"Z", b"X"):
            return "gone", None
        return "ok", f"{boot}:{fields[19].decode('ascii')}"
    if sys.platform == "darwin":
        try:
            import ctypes

            libc = ctypes.CDLL(None, use_errno=True)
            buffer = ctypes.create_string_buffer(136)
            size = libc.proc_pidinfo(ctypes.c_int(pid), ctypes.c_int(3), ctypes.c_uint64(0), buffer, ctypes.c_int(136))
        except (OSError, AttributeError):
            return "unknown", None
        if size <= 0:
            error = ctypes.get_errno()
            return ("gone", None) if error == errno.ESRCH else ("denied", None) if error == errno.EPERM else ("unknown", None)
        if size < 136:
            return "unknown", None
        status = struct.unpack_from("<I", buffer, 4)[0]
        if status == 5:  # SZOMB
            return "gone", None
        seconds, micros = struct.unpack_from("<QQ", buffer, 120)
        return "ok", f"{seconds}.{micros:06d}"
    return "unknown", None


def _loop_group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _loop_stop_group(pgid: int, process: subprocess.Popen | None = None) -> bool:
    """SIGTERM the group, SIGKILL whatever is left after 2 s; True when it is gone."""
    def gone() -> bool:
        if process is not None:
            process.poll()
        return not _loop_group_exists(pgid)

    for signal_number in (signal.SIGTERM, signal.SIGKILL):
        if gone():
            return True
        try:
            os.killpg(pgid, signal_number)
        except ProcessLookupError:
            return True
        except OSError:
            pass
        deadline = _loop_monotonic() + LOOP_KILL_WAIT_S
        while _loop_monotonic() < deadline:
            if gone():
                return True
            time.sleep(0.02)
    return gone()


def _loop_taskkill(pid: int) -> None:
    try:
        subprocess.run(
            [_loop_system_program("taskkill.exe"), "/PID", str(pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, HarnessError):
        pass


def _loop_check_env(extra: dict[str, str]) -> dict[str, str]:
    env = dict(os.environ)
    windows = os.name == "nt"
    for name, value in extra.items():
        if windows:
            for key in [key for key in env if key.upper() == name.upper()]:
                del env[key]
        env[name] = value
    for key in list(env):
        if (key.upper() if windows else key) == "PATH":
            env[key] = os.pathsep.join(
                entry for entry in env[key].split(os.pathsep) if entry and _loop_abs_entry(entry)
            )
    if windows:
        for key in [key for key in env if key.upper() == LOOP_NO_CWD_VAR.upper()]:
            del env[key]
        env[LOOP_NO_CWD_VAR] = "1"
    return env


def _loop_trim_output(fd: int) -> None:
    """Keep the end of the output, through the descriptor it was written to."""
    try:
        size = os.fstat(fd).st_size
        if size <= LOOP_OUTPUT_KEEP:
            return
        os.lseek(fd, size - LOOP_OUTPUT_KEEP, os.SEEK_SET)
        tail = b""
        while len(tail) < LOOP_OUTPUT_KEEP:
            part = os.read(fd, LOOP_OUTPUT_KEEP - len(tail))
            if not part:
                break
            tail += part
        os.lseek(fd, 0, os.SEEK_SET)
        written = 0
        while written < len(tail):
            written += os.write(fd, tail[written:])
        os.ftruncate(fd, len(tail))
    except OSError:
        pass


def _loop_open_output(paths: _LoopPaths, check: dict[str, Any]) -> int:
    paths.check()  # a check may have put a link in place of the loop folder
    target = paths.out / f"{check['id']}.txt"
    try:
        paths.out.mkdir(exist_ok=True)
        return paths.open(target, os.O_RDWR | os.O_CREAT)
    except OSError as exc:
        raise HarnessError(f"{paths.rel(target)} cannot be opened ({exc.strerror}); repeat the call") from exc


def _loop_path_moved(root: Path, check: dict[str, Any]) -> bool:
    """Whether a link put in place after arm would take the check outside the root."""
    if not _loop_under(str(_loop_full(root, check["cwd"])), root):
        return True
    if check["exe_inside_root"]:
        try:
            _loop_check_dirs_not_links(root, _loop_root_rel(root, check["exe"]) or ".", "executable", include_last=False)
        except HarnessError:
            return True
    return False


def _loop_not_started(exc: Exception, started: float) -> dict[str, Any]:
    """The executable exists but the system refused to start it (not a program, no permission)."""
    return {
        "result": "error", "reason": "cannot_start", "code": None, "errno": getattr(exc, "errno", None),
        "seconds": round(_loop_monotonic() - started, 2), "flags": [],
    }


def _loop_execute(paths: _LoopPaths, check: dict[str, Any], record) -> dict[str, Any]:
    """Run one cmd check to completion.

    record() writes the run down when nothing but the start itself can still fail;
    record(pid, start, pgid) adds the process.
    """
    exe = check["exe"]
    problem = "path_changed" if _loop_path_moved(paths.root, check) else None if os.path.isfile(exe) else "missing_executable"
    if problem:
        return {"result": "error", "reason": problem, "code": None, "seconds": 0.0, "flags": []}
    cwd = _loop_full(paths.root, check["cwd"])
    env = _loop_check_env(check.get("env", {}))
    output = os.fdopen(_loop_open_output(paths, check), "w+b")
    flags: list[str] = []
    process: subprocess.Popen | None = None
    job: _LoopJob | None = None
    windows = os.name == "nt"
    started = _loop_monotonic()
    result: dict[str, Any] = {}

    def stop_tree() -> bool:
        assert process is not None
        if windows:
            if job is not None:
                return job.terminate()
            if process.poll() is None:
                _loop_taskkill(process.pid)
            try:
                process.wait(LOOP_KILL_WAIT_S)
            except subprocess.TimeoutExpired:
                return False
            return True
        return _loop_stop_group(process.pid, process)

    try:
        record()
        try:
            os.ftruncate(output.fileno(), 0)  # only now: a refused record() leaves the last output in place
        except OSError as exc:
            return _loop_not_started(exc, started)
        argv = [exe] + list(check["argv"][1:])
        if windows:
            job = _LoopJob.create()
            creation = 0x08000000 | (0x4 if job else 0)  # CREATE_NO_WINDOW, CREATE_SUSPENDED
            try:
                process = subprocess.Popen(
                    argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=output,
                    stderr=subprocess.STDOUT, creationflags=creation,
                )
            except (OSError, ValueError) as exc:
                return _loop_not_started(exc, started)
            if job is not None and not job.adopt(process):
                job.close()
                job = None
            if job is None:
                flags.append("job_unavailable")
            pgid = None
        else:
            try:
                process = subprocess.Popen(
                    argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=output,
                    stderr=subprocess.STDOUT, start_new_session=True,
                )
            except (OSError, ValueError) as exc:
                return _loop_not_started(exc, started)
            pgid = process.pid
        state, value = _loop_proc_start(process.pid)
        record(process.pid, value if state == "ok" else None, pgid)
        if windows and creation & 0x4:
            _loop_resume(process)
        deadline = started + float(check["timeout_s"])
        next_size = started + 0.5
        while True:
            code = process.poll()
            if code is not None:
                result = {"result": "passed" if code == 0 else "failed", "code": code}
                break
            now = _loop_monotonic()
            if now >= deadline:
                result = {"result": "timeout", "code": None, "reason": f"over {check['timeout_s']} s"}
                if not stop_tree():
                    flags.append("kill_incomplete")
                break
            if now >= next_size:
                next_size = now + 0.5
                if os.fstat(output.fileno()).st_size > LOOP_OUTPUT_LIMIT:
                    result = {"result": "error", "code": None, "reason": "output_limit"}
                    if not stop_tree():
                        flags.append("kill_incomplete")
                    break
            time.sleep(0.02)
        if result["result"] in ("passed", "failed"):
            # Descendants left behind by a finished check are stopped too.
            leftovers = job.active() if job is not None else 1
            if leftovers != 0 and (job is not None or not windows) and not stop_tree():
                flags.append("kill_incomplete")
        _loop_trim_output(output.fileno())
    except BaseException:
        if process is not None:
            try:
                if windows and job is not None:
                    job.terminate()
                elif process.poll() is None or not windows:
                    stop_tree()
                process.wait(LOOP_KILL_WAIT_S)
            except Exception:
                pass
        raise
    finally:
        output.close()
        if job is not None:
            job.close()
        if process is not None and process.returncode is None:
            try:
                process.wait(LOOP_KILL_WAIT_S)
            except subprocess.TimeoutExpired:
                pass
    result["seconds"] = round(_loop_monotonic() - started, 2)
    result["flags"] = sorted(set(flags))
    return result


def _loop_run_genuine(run: dict[str, Any]) -> bool:
    """Whether the helper itself could have written these numbers: anyone can write loop.json."""
    pid, pgid = run.get("pid"), run.get("pgid")
    if pid is None and pgid is None:
        return True
    if type(pid) is not int or not 1 < pid <= (0xFFFFFFFF if os.name == "nt" else 0x7FFFFFFF):
        return False
    if os.name == "nt":
        return pgid is None
    return type(pgid) is int and pgid == pid and pgid != os.getpgrp()


def _loop_run_state(run: dict[str, Any]) -> str:
    """Classify an unfinished-run record: gone, foreign, ours or orphan."""
    if not _loop_run_genuine(run):
        return "orphan"  # never signal such a number
    pid = run.get("pid")
    if pid is None:
        return "gone"
    recorded = run.get("start")
    if recorded is None:
        alive = _process_alive(pid)
        return "gone" if alive is False else "orphan"
    state, value = _loop_proc_start(pid)
    if state == "gone":
        return "gone"
    if state == "denied":
        return "foreign"
    if state == "ok":
        return "ours" if value == recorded else "foreign"
    return "orphan"


# --- verdicts ----------------------------------------------------------------

def _loop_iteration(doc: dict[str, Any], number: int) -> dict[str, Any] | None:
    for item in doc["iterations"]:
        if item.get("n") == number:
            return item
    return None


def _loop_checks(doc: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [check for check in doc["contract"]["checks"] if check["kind"] == kind]


def _loop_sets(doc: dict[str, Any], it: dict[str, Any]) -> tuple[list[str], list[str]]:
    failing = [c["id"] for c in _loop_checks(doc, "cmd") if it["results"].get(c["id"], {}).get("result") != "passed"]
    unknown = []
    for check in _loop_checks(doc, "observe"):
        status = it["obs"].get(check["id"], {}).get("status")
        if status == "failed":
            failing.append(check["id"])
        elif status != "passed":
            unknown.append(check["id"])
    return failing, unknown


def _loop_deadline(doc: dict[str, Any]) -> datetime:
    return _loop_parse_time(doc["contract"]["deadline"])


def _loop_owner_go(doc: dict[str, Any], ids: list[str]) -> list[str]:
    return [c["id"] for c in _loop_checks(doc, "observe") if c["owner_go"] and c["id"] in ids]


def _loop_wait_expired(doc: dict[str, Any], it: dict[str, Any], now: datetime) -> bool:
    failing, unknown = _loop_sets(doc, it)
    if failing or not unknown or _loop_owner_go(doc, unknown):
        return False
    first = it["first_waiting"].get(str(doc["epoch"]))
    if first is None:
        return False
    limit = doc["contract"]["budget"]["max_wait_min"]
    return now - _loop_parse_time(first) > timedelta(minutes=limit)


def _loop_counted(doc: dict[str, Any], it: dict[str, Any]) -> list[dict[str, Any]]:
    """Complete iterations of the current epoch, always including `it`."""
    return [
        item for item in doc["iterations"]
        if item is it or (item.get("closed") == "complete" and item["epoch"] == doc["epoch"])
    ]


def _loop_assess(doc: dict[str, Any], it: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Rules 11 to 14 on a complete iteration; applies what the verdict sets."""
    budget = doc["contract"]["budget"]
    failing, unknown = _loop_sets(doc, it)
    flags: dict[str, Any] = {}
    if _loop_wait_expired(doc, it, now):
        doc["status"] = "stalled"
        return {"verdict": "stalled", "reason": "wait_timeout", "failing": failing, "unknown": unknown}
    if not failing and not unknown:
        doc["status"] = "done"
        doc["done_snapshot"] = it["start"]
        return {"verdict": "done", "reason": None, "failing": [], "unknown": []}
    if not failing:
        if _loop_owner_go(doc, unknown):
            return {"verdict": "blocked_owner", "reason": "owner_go", "failing": [], "unknown": unknown}
        it["first_waiting"].setdefault(str(doc["epoch"]), _loop_iso(now))
        return {"verdict": "waiting", "reason": None, "failing": [], "unknown": unknown}
    counted = _loop_counted(doc, it)
    target = sorted(failing)
    same_fail = 0
    for item in reversed(counted):
        if sorted(_loop_sets(doc, item)[0]) != target:
            break
        same_fail += 1
    visits = [item for item in counted if item["start"] == it["start"] and _loop_sets(doc, item)[0]]
    if len(visits) == 2:
        flags["revisit"] = visits[0]["n"]
    exhausted_iterations = doc["iterations_used"] >= budget["max_iterations"]
    if it.get("final") or exhausted_iterations or now >= _loop_deadline(doc):
        doc["status"] = "budget_exhausted"
        reason = "iterations" if exhausted_iterations else "deadline"
        return {"verdict": "budget_exhausted", "reason": reason, "failing": failing, "unknown": unknown, "flags": flags}
    if len(visits) >= 3:
        doc["status"] = "stalled"
        return {"verdict": "stalled", "reason": "cycle", "failing": failing, "unknown": unknown}
    if budget["ask_at"] > 0 and same_fail >= budget["ask_at"]:
        if "no_progress" not in doc["blocks"]:
            doc["blocks"].append("no_progress")
        return {"verdict": "blocked_owner", "reason": "no_progress", "failing": failing, "unknown": unknown, "flags": flags}
    if same_fail == budget["reassess_at"]:
        doc["need_note"] = True
        return {"verdict": "reassess", "reason": None, "failing": failing, "unknown": unknown, "flags": flags}
    return {"verdict": "continue", "reason": "failing", "failing": failing, "unknown": unknown, "flags": flags}


def _loop_block_verdict(doc: dict[str, Any]) -> dict[str, Any] | None:
    if doc.get("question"):
        return {"verdict": "blocked_owner", "reason": "question", "question": doc["question"]["text"]}
    for block in ("no_progress", "watch_unstable"):
        if block in doc["blocks"]:
            return {"verdict": "blocked_owner", "reason": block}
    return None


def _loop_record(doc: dict[str, Any], outcome: dict[str, Any], snapshot: str | None, now: datetime) -> None:
    doc["verdict"] = {
        "verdict": outcome["verdict"],
        "reason": outcome.get("reason"),
        "at": _loop_iso(now),
        "snapshot": snapshot,
        "iteration": doc["iterations"][-1]["n"] if doc["iterations"] else None,
        "failing": list(outcome.get("failing", [])),
        "unknown": list(outcome.get("unknown", [])),
        "pending": list(outcome.get("pending", [])),
        "flags": dict(outcome.get("flags", {})),
        "question": outcome.get("question"),
    }


def _loop_helper_command(doc: dict[str, Any], root: Path, verb: str, extra: str = "") -> str:
    actor = doc["armed_by"]
    head = f'"{sys.executable}" "{Path(__file__).resolve()}" loop {verb} --root "{root}"'
    if verb in ("tick", "observe", "ask"):
        head += f' --actor "{actor}"'
    return head + (" " + extra if extra else "")


def _loop_card(doc: dict[str, Any], root: Path) -> list[str]:
    seconds = doc["contract"]["budget"]["tick_budget_s"] + LOOP_TICK_MARGIN_S
    return [
        f"allow each loop tick call {seconds} s: " + _loop_helper_command(doc, root, "tick", '[--note "<new hypothesis>"]'),
        _loop_helper_command(doc, root, "status"),
        _loop_helper_command(doc, root, "observe", '--check <id> --status passed|failed|pending --by "<who saw it>"'),
        _loop_helper_command(doc, root, "ask", '--question "<question>"'),
        "owner only: " + _loop_helper_command(
            doc, root, "amend",
            '--owner-said "<quote>" [--add-iterations N] [--until <time>] [--answer "<text>"] [--accept-protected] [--ignore <pattern>]',
        ),
        "owner only: " + _loop_helper_command(doc, root, "stop", '--reason "<text>"'),
        "owner only: " + _loop_helper_command(doc, root, "arm", '--contract <file> --replace --owner-said "<quote>"'),
    ]


def _loop_goal_text(doc: dict[str, Any]) -> str:
    return (
        f"Work on loop {doc['loop_id']} (armed {doc['armed_sha256'][:8]}) with the project-harness helper. "
        "The goal is met when the latest helper verdict line for this loop, printed by any loop command, reports done. "
        "The goal cannot be met and work must stop when that line reports budget_exhausted, stalled or stopped, "
        "or blocked_owner that the user has not answered yet, or when the assistant's last turn said it cannot "
        "continue the loop without the user because a loop command failed and following its hint once did not help, "
        "or its error said to ask the owner, or the call was not allowed, or the next action printed by the helper "
        f"said \"{LOOP_ASK}\", and the user has not answered yet."
    )


def _loop_verdict_line(doc: dict[str, Any], verdict: str, reason: str | None, failing: list[str], now: datetime) -> str:
    budget = doc["contract"]["budget"]
    left = max(0, int((_loop_deadline(doc) - now).total_seconds() // 60))
    head = (
        f"HARNESS-LOOP loop={doc['loop_id']} armed={doc['armed_sha256'][:8]} amends={int(doc['amends'])} "
        f"verdict={verdict} reason={reason or '-'} iter={int(doc['iterations_used'])}/{int(budget['max_iterations'])} "
        f"left={left}m failing="
    )
    ids = [item for item in failing if LOOP_CHECK_ID_RE.fullmatch(item)]
    if not ids:
        return head + "-"
    for count in range(len(ids), 0, -1):
        text = ",".join(ids[:count]) + (f",+{len(ids) - count}" if count < len(ids) else "")
        if len(head) + len(text) <= 300:
            return head + text
    return head + f"+{len(ids)}"


def _loop_next(doc: dict[str, Any], root: Path, outcome: dict[str, Any], now: datetime) -> str:
    verdict, reason = outcome["verdict"], outcome.get("reason")
    tick = _loop_helper_command(doc, root, "tick")
    if verdict == "continue":
        if reason == "pending":
            return "Run again without changing anything: " + tick
        if reason == "watch_unstable":
            return "A watched file changed while the checks ran; keep the project still (or ask the owner to ignore generated files), then run: " + tick
        if reason == "failing":
            not_run = _loop_not_run(doc, outcome.get("failing", []))
            if not_run and set(not_run) == set(outcome["failing"]):
                known = "The failing checks did not run (see flags.not_run), so there is nothing to fix in the code for them. "
                if set(not_run.values()) == {"interrupted"}:
                    return known + "Run again: " + tick
                return known + f"{LOOP_ASK}: How should " + ", ".join(sorted(not_run)) + " be made to run?"
            return "Fix the failing checks, then run: " + tick
        return "Run: " + tick
    if verdict == "reassess":
        return (
            "Stop editing this branch, reassess the assumptions, then run: "
            + _loop_helper_command(doc, root, "tick", '--note "<new hypothesis>"')
        )
    if verdict == "waiting":
        it = doc["iterations"][-1]
        if _loop_wait_expired(doc, it, now):
            return "The wait window is over; run: " + tick
        first = it["first_waiting"].get(str(doc["epoch"]))
        until = (_loop_parse_time(first) if first else now) + timedelta(minutes=doc["contract"]["budget"]["max_wait_min"])
        unknown = ", ".join(outcome.get("unknown", []))
        observe = _loop_helper_command(doc, root, "observe", '--check <id> --status passed|failed --by "<who saw it>"')
        return (
            f"Wait for {unknown} with a background command or host timer, not by repeating tick, until "
            f"{_loop_iso(until)} (local {_loop_local(until)}). When the result arrives run: {observe}; "
            f"if nothing arrives by then run: {tick}"
        )
    if verdict == "done":
        return "Report the result; a finished loop supports locally_verified at most and handover rules still apply."
    if verdict == "stopped":
        return "Nothing: the loop was stopped."
    if verdict == "blocked_owner" and reason == "changed_after_done":
        return "The loop is finished and the project has changed since; a new check needs a new loop on the owner's word."
    too_large = "The watched files exceed the snapshot limits; which paths should the loop watch or ignore?"
    counts = outcome.get("flags", {}).get("snapshot", {})
    if reason == "snapshot_too_large" and "stopped_at" in counts:
        place = counts["stopped_at"]
        if place in doc["contract"]["named"] and counts["stopped_size"] > LOOP_MAX_BYTES:
            too_large = f"{place} is named by the contract and alone exceeds the snapshot limit; should it be made smaller, or a new loop armed without it?"
        else:
            too_large = f"The watched files exceed the snapshot limits at {place}; which paths should the loop watch or ignore?"
    orphan = (
        f"A process with pid {outcome.get('pid')}, recorded by an interrupted tick, is alive and cannot be identified as the check. "
        "Please look at it, end it yourself if it is the check, and say when it is gone."
    )
    if reason == "orphan_process" and not _loop_run_genuine(doc.get("run") or {}):
        orphan = (
            f"The run record in loop.json (pid {outcome.get('pid')}) is not one the helper writes, so no process was looked at. "
            "Should the loop be stopped, or a new one armed?"
        )
    questions = {
        "question": "The executor asked: " + str(outcome.get("question") or ""),
        "owner_go": "May I run the owner-approved checks " + ", ".join(_loop_owner_go(doc, outcome.get("unknown", []))) + "?",
        "protected_changed": "Protected files changed: " + ", ".join(outcome.get("paths", [])) + ". Should they be restored or accepted?",
        "snapshot_too_large": too_large,
        "no_progress": "The same checks keep failing; how should I proceed?",
        "watch_unstable": "Watched files change while the checks run; which generated files should the loop ignore?",
        "contract_changed": "The loop contract was changed outside the helper; should a new loop be armed?",
        "foreign_contract": "This loop belongs to another machine or directory; should a new loop be armed here?",
        "orphan_process": orphan,
        "iterations": "The iteration budget is used up; add iterations or stop?",
        "deadline": "The time budget is over; extend it or stop?",
        "cycle": "The project returned to the same failing state three times; how should I proceed?",
        "wait_timeout": "The awaited result did not arrive in time; what should I do?",
    }
    return f"{LOOP_ASK}: {questions.get(reason or '', 'How should I proceed?')}"


def _loop_verdict_is_current(doc: dict[str, Any]) -> bool:
    """False when a later iteration, cut off before its verdict, has already replaced results and outputs."""
    return bool(doc["iterations"]) and (doc.get("verdict") or {}).get("iteration") == doc["iterations"][-1]["n"]


def _loop_not_run(doc: dict[str, Any], failing: list[str]) -> dict[str, str]:
    """Failing checks whose command gave no result of its own, with the reason."""
    results = doc["iterations"][-1]["results"] if _loop_verdict_is_current(doc) else {}
    reasons = {check_id: results.get(check_id, {}).get("reason") for check_id in failing}
    return {
        check_id: reason for check_id, reason in reasons.items()
        if reason in ("missing_executable", "path_changed", "cannot_start", "interrupted")
    }


def _loop_tails(paths: _LoopPaths, doc: dict[str, Any], failing: list[str]) -> list[dict[str, Any]]:
    tails = []
    if not _loop_verdict_is_current(doc):
        return tails
    # A check that did not run has only the output of an earlier run.
    cmd_ids = {c["id"] for c in _loop_checks(doc, "cmd")} - set(_loop_not_run(doc, failing))
    for check_id in [item for item in failing if item in cmd_ids][:LOOP_TAIL_CHECKS]:
        path = paths.out / f"{check_id}.txt"
        try:
            with os.fdopen(paths.open(path, os.O_RDONLY), "rb") as stream:
                size = stream.seek(0, os.SEEK_END)
                stream.seek(max(0, size - 64 * 1024))
                data = stream.read()
        except (OSError, HarnessError):
            continue
        text = data.decode("utf-8", "replace")
        lines = text.splitlines()[-LOOP_TAIL_LINES:]
        text = "\n".join(lines)[-LOOP_TAIL_CHARS:]
        tails.append({"check": check_id, "output": paths.rel(path), "tail": _loop_clean(text)})
    return tails


def _loop_report(
    doc: dict[str, Any], paths: _LoopPaths, outcome: dict[str, Any], now: datetime, extra_flags: dict[str, Any] | None = None
) -> dict[str, Any]:
    failing = list(outcome.get("failing", []))
    unknown = list(outcome.get("unknown", []))
    flags = dict(outcome.get("flags", {}))
    flags.update(extra_flags or {})
    flags = _loop_clean(flags)
    not_run = _loop_not_run(doc, failing)
    if not_run:  # check ids are printed as in failing
        flags["not_run"] = {key if LOOP_CHECK_ID_RE.fullmatch(key) else _loop_clean(key): reason for key, reason in not_run.items()}
    report: dict[str, Any] = {
        "verdict_line": _loop_verdict_line(doc, outcome["verdict"], outcome.get("reason"), failing, now),
        "verdict": outcome["verdict"],
        "reason": outcome.get("reason"),
        "next": _loop_clean(_loop_next(doc, paths.root, outcome, now)),
        "failing": failing,
        "unknown": unknown,
        "pending": list(outcome.get("pending") or []),
        "flags": flags,
    }
    if outcome.get("paths"):
        report["paths"] = _loop_clean(_loop_few(outcome["paths"]))
    it = doc["iterations"][-1] if doc["iterations"] else None
    reporters = sorted({obs.get("by", "?") for obs in it["obs"].values()}) if it else []
    report["evidence"] = (
        {"level": "includes_reported", "reported_by": _loop_clean(reporters)} if reporters else {"level": "helper_run"}
    )
    report["tails"] = _loop_tails(paths, doc, failing)
    return report


# --- commands ----------------------------------------------------------------

class _LoopCommand:
    def __init__(self, root: Path, *, create: bool = False):
        self.started = _loop_monotonic()
        self.paths = _LoopPaths(root)
        self.paths.check(create=create)
        self.store = _LoopStore(self.paths)
        self.lock = _LoopLock(self.paths)

    def __enter__(self) -> "_LoopCommand":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.lock.release()

    def need_loop_dir(self) -> None:
        if _loop_lstat(self.paths.file) is None:
            raise HarnessError("no loop in this root; ask the owner")

    def load(self) -> tuple[bytes, dict[str, Any]]:
        try:
            raw, doc = self.store.load()
        except _LoopUnreadable as exc:
            raise HarnessError(f"{exc}; ask the owner") from exc
        if raw is None or doc is None:
            raise HarnessError("no loop in this root; ask the owner")
        self.store.remember(raw, doc)
        return raw, doc


def _loop_settle(cmd: _LoopCommand, doc: dict[str, Any], *, write: bool = True) -> dict[str, Any]:
    """Rule 4: clear the record of an unfinished run. Returns flags."""
    run = doc.get("run")
    if not run:
        return {}
    state = _loop_run_state(run)
    if state == "orphan":
        return {"orphan_pid": {"pid": run.get("pid"), "check": _loop_clean(run.get("check"))}}
    if not write:
        return {}
    pgid = run.get("pgid")
    stopped = True
    if state == "ours" and os.name == "nt":
        _loop_taskkill(run["pid"])
    elif pgid and (state == "ours" or state == "gone" and _loop_group_exists(pgid)):
        stopped = _loop_stop_group(pgid)
    it = _loop_iteration(doc, run.get("iteration"))
    if it is not None and it.get("closed") is None:
        it["interrupted"][run["check"]] = it["interrupted"].get(run["check"], 0) + 1
    doc["run"] = None
    cmd.store.write(doc)
    _loop_log(cmd.paths, {"event": "run_interrupted", "check": run.get("check"), "pid": run.get("pid"), "process": state})
    return {"interrupted_run": run.get("check"), **({} if stopped else {"kill_incomplete": True})}


def _loop_terminal_outcome(doc: dict[str, Any], root: Path) -> tuple[dict[str, Any], Any]:
    """Rule 5: repeat a final verdict; for done, check that nothing changed."""
    snap = None
    recorded = doc.get("verdict") or {"verdict": doc["status"]}
    outcome = {
        "verdict": recorded.get("verdict", doc["status"]),
        "reason": recorded.get("reason"),
        "failing": recorded.get("failing", []),
        "unknown": recorded.get("unknown", []),
        "flags": dict(recorded.get("flags", {})),
    }
    if doc["status"] == "done":
        snap = _loop_snapshot(root, doc["contract"])
        if snap.too_large or snap.digest != doc.get("done_snapshot"):
            outcome = {"verdict": "blocked_owner", "reason": "changed_after_done", "failing": [], "unknown": []}
    return outcome, snap


def _loop_snapshot_gate(doc: dict[str, Any], snap: _LoopSnapshot) -> dict[str, Any] | None:
    """Rule 7: limits and protected files."""
    if snap.too_large:
        return {"verdict": "blocked_owner", "reason": "snapshot_too_large", "failing": [], "unknown": [],
                "flags": {"snapshot": snap.counts()}}
    changed = _loop_protected_changes(doc["contract"], snap)
    if changed:
        return {"verdict": "blocked_owner", "reason": "protected_changed", "failing": [], "unknown": [],
                "paths": changed, "flags": {"protected_changed": _loop_few(changed)}}
    return None


def _loop_actor(doc: dict[str, Any], actor: str) -> None:
    if actor != doc["armed_by"]:
        raise HarnessError(
            f"this loop was armed by actor {doc['armed_by']!r}, not {actor!r}; another session owns it; ask the owner"
        )


def _loop_new_iteration(doc: dict[str, Any], start: str, final: bool) -> dict[str, Any]:
    doc["iterations_used"] += 1
    it = {
        "n": doc["iterations_used"],
        "epoch": doc["epoch"],
        "start": start,
        "final": final,
        "closed": None,
        "results": {},
        "obs": {},
        "interrupted": {},
        "first_waiting": {},
    }
    doc["iterations"].append(it)
    return it


def _loop_unstable_outcome(doc: dict[str, Any], it: dict[str, Any], snap: _LoopSnapshot, before: dict[str, str]) -> dict[str, Any]:
    budget = doc["contract"]["budget"]
    it["closed"] = "unstable"
    changed = _loop_changed_paths(before, snap.lines)
    flags = {"watch_unstable": _loop_few(changed)}
    index = doc["iterations"].index(it)
    previous = doc["iterations"][index - 1] if index > 0 else None
    if it.get("final") or doc["iterations_used"] >= budget["max_iterations"]:
        doc["status"] = "budget_exhausted"
        reason = "iterations" if doc["iterations_used"] >= budget["max_iterations"] else "deadline"
        return {"verdict": "budget_exhausted", "reason": reason, "flags": flags}
    if snap.too_large:
        return {"verdict": "blocked_owner", "reason": "snapshot_too_large", "flags": {"snapshot": snap.counts()}}
    if previous is not None and previous["epoch"] == doc["epoch"] and previous.get("closed") == "unstable":
        if "watch_unstable" not in doc["blocks"]:
            doc["blocks"].append("watch_unstable")
        return {"verdict": "blocked_owner", "reason": "watch_unstable", "flags": flags}
    return {"verdict": "continue", "reason": "watch_unstable", "flags": flags}


def loop_tick(root: Path, actor: str, note: str | None = None) -> dict[str, Any]:
    with _LoopCommand(root) as cmd:
        cmd.need_loop_dir()
        cmd.lock.acquire(required=True)
        _raw, doc = cmd.load()
        now = _loop_now()
        integrity = _loop_integrity(doc, cmd.paths.root)
        if integrity:
            return _loop_report(doc, cmd.paths, {"verdict": "blocked_owner", "reason": integrity}, now)
        _loop_actor(doc, actor)
        for check in _loop_checks(doc, "cmd"):
            cmd.paths.check_file(cmd.paths.out / f"{check['id']}.txt")
        flags = _loop_settle(cmd, doc)
        if "orphan_pid" in flags and doc["status"] == "active":
            pid = flags["orphan_pid"]["pid"]
            return _loop_report(doc, cmd.paths, {"verdict": "blocked_owner", "reason": "orphan_process", "pid": pid}, now, flags)
        if doc["status"] in LOOP_TERMINAL:
            outcome, _snap = _loop_terminal_outcome(doc, cmd.paths.root)
            return _loop_report(doc, cmd.paths, outcome, now, flags)
        block = _loop_block_verdict(doc)
        if block:
            return _loop_report(doc, cmd.paths, block, now, flags)
        snap = _loop_snapshot(cmd.paths.root, doc["contract"])
        walk_max = snap.seconds
        gate = _loop_snapshot_gate(doc, snap)
        if gate:
            return _loop_report(doc, cmd.paths, gate, now, flags)
        added = _loop_protect_added(doc["contract"], snap)
        if added:
            flags["protect_added"] = _loop_few(added)
        current = snap.digest
        budget = doc["contract"]["budget"]
        deadline_passed = now >= _loop_deadline(doc)
        last = doc["iterations"][-1] if doc["iterations"] else None
        start_new = False
        if last is None:
            start_new = True
        elif last.get("closed") is None:
            if last["start"] != current:
                last["closed"] = "abandoned"
                start_new = True
        elif last["closed"] in ("unstable", "abandoned"):
            start_new = True
        else:
            failing, _unknown = _loop_sets(doc, last)
            if last["start"] != current or failing:
                start_new = True
            else:
                outcome = _loop_assess(doc, last, now)
                _loop_record(doc, outcome, current, now)
                cmd.store.write(doc)
                return _loop_report(doc, cmd.paths, outcome, now, flags)
        if start_new:
            if doc["iterations_used"] >= budget["max_iterations"]:
                outcome = {"verdict": "budget_exhausted", "reason": "iterations"}
            elif deadline_passed and doc.get("final_used"):
                outcome = {"verdict": "budget_exhausted", "reason": "deadline"}
            else:
                outcome = None
            if outcome is not None:
                doc["status"] = "budget_exhausted"
                _loop_record(doc, outcome, current, now)
                cmd.store.write(doc)
                return _loop_report(doc, cmd.paths, outcome, now, flags)
            if doc.get("need_note") and not (note and note.strip()):
                raise HarnessError(
                    'the last verdict was reassess: write the new hypothesis and repeat the call with --note "<new hypothesis>"'
                )
            for check in _loop_checks(doc, "cmd"):
                os.close(_loop_open_output(cmd.paths, check))  # refuse before the iteration is counted
            it = _loop_new_iteration(doc, current, deadline_passed)
            if deadline_passed:
                doc["final_used"] = True
            doc["need_note"] = False
            _loop_log(cmd.paths, {"event": "iteration", "n": it["n"], "final": it["final"], "note": note})
        else:
            it = last
            if not it.get("final") and deadline_passed:
                if not doc.get("final_used"):
                    it["final"] = True
                    doc["final_used"] = True
                else:
                    it["closed"] = "abandoned"
                    doc["status"] = "budget_exhausted"
                    outcome = {"verdict": "budget_exhausted", "reason": "deadline"}
                    _loop_record(doc, outcome, current, now)
                    cmd.store.write(doc)
                    return _loop_report(doc, cmd.paths, outcome, now, flags)
        before = dict(snap.lines)
        first = True
        tick_budget = float(budget["tick_budget_s"])
        for check in _loop_checks(doc, "cmd"):
            if check["id"] in it["results"]:
                continue
            if it["interrupted"].get(check["id"], 0) >= 2:
                it["results"][check["id"]] = {"result": "error", "reason": "interrupted", "code": None}
                continue
            if not first:
                remaining = tick_budget - (_loop_monotonic() - cmd.started) - walk_max
                if float(check["timeout_s"]) > remaining:
                    break
            first = False
            attempt = it["interrupted"].get(check["id"], 0) + 1

            def record(pid: int | None = None, start: str | None = None, pgid: int | None = None) -> None:
                doc["run"] = {"check": check["id"], "iteration": it["n"], "attempt": attempt}
                if pid is not None:
                    doc["run"].update({"pid": pid, "start": start, "pgid": pgid})
                cmd.store.write(doc)

            result = _loop_execute(cmd.paths, check, record)
            cmd.paths.check()  # before anything else is written: the check may have put links in the loop folder
            run_flags = result.pop("flags", [])
            for flag in run_flags:
                flags[flag] = True
            after = _loop_snapshot(cmd.paths.root, doc["contract"])
            walk_max = max(walk_max, after.seconds)
            it["results"][check["id"]] = result
            doc["run"] = None
            if after.too_large or after.digest != it["start"]:
                now = _loop_now()
                outcome = _loop_unstable_outcome(doc, it, after, before)
                _loop_record(doc, outcome, after.digest, now)
                cmd.store.write(doc)
                _loop_log(cmd.paths, {"event": "verdict", "verdict": outcome["verdict"], "reason": outcome.get("reason")})
                return _loop_report(doc, cmd.paths, outcome, now, flags)
            if any(c["id"] not in it["results"] for c in _loop_checks(doc, "cmd")):
                cmd.store.write(doc)
        now = _loop_now()  # the checks took time: the deadline and the wait window are judged as of now
        pending = [c["id"] for c in _loop_checks(doc, "cmd") if c["id"] not in it["results"]]
        if pending:
            outcome = {"verdict": "continue", "reason": "pending", "pending": pending}
            _loop_record(doc, outcome, current, now)
            cmd.store.write(doc)
            return _loop_report(doc, cmd.paths, outcome, now, flags)
        it["closed"] = "complete"
        outcome = _loop_assess(doc, it, now)
        _loop_record(doc, outcome, current, now)
        cmd.store.write(doc)
        _loop_log(cmd.paths, {"event": "verdict", "verdict": outcome["verdict"], "reason": outcome.get("reason")})
        return _loop_report(doc, cmd.paths, outcome, now, flags)


def loop_observe(
    root: Path, actor: str, check_id: str, status: str, by: str,
    evidence: str | None = None, note: str | None = None, owner_said: str | None = None,
) -> dict[str, Any]:
    with _LoopCommand(root) as cmd:
        cmd.need_loop_dir()
        cmd.lock.acquire(required=True)
        _raw, doc = cmd.load()
        now = _loop_now()
        integrity = _loop_integrity(doc, cmd.paths.root)
        if integrity:
            return _loop_report(doc, cmd.paths, {"verdict": "blocked_owner", "reason": integrity}, now)
        _loop_actor(doc, actor)
        flags = _loop_settle(cmd, doc)
        if "orphan_pid" in flags and doc["status"] == "active":
            pid = flags["orphan_pid"]["pid"]
            return _loop_report(doc, cmd.paths, {"verdict": "blocked_owner", "reason": "orphan_process", "pid": pid}, now, flags)
        if doc["status"] in LOOP_TERMINAL:
            raise HarnessError(f"the loop has a final verdict ({doc['status']}); nothing can be observed; ask the owner")
        check = next((c for c in doc["contract"]["checks"] if c["id"] == check_id), None)
        if check is None or check["kind"] != "observe":
            raise HarnessError(f"{check_id!r} is not an observe check of this loop; see loop status")
        if status not in ("passed", "failed", "pending"):
            raise HarnessError("status must be passed, failed or pending")
        if not by or not by.strip():
            raise HarnessError("--by must name who saw the result")
        if check["owner_go"] and not (owner_said and owner_said.strip()):
            raise HarnessError("this check needs the owner's go: add --owner-said with the owner's words; ask the owner")
        evidence_rel = None
        if evidence is not None:
            try:
                evidence_rel, _path = _normalise_input_path(cmd.paths.root, evidence, "evidence")
            except (HarnessError, OSError, ValueError) as exc:
                raise HarnessError(f"--evidence must be an existing regular file inside the root: {exc}") from exc
        block = _loop_block_verdict(doc)
        if block:
            return _loop_report(doc, cmd.paths, block, now, flags)
        snap = _loop_snapshot(cmd.paths.root, doc["contract"])
        gate = _loop_snapshot_gate(doc, snap)
        if gate:
            return _loop_report(doc, cmd.paths, gate, now, flags)
        last = doc["iterations"][-1] if doc["iterations"] else None
        if last is None or last.get("closed") != "complete" or last["start"] != snap.digest:
            raise HarnessError("no finished iteration matches the current project state; call loop tick first")
        if _loop_wait_expired(doc, last, now):
            outcome = {"verdict": "stalled", "reason": "wait_timeout", "unknown": _loop_sets(doc, last)[1]}
            doc["status"] = "stalled"
            _loop_record(doc, outcome, snap.digest, now)
            cmd.store.write(doc)
            return _loop_report(doc, cmd.paths, outcome, now, flags)
        if status == "pending":
            last["obs"].pop(check_id, None)
        else:
            last["obs"][check_id] = {
                "status": status, "by": by, "at": _loop_iso(now), "evidence": evidence_rel, "note": note,
                "owner_said": owner_said,
            }
        outcome = _loop_assess(doc, last, now)
        _loop_record(doc, outcome, snap.digest, now)
        _loop_log(cmd.paths, {"event": "observe", "check": check_id, "status": status, "by": by, "note": note, "owner_said": owner_said})
        cmd.store.write(doc)
        return _loop_report(doc, cmd.paths, outcome, now, flags)


def loop_ask(root: Path, actor: str, question: str) -> dict[str, Any]:
    if not question or not question.strip():
        raise HarnessError("--question must not be empty")
    with _LoopCommand(root) as cmd:
        cmd.need_loop_dir()
        cmd.lock.acquire(required=True)
        _raw, doc = cmd.load()
        now = _loop_now()
        integrity = _loop_integrity(doc, cmd.paths.root)
        if integrity:
            return _loop_report(doc, cmd.paths, {"verdict": "blocked_owner", "reason": integrity}, now)
        _loop_actor(doc, actor)
        flags = _loop_settle(cmd, doc)
        if "orphan_pid" in flags and doc["status"] == "active":
            pid = flags["orphan_pid"]["pid"]
            return _loop_report(doc, cmd.paths, {"verdict": "blocked_owner", "reason": "orphan_process", "pid": pid}, now, flags)
        if doc["status"] in LOOP_TERMINAL:
            raise HarnessError(f"the loop has a final verdict ({doc['status']}); ask the owner directly")
        doc["question"] = {"text": question, "at": _loop_iso(now)}
        outcome = {"verdict": "blocked_owner", "reason": "question", "question": question}
        _loop_record(doc, outcome, None, now)
        _loop_log(cmd.paths, {"event": "ask", "question": question})
        cmd.store.write(doc)
        return _loop_report(doc, cmd.paths, outcome, now, flags)


def loop_amend(
    root: Path, actor: str, owner_said: str, *, add_iterations: int | None = None, until: str | None = None,
    answer: str | None = None, accept_protected: bool = False, ignore: list[str] | None = None,
) -> dict[str, Any]:
    if not owner_said or not owner_said.strip():
        raise HarnessError("amend needs --owner-said with the owner's words; ask the owner")
    with _LoopCommand(root) as cmd:
        cmd.need_loop_dir()
        cmd.lock.acquire(required=True)
        _raw, doc = cmd.load()
        now = _loop_now()
        integrity = _loop_integrity(doc, cmd.paths.root)
        if integrity:
            raise HarnessError(f"the loop contract cannot be amended ({integrity}); only a new loop can replace it; ask the owner")
        flags = _loop_settle(cmd, doc)
        if doc["status"] in ("done", "stopped"):
            raise HarnessError(f"a {doc['status']} loop cannot be amended; a new loop is needed; ask the owner")
        contract = doc["contract"]
        before_hash = _loop_contract_hash(doc)
        if add_iterations is not None:
            if add_iterations < 1:
                raise HarnessError("--add-iterations must be at least 1; ask the owner")
            contract["budget"]["max_iterations"] += add_iterations
        if until is not None:
            try:
                deadline = _loop_parse_until(until, now)
            except HarnessError as exc:
                raise HarnessError(f"{exc}; ask the owner") from exc
            contract["deadline"] = _loop_iso(deadline)
            contract["budget"].pop("minutes", None)
            contract["budget"]["until"] = contract["deadline"]
            doc["final_used"] = False
            if doc["iterations"]:
                doc["iterations"][-1]["final"] = False
        for pattern in ignore or []:
            if not pattern.strip():
                raise HarnessError("--ignore needs a pattern; ask the owner")
            contract["ignore"].append(pattern.replace("\\", "/"))
        if accept_protected:
            snap = _loop_snapshot(cmd.paths.root, contract)
            if snap.too_large:
                raise HarnessError("the snapshot exceeds its limits; protected files cannot be accepted; ask the owner")
            contract["protected"] = _loop_protected_records(contract, snap)
        if doc["status"] == "budget_exhausted":
            missing = []
            if doc["iterations_used"] >= contract["budget"]["max_iterations"]:
                missing.append("--add-iterations")
            if now >= _loop_deadline(doc):
                missing.append("--until")
            if missing:
                raise HarnessError("the budget is still exhausted; the owner's amend also needs " + " and ".join(missing) + "; ask the owner")
        if doc["status"] in ("budget_exhausted", "stalled"):
            doc["status"] = "active"
        doc["epoch"] += 1
        doc["amends"] += 1
        if doc.get("question"):
            doc["answer"] = {"question": doc["question"]["text"], "text": answer, "at": _loop_iso(now)}
        elif answer is not None:
            doc["answer"] = {"question": None, "text": answer, "at": _loop_iso(now)}
        doc["question"] = None
        doc["blocks"] = []
        doc["need_note"] = False
        if _loop_contract_hash(doc) != before_hash:
            doc["contract_sha256"] = _loop_contract_hash(doc)
        outcome = {"verdict": "continue", "reason": "amended"}
        _loop_record(doc, outcome, None, now)
        _loop_log(cmd.paths, {
            "event": "amend", "actor": actor, "owner_said": owner_said, "add_iterations": add_iterations,
            "until": until, "answer": answer, "accept_protected": accept_protected, "ignore": ignore or [],
        })
        cmd.store.write(doc)
        return _loop_report(doc, cmd.paths, outcome, now, flags)


def _loop_status_report(doc: dict[str, Any], paths: _LoopPaths, now: datetime, flags: dict[str, Any] | None = None) -> dict[str, Any]:
    """Everything loop status prints, without writing or stopping anything."""
    flags = dict(flags or {})
    root = paths.root
    run = doc.get("run")
    if run:
        flags["unfinished_run"] = _loop_clean(run.get("check"))
    integrity = _loop_integrity(doc, root)
    outcome: dict[str, Any] | None = None
    snap = None
    if integrity:
        outcome = {"verdict": "blocked_owner", "reason": integrity}
    if outcome is None and run and doc["status"] == "active" and _loop_run_state(run) == "orphan":
        outcome = {"verdict": "blocked_owner", "reason": "orphan_process", "pid": run.get("pid")}
        flags["orphan_pid"] = {"pid": run.get("pid"), "check": _loop_clean(run.get("check"))}
    if outcome is None and doc["status"] in LOOP_TERMINAL:
        outcome, snap = _loop_terminal_outcome(doc, root)
    if outcome is None:
        outcome = _loop_block_verdict(doc)
    if outcome is None:
        snap = _loop_snapshot(root, doc["contract"])
        outcome = _loop_snapshot_gate(doc, snap)
    if outcome is None:
        recorded = doc.get("verdict")
        if recorded is None:
            outcome = {"verdict": "continue", "reason": "armed"}
        else:
            outcome = {key: recorded.get(key) for key in ("verdict", "reason", "failing", "unknown", "pending", "flags", "question")}
            outcome["flags"] = dict(recorded.get("flags") or {})
            flags["verdict_at"] = recorded.get("at")
            if recorded.get("snapshot") and snap is not None and (snap.too_large or snap.digest != recorded["snapshot"]):
                flags["stale"] = True
    report = _loop_report(doc, paths, outcome, now, flags)
    contract = doc["contract"]
    deadline = _loop_deadline(doc)
    report["loop"] = {
        "loop_id": doc["loop_id"],
        "armed": doc["armed_sha256"][:8],
        "status": doc["status"],
        "goal": _loop_clean(contract["goal"]),
        "checks": _loop_clean(_loop_view_checks(contract)),
        "watch": _loop_clean(_loop_few(contract["watch"])),
        "protect": _loop_clean(_loop_few(contract["protect"])),
        "ignore": _loop_clean(_loop_few(contract["ignore"])),
        "protected_files": len(contract["protected"]),
        "autonomy": _loop_clean(contract["autonomy"]),
    }
    report["budget"] = {
        "iterations_used": doc["iterations_used"],
        "max_iterations": contract["budget"]["max_iterations"],
        "deadline_utc": _loop_iso(deadline),
        "deadline_local": _loop_local(deadline),
        "minutes_left": max(0, int((deadline - now).total_seconds() // 60)),
    }
    report["commands"] = _loop_clean(_loop_card(doc, root))
    report["goal_text"] = _loop_goal_text(doc)
    return report


def _loop_view_checks(contract: dict[str, Any]) -> list[dict[str, Any]]:
    view = []
    for check in contract["checks"]:
        if check["kind"] == "observe":
            view.append({"id": check["id"], "kind": "observe", "owner_go": check["owner_go"]})
        else:
            view.append({
                "id": check["id"], "kind": "cmd", "argv": list(check["argv"]), "executable": check["exe"],
                "inside_root": check["exe_inside_root"], "cwd": check["cwd"], "timeout_s": check["timeout_s"],
                "env": _loop_mask_env(check["env"]),
            })
    return view


def loop_status(root: Path) -> dict[str, Any]:
    paths = _LoopPaths(root)
    paths.check(create=False)
    store = _LoopStore(paths)
    try:
        raw, doc = store.load()
    except _LoopUnreadable as exc:
        raise HarnessError(f"{exc}; ask the owner") from exc
    if doc is None:
        return {"loop": None}
    return _loop_status_report(doc, paths, _loop_now())


def _loop_rewrite(cmd: _LoopCommand, doc: dict[str, Any], apply, recheck: str) -> dict[str, Any] | None:
    """Write a stop or replacement that must survive a racing writer.

    apply(doc) changes the freshly read document and returns False when there
    is nothing to change any more. Returns the document that stayed on disk.
    """
    loop_id = doc["loop_id"]
    for _attempt in range(LOOP_WRITE_ATTEMPTS):
        try:
            if apply(doc) is False:
                return None
            cmd.store.write(doc)
        except LoopConflictError:
            raw, fresh = cmd.store.load()
            if fresh is None or fresh["loop_id"] != loop_id:
                raise HarnessError(f"the loop was replaced while {recheck} ran; run loop status")
            cmd.store.remember(raw, fresh)
            doc = fresh
            continue
        ours = doc["write_id"]
        _loop_sleep(LOOP_RECHECK_S)
        raw, fresh = cmd.store.load()
        if fresh is not None and fresh["loop_id"] == loop_id and fresh["write_id"] == ours:
            return fresh
        if fresh is None or fresh["loop_id"] != loop_id:
            raise HarnessError(f"the loop was replaced while {recheck} ran; run loop status")
        cmd.store.remember(raw, fresh)
        doc = fresh
    raise HarnessError(f"{recheck} was overwritten three times by another command; run loop status")


def loop_stop(root: Path, actor: str, reason: str) -> dict[str, Any]:
    if not reason or not reason.strip():
        raise HarnessError("--reason must not be empty")
    with _LoopCommand(root) as cmd:
        cmd.need_loop_dir()
        cmd.lock.acquire(required=False)
        _raw, doc = cmd.load()
        now = _loop_now()
        flags: dict[str, Any] = {}
        integrity = _loop_integrity(doc, cmd.paths.root)
        if integrity:
            run = doc.get("run")
            if run and run.get("pid") is not None:
                flags["orphan_pid"] = {"pid": run.get("pid"), "check": _loop_clean(run.get("check"))}
        else:
            flags = _loop_settle(cmd, doc)
        if doc["status"] in LOOP_TERMINAL:
            return _loop_status_report(doc, cmd.paths, now, flags)

        def apply(current: dict[str, Any]) -> bool:
            if current["status"] in LOOP_TERMINAL:
                return False
            current["status"] = "stopped"
            _loop_record(current, {"verdict": "stopped", "reason": None}, None, now)
            return True

        _loop_log(cmd.paths, {"event": "stop", "actor": actor, "reason": reason})
        kept = _loop_rewrite(cmd, doc, apply, "loop stop")
        if kept is None:
            _raw, fresh = cmd.store.load()
            return _loop_status_report(fresh, cmd.paths, now, flags)
        return _loop_report(kept, cmd.paths, {"verdict": "stopped", "reason": None}, now, flags)


def _loop_named_by(root: Path, contract: dict[str, Any], rel: str) -> str:
    """Who names a file: protect, a check, or nobody (it was found by a walk)."""
    owners = ["protect"] if rel in contract["protect"] else []
    for check in contract["checks"]:
        if check["kind"] == "cmd" and rel in contract["named"]:
            cwd = str(_loop_full(root, check["cwd"]))
            if any(_loop_root_rel(root, os.path.join(cwd, item)) == rel for item in (check["exe"], *check["argv"][1:]) if item):
                owners.append(f"check {check['id']}")
    return f", named by {' and '.join(owners)}" if owners else ""


def loop_arm(root: Path, actor: str, contract_path: Path, replace: bool = False, owner_said: str | None = None) -> dict[str, Any]:
    try:
        candidate = json.loads(Path(contract_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HarnessError(f"cannot read the contract file: {exc}") from exc
    with _LoopCommand(root, create=True) as cmd:
        cmd.store.hint = "repeat the call"
        # The loop folder never exists without its .gitignore for long.
        if _loop_lstat(cmd.paths.gitignore) is None:
            _loop_put_bytes(cmd.paths, cmd.paths.gitignore, b"*\n")
        cmd.lock.acquire(required=True)
        now = _loop_now()
        notes: list[str] = []
        flags: dict[str, Any] = {}
        previous = None
        try:
            raw, previous = cmd.store.load()
            unreadable = False
        except _LoopUnreadable:
            raw = cmd.store.read_bytes()
            unreadable = True
        owner_words = bool(owner_said and owner_said.strip())
        if raw is not None:
            if not replace:
                raise HarnessError("a loop already exists in this root; replacing it needs the owner's word; ask the owner")
            integrity = None if unreadable or previous is None else _loop_integrity(previous, cmd.paths.root)
            needs_words = unreadable or integrity is not None or previous["status"] != "done"
            if needs_words and not owner_words:
                raise HarnessError("replacing this loop needs --owner-said with the owner's words; ask the owner")
            if previous is not None and integrity is None:
                cmd.store.remember(raw, previous)
                flags.update(_loop_settle(cmd, previous))
                raw = cmd.store.read_bytes()
                previous = _loop_parse(raw) if raw is not None else None
            elif previous is not None and previous.get("run") and previous["run"].get("pid") is not None:
                flags["orphan_pid"] = {"pid": previous["run"]["pid"], "check": _loop_clean(previous["run"].get("check"))}
        cmd.store.remember(raw, previous)
        try:
            contract = _loop_prepare_contract(cmd.paths.root, candidate, now, notes)
        except ValueError as exc:
            raise HarnessError(f"the contract holds a value that cannot be used: {exc}") from exc
        snap = _loop_snapshot(cmd.paths.root, contract)
        if snap.too_large:
            rel, size = snap.stopped
            alone = rel in contract["named"] and size > LOOP_MAX_BYTES
            raise HarnessError(
                f"the snapshot exceeds {LOOP_MAX_FILES} files or {LOOP_MAX_BYTES // (1024 * 1024)} MB at {rel}"
                f"{_loop_named_by(cmd.paths.root, contract, rel)} (stopped at {snap.files} files, {snap.bytes} bytes); "
                + ("a named file is read whatever watch says, so this contract cannot name it" if alone else "narrow watch")
            )
        contract["protected"] = _loop_protected_records(contract, snap)
        doc: dict[str, Any] = {
            "schema_version": LOOP_SCHEMA,
            "loop_id": "L-" + secrets.token_hex(4),
            "armed_at": _loop_iso(now),
            "armed_by": actor,
            "binding": _loop_binding(cmd.paths.root),
            "contract": contract,
        }
        doc["contract_sha256"] = _loop_contract_hash(doc)
        doc["armed_sha256"] = doc["contract_sha256"]
        doc.update({
            "status": "active", "iterations_used": 0, "epoch": 0, "amends": 0, "iterations": [],
            "question": None, "answer": None, "blocks": [], "final_used": False, "need_note": False,
            "run": None, "verdict": None, "done_snapshot": None, "revision": 0, "write_id": "",
        })
        old_id = previous["loop_id"] if previous is not None else None
        for _attempt in range(LOOP_WRITE_ATTEMPTS):
            cmd.store.verify()
            if raw is not None:
                name = f"{old_id}.json" if old_id else f"unreadable-{now.strftime('%Y%m%dT%H%M%SZ')}.json"
                _loop_put_bytes(cmd.paths, cmd.paths.archive / name, raw)
            _loop_log(cmd.paths, {
                "event": "arm", "loop_id": doc["loop_id"], "actor": actor, "replaced": old_id or ("unreadable" if raw is not None else None),
                "owner_said": owner_said,
            })
            doc["revision"] = 0
            cmd.store.write(doc)
            ours = doc["write_id"]
            _loop_sleep(LOOP_RECHECK_S)
            current = cmd.store.read_bytes()
            try:
                fresh = _loop_parse(current) if current is not None else None
            except _LoopUnreadable:
                fresh = None
            if fresh is not None and fresh["loop_id"] == doc["loop_id"] and fresh["write_id"] == ours:
                break
            if not replace or fresh is None or old_id is None or fresh["loop_id"] != old_id:
                raise HarnessError("another loop was written to this root at the same moment; run loop status")
            raw, previous = current, fresh
            cmd.store.remember(raw, previous)
        else:
            raise HarnessError("the new loop was overwritten three times by another command; run loop status")
        if snap.seconds > LOOP_SLOW_WALK_S:
            flags["slow_walk"] = "the snapshot walk took longer than 5 s; narrow watch"
        view_contract = _loop_view_checks(contract)
        deadline = _loop_deadline(doc)
        return {
            "armed": {"loop_id": doc["loop_id"], "armed": doc["armed_sha256"][:8]},
            "goal": _loop_clean(contract["goal"]),
            "checks": _loop_clean(view_contract),
            "watch": _loop_clean(_loop_few(contract["watch"])),
            "protect": _loop_clean(_loop_few(contract["protect"])),
            "ignore": _loop_clean(_loop_few(contract["ignore"])),
            "notes": _loop_clean(notes),
            "budget": {
                **{key: value for key, value in contract["budget"].items() if key != "until"},
                "deadline_utc": _loop_iso(deadline),
                "deadline_local": _loop_local(deadline),
            },
            "autonomy": _loop_clean(contract["autonomy"]),
            "protected_files": len(contract["protected"]),
            "snapshot": snap.counts(),
            "flags": _loop_clean(flags),
            "commands": _loop_clean(_loop_card(doc, cmd.paths.root)),
            "goal_text": _loop_goal_text(doc),
            "next": "Show this contract to the owner and wait for their yes before the first loop tick.",
        }


def run_loop_command(args: argparse.Namespace) -> dict[str, Any]:
    verb = args.loop_command
    try:
        if verb == "arm":
            return loop_arm(args.root, args.actor, args.contract, args.replace, args.owner_said)
        if verb == "tick":
            return loop_tick(args.root, args.actor, args.note)
        if verb == "observe":
            return loop_observe(
                args.root, args.actor, args.check, args.status, args.by, args.evidence, args.note, args.owner_said
            )
        if verb == "ask":
            return loop_ask(args.root, args.actor, args.question)
        if verb == "amend":
            return loop_amend(
                args.root, args.actor, args.owner_said, add_iterations=args.add_iterations, until=args.until,
                answer=args.answer, accept_protected=args.accept_protected, ignore=args.ignore,
            )
        if verb == "stop":
            return loop_stop(args.root, args.actor, args.reason)
        return loop_status(args.root)
    except _LoopUnreadable as exc:
        raise HarnessError(_loop_clean(f"{exc}; ask the owner")) from exc
    except (HarnessError, OSError) as exc:
        # Messages quote paths, names and arguments: defuse them like any other foreign text.
        kind = LoopConflictError if isinstance(exc, LoopConflictError) else HarnessError
        raise kind(_loop_clean(str(exc))) from exc
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
        raise HarnessError(f"loop.json is damaged ({type(exc).__name__}); ask the owner") from exc


def _loop_parser(subcommands: argparse._SubParsersAction) -> None:
    loop = subcommands.add_parser("loop", help="loop until verified")
    verbs = loop.add_subparsers(dest="loop_command", required=True)
    arm = verbs.add_parser("arm")
    arm.add_argument("--contract", type=Path, required=True)
    arm.add_argument("--replace", action="store_true")
    arm.add_argument("--owner-said")
    tick = verbs.add_parser("tick")
    tick.add_argument("--note")
    observe = verbs.add_parser("observe")
    observe.add_argument("--check", required=True)
    observe.add_argument("--status", required=True, choices=("passed", "failed", "pending"))
    observe.add_argument("--by", required=True)
    observe.add_argument("--evidence")
    observe.add_argument("--note")
    observe.add_argument("--owner-said")
    ask = verbs.add_parser("ask")
    ask.add_argument("--question", required=True)
    amend = verbs.add_parser("amend")
    amend.add_argument("--owner-said", required=True)
    amend.add_argument("--add-iterations", type=int)
    amend.add_argument("--until")
    amend.add_argument("--answer")
    amend.add_argument("--accept-protected", action="store_true")
    amend.add_argument("--ignore", action="append")
    stop = verbs.add_parser("stop")
    stop.add_argument("--reason", required=True)
    verbs.add_parser("status")
    for sub in (arm, tick, observe, ask, amend, stop, verbs.choices["status"]):
        sub.add_argument("--root", type=Path, required=True)
        sub.add_argument("--actor", default="primary")


class _Parser(argparse.ArgumentParser):
    """Usage errors echo what was typed, so they are defused like any foreign text; subparsers use this class too."""

    def error(self, message: str) -> None:
        super().error(_loop_clean(message))


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(description=__doc__)
    parser.add_argument("--version", action="version", version="project-harness helper schema 2.0")
    subcommands = parser.add_subparsers(dest="command", required=True)

    init = subcommands.add_parser("init")
    init.add_argument("--root", type=Path, required=True)
    init.add_argument("--name", required=True)
    init.add_argument("--skill-version", required=True)

    for command in ("status", "validate", "lock-status", "recover", "release-check"):
        sub = subcommands.add_parser(command)
        sub.add_argument("--root", type=Path, required=True)

    apply = subcommands.add_parser("apply")
    apply.add_argument("--root", type=Path, required=True)
    apply.add_argument("--candidate", type=Path, required=True)
    apply.add_argument("--expected-revision", type=int, required=True)
    apply.add_argument("--actor", default="primary")

    fingerprint = subcommands.add_parser("fingerprint")
    fingerprint.add_argument("--root", type=Path, required=True)
    fingerprint.add_argument("--path", action="append", required=True)

    for command in ("record-check", "record-operation"):
        record = subcommands.add_parser(command)
        record.add_argument("--root", type=Path, required=True)
        record.add_argument("--record", type=Path, required=True)
        record.add_argument("--expected-revision", type=int, required=True)
        record.add_argument("--actor", default="primary")

    clear = subcommands.add_parser("clear-lock")
    clear.add_argument("--root", type=Path, required=True)
    clear.add_argument("--nonce", required=True)
    clear.add_argument("--force", action="store_true")
    clear.add_argument("--actor", default="primary")

    migrate = subcommands.add_parser("migrate")
    migrate.add_argument("--root", type=Path, required=True)
    migrate.add_argument("--target-version", required=True)

    _loop_parser(subcommands)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "init":
            path = init_project(args.root, args.name, args.skill_version)
            payload: object = {"status": "ok", "state": str(path)}
        elif args.command == "status":
            payload = status_summary(load_state(args.root))
        elif args.command == "validate":
            issues = validate_state(load_state(args.root))
            if issues:
                print(json.dumps({"status": "invalid", "issues": issues}, ensure_ascii=True), file=sys.stderr)
                return 1
            payload = {"status": "ok"}
        elif args.command == "lock-status":
            payload = inspect_lock(args.root)
        elif args.command == "clear-lock":
            payload = clear_lock(args.root, args.nonce, args.actor, args.force)
        elif args.command == "fingerprint":
            manifest = build_snapshot_manifest(args.root, args.path)
            payload = {
                "status": "ok",
                "snapshot_fingerprint": snapshot_fingerprint(args.root, args.path),
                "manifest": manifest,
            }
        elif args.command == "recover":
            payload = recovery_summary(load_state(args.root))
        elif args.command == "release-check":
            issues = release_issues(load_state(args.root), args.root)
            if issues:
                print(json.dumps({"status": "blocked", "issues": issues}, ensure_ascii=True), file=sys.stderr)
                return 1
            payload = {"status": "ok", "release_ready": True}
        elif args.command == "record-check":
            payload = record_check(
                args.root, _load_candidate(args.record), args.expected_revision, args.actor
            )
        elif args.command == "record-operation":
            payload = record_operation(
                args.root, _load_candidate(args.record), args.expected_revision, args.actor
            )
        elif args.command == "migrate":
            payload = migrate_project(args.root, args.target_version)
        elif args.command == "loop":
            payload = run_loop_command(args)
        else:
            candidate = _load_candidate(args.candidate)
            payload = apply_candidate(args.root, candidate, args.expected_revision, args.actor)
        print(json.dumps(payload, ensure_ascii=True, indent=2))
        return 0
    except ValidationError as exc:
        print(json.dumps({"status": "invalid", "issues": exc.issues}, ensure_ascii=True), file=sys.stderr)
        return 1
    except (ConflictError, HarnessError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
