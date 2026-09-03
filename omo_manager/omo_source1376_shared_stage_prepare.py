#!/usr/bin/env python3
"""Commit the reviewed Source-1376 row-39/37 historical shared-target stages."""

from __future__ import annotations

import argparse
import base64
import binascii
import os
import secrets
import stat
import sys
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import cast

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from omo_manager import omo_source1376_row06_prepare as row06
from omo_manager import omo_source1376_shutdown as shutdown
from omo_manager.omo_agent_status import TaskFrontmatterError


BINDING_SCHEMA = "omo-source1376-shared-stage-prepared-binding/v1"
APPROVAL_SCHEMA = "omo-source1376-shared-stage-review-approval/v1"
DISPOSITION_SCHEMA = "omo-source1376-historical-shared-close/v3"
REVIEW_SCOPE = "two reviewed Source-1376 empty historical shared-target metadata dispositions: row 39 before row 40 and row 37 before deferred row 36"
PURPOSE = (
    "Close only empty historical row 39 while preserving row 40, run the unchanged Source-1376 executor to its exact row-37 shared-owner stop, "
    "then close only empty historical row 37 while preserving deferred row 36 and resume the unchanged executor."
)
EXECUTION_RULE = (
    "Publish and approve the exact initial snapshot while root, both target, complete Markdown, receipt, artifact, helper, and output locks are held; "
    "commit row 39 under that acquisition; accept only the unchanged executor's exact row-37 sole-owner refusal; revalidate its complete supported "
    "intermediate state and acquire the same root-wide locks before committing row 37. Abort on every other error, membership change, receipt gap, "
    "pane appearance, owner change, byte drift, signature failure, or protected-boundary change."
)
BOUNDARIES = {
    "human_contact": "forbidden",
    "human_owned_sessions": "no mutation",
    "mailbox": "no access or mutation",
    "pcodx": "unused",
    "production": "no access or mutation",
    "source1352": "preserve accepted receipt and do not resend",
}


@dataclass(frozen=True)
class Stage:
    row_id: str
    survivor_id: str
    target: str
    prerequisites: tuple[str, ...]


FIRST_STAGE = Stage("39", "40", "agent_managers:59", ())
SECOND_STAGE = Stage("37", "36", "agent_managers:57", ("38", "40"))
STAGES = (FIRST_STAGE, SECOND_STAGE)


@dataclass(frozen=True)
class Args:
    execution: shutdown.Args
    row06_binding: Path
    row06_binding_sha256: str
    row06_approval: Path
    prepared_binding: Path
    prepared_binding_sha256: str
    review_approval: Path
    reviewed_handoff: bool
    continue_execution: bool


def helper_identity() -> tuple[dict[str, object], bytes, os.stat_result]:
    path = Path(__file__).resolve()
    payload, state = shutdown.stable_owned_read(
        path,
        modes=frozenset({0o755}),
        label="Source-1376 shared-stage helper",
    )
    return (
        {
            "path": str(path),
            "mode": "0755",
            "size": len(payload),
            "sha256": shutdown.sha256(payload),
        },
        payload,
        state,
    )


def private_anchor(path: Path, *, modes: frozenset[int], label: str) -> tuple[dict[str, object], bytes]:
    payload, state = shutdown.stable_owned_read(path, modes=modes, label=label)
    return (
        {
            "path": str(path),
            "mode": f"{stat.S_IMODE(state.st_mode):04o}",
            "size": len(payload),
            "sha256": shutdown.sha256(payload),
        },
        payload,
    )


def row06_args(args: Args) -> row06.Row06Args:
    return row06.Row06Args(
        args.execution,
        args.row06_binding,
        args.row06_binding_sha256,
        args.row06_approval,
        False,
        False,
    )


def validate_row06_chain(
    args: Args,
    rows: dict[str, shutdown.PlanRow],
) -> tuple[dict[str, object], bytes, bytes, bytes, list[dict[str, object]]]:
    binding, binding_payload = shutdown.read_immutable_json(args.row06_binding)
    if shutdown.sha256(binding_payload) != args.row06_binding_sha256:
        raise TaskFrontmatterError("Source-1376 row-06 binding digest changed before shared-stage execution.")
    row_args = row06_args(args)
    _ = row06.validate_binding_static(row_args, rows, binding)
    _approval, approval_payload = row06.validate_review_approval(
        row_args,
        binding,
        args.row06_binding_sha256,
    )
    close_path = shutdown.close_receipt_path(args.execution.receipt_dir, (row06.ROW_ID,))
    loaded = shutdown.read_private_json(close_path, required=True)
    assert loaded is not None
    receipt, receipt_payload = loaded
    shutdown.validate_close_receipt(args.execution, rows, (row06.ROW_ID,), receipt)
    row06.validate_supplemental_receipt(
        receipt,
        row06.supplemental_disposition(
            row_args,
            binding,
            args.row06_binding_sha256,
            approval_payload,
        ),
    )
    additions = binding.get("base_inventory_additions")
    if not isinstance(additions, list) or any(not isinstance(entry, dict) for entry in additions):
        raise TaskFrontmatterError("Source-1376 row-06 inventory extension is malformed.")
    return binding, binding_payload, approval_payload, receipt_payload, additions


def review_gate(args: Args, challenge: str) -> dict[str, object]:
    if shutdown.SHA256_RE.fullmatch(challenge) is None:
        raise TaskFrontmatterError("Source-1376 shared-stage review challenge is invalid.")
    return {
        "schema": APPROVAL_SCHEMA,
        "reviewer": shutdown.REVIEWER_IDENTITY,
        "signature_algorithm": "Ed25519",
        "public_key_sha256": shutdown.REVIEWER_PUBLIC_KEY_SHA256,
        "challenge": challenge,
        "approval_output": str(args.review_approval),
        "scope": REVIEW_SCOPE,
    }


def approval_unsigned(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
) -> dict[str, object]:
    implementation = binding.get("implementation")
    gate = binding.get("review_gate")
    if (
        shutdown.SHA256_RE.fullmatch(binding_digest) is None
        or not isinstance(implementation, dict)
        or shutdown.SHA256_RE.fullmatch(str(implementation.get("sha256", ""))) is None
        or not isinstance(gate, dict)
        or gate != review_gate(args, str(gate.get("challenge", "")))
    ):
        raise TaskFrontmatterError("Source-1376 shared-stage review gate is malformed.")
    return {
        "schema": APPROVAL_SCHEMA,
        "prepared_binding": str(args.prepared_binding),
        "prepared_binding_sha256": binding_digest,
        "implementation_sha256": str(implementation["sha256"]),
        "challenge": str(gate["challenge"]),
        "reviewer": shutdown.REVIEWER_IDENTITY,
        "verdict": "PASS",
        "signature_algorithm": "Ed25519",
        "public_key_sha256": shutdown.REVIEWER_PUBLIC_KEY_SHA256,
        "scope": REVIEW_SCOPE,
    }


def validate_review_approval(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
) -> tuple[dict[str, object], bytes]:
    loaded = shutdown.read_private_json(args.review_approval, required=True)
    assert loaded is not None
    receipt, payload = loaded
    unsigned = approval_unsigned(args, binding, binding_digest)
    signature_value = receipt.get("signature")
    if set(receipt) != {*unsigned, "signature"} or any(receipt.get(key) != value for key, value in unsigned.items()) or not isinstance(signature_value, str):
        raise TaskFrontmatterError("Source-1376 shared-stage approval does not match its exact binding.")
    try:
        signature = base64.b64decode(signature_value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise TaskFrontmatterError("Source-1376 shared-stage signature encoding is invalid.") from exc
    shutdown.verify_review_signature(shutdown.canonical_json(unsigned), signature)
    return receipt, payload


def wait_for_review_approval(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
) -> tuple[dict[str, object], bytes]:
    unsigned = approval_unsigned(args, binding, binding_digest)
    signed_payload = shutdown.canonical_json(unsigned)
    print(f"shared-stage prepared binding ready under locks: {args.prepared_binding}", flush=True)
    print(f"shared-stage prepared binding sha256: {binding_digest}", flush=True)
    print(
        f"shared-stage review approval unsigned payload base64: {base64.b64encode(signed_payload).decode('ascii')}",
        flush=True,
    )
    print("awaiting reviewer Ed25519 signature on stdin: SIGNATURE <base64>", flush=True)
    line = sys.stdin.readline()
    prefix = "SIGNATURE "
    if not line.startswith(prefix) or not line.endswith("\n"):
        raise TaskFrontmatterError("Source-1376 shared-stage locked handoff did not receive a reviewer signature.")
    signature_value = line[len(prefix) : -1]
    try:
        signature = base64.b64decode(signature_value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise TaskFrontmatterError("Source-1376 shared-stage signature encoding is invalid.") from exc
    shutdown.verify_review_signature(signed_payload, signature)
    expected = {**unsigned, "signature": signature_value}
    payload = shutdown.write_private_json(args.review_approval, expected, final=True)
    receipt, checked_payload = validate_review_approval(args, binding, binding_digest)
    if receipt != expected or checked_payload != payload:
        raise TaskFrontmatterError("Source-1376 shared-stage approval changed after publication.")
    return receipt, payload


def write_immutable_binding(path: Path, document: dict[str, object]) -> bytes:
    payload = shutdown.write_private_json(path, document, final=True)
    os.chmod(path, 0o444)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    value, checked = shutdown.read_immutable_json(path)
    if value != document or checked != payload:
        raise TaskFrontmatterError("Source-1376 shared-stage binding changed after publication.")
    return payload


def prepared_row_values(execution: shutdown.Args) -> dict[str, dict[str, object]]:
    if execution.prepared_binding is None:
        raise TaskFrontmatterError("Source-1376 shared-stage execution lacks its base prepared binding.")
    value, _payload = shutdown.read_immutable_json(execution.prepared_binding)
    raw = value.get("rows")
    if not isinstance(raw, list) or any(not isinstance(entry, dict) for entry in raw):
        raise TaskFrontmatterError("Source-1376 base prepared row manifest is malformed.")
    result = {str(entry.get("row", "")): entry for entry in raw}
    if len(result) != len(raw):
        raise TaskFrontmatterError("Source-1376 base prepared row manifest is duplicated.")
    return result


def stage_manifest(execution: shutdown.Args) -> list[dict[str, object]]:
    values = prepared_row_values(execution)
    result: list[dict[str, object]] = []
    for stage in STAGES:
        for role, row_id in (("closed", stage.row_id), ("survivor", stage.survivor_id)):
            value = values.get(row_id)
            if value is None:
                raise TaskFrontmatterError(f"Source-1376 prepared binding lacks stage row {row_id}.")
            result.append(
                {
                    "stage": stage.row_id,
                    "role": role,
                    "row": row_id,
                    "task": value.get("task"),
                    "sha256": value.get("current_sha256"),
                    "status": value.get("status"),
                    "blocked_on": value.get("blocked_on"),
                    "target": value.get("target"),
                    "manager_target": value.get("manager_target"),
                    "is_manager": value.get("is_manager"),
                    "pending_items": value.get("pending_items"),
                    "pending_items_count": value.get("pending_items_count"),
                    "queue_sha256": value.get("queue_sha256"),
                    "prerequisite_closed_rows": list(stage.prerequisites),
                }
            )
    return result


def initial_anchors(
    args: Args,
    row06_binding_payload: bytes,
    row06_approval_payload: bytes,
    row06_receipt_payload: bytes,
) -> dict[str, object]:
    transfer_path = shutdown.transfer_receipt_path(args.execution.receipt_dir, ("01",))
    transfer_anchor, _transfer_payload = private_anchor(
        transfer_path,
        modes=frozenset({0o400}),
        label="Source-1376 first transfer receipt",
    )
    return {
        "row06_binding": {
            "path": str(args.row06_binding),
            "mode": "0444",
            "size": len(row06_binding_payload),
            "sha256": shutdown.sha256(row06_binding_payload),
        },
        "row06_approval": {
            "path": str(args.row06_approval),
            "mode": "0400",
            "size": len(row06_approval_payload),
            "sha256": shutdown.sha256(row06_approval_payload),
        },
        "row06_receipt": {
            "path": str(shutdown.close_receipt_path(args.execution.receipt_dir, ("06",))),
            "mode": "0400",
            "size": len(row06_receipt_payload),
            "sha256": shutdown.sha256(row06_receipt_payload),
        },
        "first_transfer_receipt": transfer_anchor,
    }


def build_binding(
    args: Args,
    rows: dict[str, shutdown.PlanRow],
    paths: tuple[Path, ...],
    snapshots: dict[Path, tuple[os.stat_result, bytes]],
) -> dict[str, object]:
    row06_binding, row06_payload, row06_approval_payload, row06_receipt_payload, additions = validate_row06_chain(args, rows)
    helper, _helper_payload, _helper_state = helper_identity()
    continuation = row06_binding.get("continuation")
    if not isinstance(continuation, dict) or not isinstance(continuation.get("executor"), dict):
        raise TaskFrontmatterError("Source-1376 row-06 continuation identity is malformed.")
    challenge = secrets.token_hex(32)
    return {
        "schema": BINDING_SCHEMA,
        "created_at": datetime.now().astimezone().isoformat(),
        "purpose": PURPOSE,
        "root": str(args.execution.root),
        "base": {
            "plan": {"path": str(args.execution.plan), "sha256": shutdown.PLAN_SHA256},
            "execution_binding": {
                "path": str(args.execution.binding),
                "sha256": shutdown.EXECUTION_BINDING_SHA256,
            },
            "prepared_binding": {
                "path": str(args.execution.prepared_binding),
                "sha256": args.execution.prepared_binding_sha256,
            },
            "base_review_approval": {"path": str(args.execution.review_approval)},
        },
        "prior_locked_handoff": initial_anchors(
            args,
            row06_payload,
            row06_approval_payload,
            row06_receipt_payload,
        ),
        "base_inventory_additions": additions,
        "implementation": helper,
        "continuation_executor": continuation["executor"],
        "review_gate": review_gate(args, challenge),
        "stages": stage_manifest(args.execution),
        "nondeferred_transfer_schedule": [list(group) for group in shutdown.transfer_schedule(rows, include_deferred=False)],
        "initial_markdown_inventory": [shutdown.snapshot_manifest_entry(args.execution.root, path, *snapshots[path]) for path in paths],
        "receipt_directory": str(args.execution.receipt_dir),
        "packet_output": str(args.execution.packet_output),
        "protected": {
            "human_target": "hamh:1",
            "root_target": "amh:1",
            "rows": sorted(shutdown.PROTECTED_ROWS),
        },
        "boundaries": BOUNDARIES,
        "execution_rule": EXECUTION_RULE,
    }


def validate_binding_static(
    args: Args,
    rows: dict[str, shutdown.PlanRow],
    binding: dict[str, object],
) -> tuple[dict[Path, dict[str, object]], list[dict[str, object]]]:
    row06_binding, row06_payload, row06_approval_payload, row06_receipt_payload, additions = validate_row06_chain(args, rows)
    helper, _helper_payload, _helper_state = helper_identity()
    continuation = row06_binding.get("continuation")
    gate = binding.get("review_gate")
    if not isinstance(continuation, dict) or not isinstance(continuation.get("executor"), dict):
        raise TaskFrontmatterError("Source-1376 row-06 continuation identity is malformed.")
    expected_base = {
        "plan": {"path": str(args.execution.plan), "sha256": shutdown.PLAN_SHA256},
        "execution_binding": {
            "path": str(args.execution.binding),
            "sha256": shutdown.EXECUTION_BINDING_SHA256,
        },
        "prepared_binding": {
            "path": str(args.execution.prepared_binding),
            "sha256": args.execution.prepared_binding_sha256,
        },
        "base_review_approval": {"path": str(args.execution.review_approval)},
    }
    if (
        set(binding)
        != {
            "schema",
            "created_at",
            "purpose",
            "root",
            "base",
            "prior_locked_handoff",
            "base_inventory_additions",
            "implementation",
            "continuation_executor",
            "review_gate",
            "stages",
            "nondeferred_transfer_schedule",
            "initial_markdown_inventory",
            "receipt_directory",
            "packet_output",
            "protected",
            "boundaries",
            "execution_rule",
        }
        or binding.get("schema") != BINDING_SCHEMA
        or not isinstance(binding.get("created_at"), str)
        or binding.get("purpose") != PURPOSE
        or binding.get("root") != str(args.execution.root)
        or binding.get("base") != expected_base
        or binding.get("prior_locked_handoff") != initial_anchors(args, row06_payload, row06_approval_payload, row06_receipt_payload)
        or binding.get("base_inventory_additions") != additions
        or binding.get("implementation") != helper
        or binding.get("continuation_executor") != continuation["executor"]
        or not isinstance(gate, dict)
        or gate != review_gate(args, str(gate.get("challenge", "")))
        or binding.get("stages") != stage_manifest(args.execution)
        or binding.get("nondeferred_transfer_schedule") != [list(group) for group in shutdown.transfer_schedule(rows, include_deferred=False)]
        or binding.get("receipt_directory") != str(args.execution.receipt_dir)
        or binding.get("packet_output") != str(args.execution.packet_output)
        or binding.get("protected")
        != {
            "human_target": "hamh:1",
            "root_target": "amh:1",
            "rows": sorted(shutdown.PROTECTED_ROWS),
        }
        or binding.get("boundaries") != BOUNDARIES
        or binding.get("execution_rule") != EXECUTION_RULE
    ):
        raise TaskFrontmatterError("Source-1376 shared-stage binding breaks its reviewed contract.")
    try:
        datetime.fromisoformat(str(binding["created_at"]))
    except ValueError as exc:
        raise TaskFrontmatterError("Source-1376 shared-stage timestamp is invalid.") from exc
    inventory = shutdown.prepared_binding_inventory(
        {"markdown_inventory": binding.get("initial_markdown_inventory")},
        args.execution.root,
    )
    return inventory, additions


def load_binding(
    args: Args,
    rows: dict[str, shutdown.PlanRow],
    expected_digest: str = "",
) -> tuple[dict[str, object], str, bytes, dict[Path, dict[str, object]], list[dict[str, object]]]:
    binding, payload = shutdown.read_immutable_json(args.prepared_binding)
    digest = shutdown.sha256(payload)
    required_digest = expected_digest or args.prepared_binding_sha256
    if shutdown.SHA256_RE.fullmatch(required_digest) is None or digest != required_digest:
        raise TaskFrontmatterError("Source-1376 shared-stage binding digest changed.")
    inventory, additions = validate_binding_static(args, rows, binding)
    _approval, approval_payload = validate_review_approval(args, binding, digest)
    return binding, digest, approval_payload, inventory, additions


def validate_live_stage_authority(
    args: Args,
    rows: dict[str, shutdown.PlanRow],
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    additions: list[dict[str, object]],
) -> None:
    checked, digest, approval, _inventory, checked_additions = load_binding(
        args,
        rows,
        binding_digest,
    )
    if checked != binding or digest != binding_digest or approval != approval_payload or checked_additions != additions:
        raise TaskFrontmatterError("Source-1376 shared-stage live authority changed.")
    for stage in STAGES:
        receipt_path = shutdown.close_receipt_path(args.execution.receipt_dir, (stage.row_id,))
        loaded = shutdown.read_private_json(receipt_path)
        if loaded is None:
            continue
        shutdown.validate_close_receipt(args.execution, rows, (stage.row_id,), loaded[0])
        validate_disposition_receipt(
            loaded[0],
            stage_disposition(
                args,
                binding,
                binding_digest,
                approval_payload,
                stage,
            ),
        )


def stable_snapshot(paths: tuple[Path, ...]) -> dict[Path, tuple[os.stat_result, bytes]]:
    return {path: shutdown.task_snapshot(path) for path in paths}


def require_snapshot(
    root: Path,
    expected_paths: tuple[Path, ...],
    expected: dict[Path, tuple[os.stat_result, bytes]],
) -> None:
    current = shutdown.markdown_paths(root)
    if current != expected_paths:
        raise TaskFrontmatterError("Source-1376 shared-stage Markdown membership changed before lock acquisition.")
    for path in current:
        state, payload = shutdown.task_snapshot(path)
        prior_state, prior_payload = expected[path]
        if payload != prior_payload or not shutdown.same_file_state(prior_state, state):
            raise TaskFrontmatterError(f"Source-1376 shared-stage snapshot changed before lock acquisition: {shutdown.relative_task_ref(root, path)}")


def require_bound_inventory(
    root: Path,
    inventory: dict[Path, dict[str, object]],
    *,
    mutable: frozenset[Path] = frozenset(),
) -> None:
    paths = shutdown.markdown_paths(root)
    if set(paths) != set(inventory):
        raise TaskFrontmatterError("Source-1376 shared-stage reviewed Markdown membership changed.")
    for path in paths:
        if path in mutable:
            continue
        state, payload = shutdown.task_snapshot(path)
        if shutdown.snapshot_manifest_entry(root, path, state, payload) != inventory[path]:
            raise TaskFrontmatterError(f"Source-1376 shared-stage reviewed Markdown bytes changed: {shutdown.relative_task_ref(root, path)}")


def lock_paths(args: Args, rows: dict[str, shutdown.PlanRow], markdown: tuple[Path, ...]) -> tuple[Path, ...]:
    execution = args.execution
    paths = {
        *markdown,
        *shutdown.closure_custody_paths(execution, rows),
        *execution.receipt_dir.glob("transfer-*.json"),
        *execution.receipt_dir.glob("close-*.json"),
        *execution.receipt_dir.glob(".close-*.journal.json"),
        execution.root / shutdown.TRANSFER_JOURNAL,
        execution.root / shutdown.LEGACY_TRANSFER_JOURNAL,
        execution.root / "TODO.md",
        execution.receipt_dir,
        execution.packet_output,
        args.row06_binding,
        args.row06_approval,
        args.prepared_binding,
        args.review_approval,
        Path(__file__).resolve(),
    }
    for stage in STAGES:
        paths.add(shutdown.close_receipt_path(execution.receipt_dir, (stage.row_id,)))
        paths.add(shutdown.close_journal_path(execution.receipt_dir, (stage.row_id,)))
    return tuple(sorted(paths))


def stage_disposition(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    stage: Stage,
) -> dict[str, object]:
    values = stage_values_for_binding(binding)
    survivor = values[stage.survivor_id]
    return {
        "schema": DISPOSITION_SCHEMA,
        "prepared_binding": str(args.prepared_binding),
        "prepared_binding_sha256": binding_digest,
        "review_approval": str(args.review_approval),
        "review_approval_sha256": shutdown.sha256(approval_payload),
        "implementation": binding["implementation"],
        "closed_row": stage.row_id,
        "surviving_row": stage.survivor_id,
        "surviving_task": survivor["task"],
        "surviving_sha256": survivor["sha256"],
        "surviving_queue_sha256": survivor["queue_sha256"],
        "surviving_pending_items": survivor["pending_items"],
        "shared_target": stage.target,
        "target_state": "missing",
        "required_active_owners_before": sorted(
            (
                str(values[stage.row_id]["task"]),
                str(values[stage.survivor_id]["task"]),
            )
        ),
        "required_active_owner_after": survivor["task"],
        "prerequisite_closed_rows": list(stage.prerequisites),
        "reason": (
            f"The immutable Source-1376 plan requires empty historical row {stage.row_id} to close without tmux before non-empty "
            f"shared-target row {stage.survivor_id} can become the sole active owner."
        ),
    }


def rows_for_binding(binding: dict[str, object]) -> dict[str, str]:
    return {row_id: str(value["task"]) for row_id, value in stage_values_for_binding(binding).items()}


def stage_values_for_binding(binding: dict[str, object]) -> dict[str, dict[str, object]]:
    stages = binding.get("stages")
    if not isinstance(stages, list):
        raise TaskFrontmatterError("Source-1376 shared-stage row manifest is malformed.")
    result: dict[str, dict[str, object]] = {}
    for value in stages:
        if not isinstance(value, dict) or not isinstance(value.get("row"), str) or not isinstance(value.get("task"), str):
            raise TaskFrontmatterError("Source-1376 shared-stage row identity is malformed.")
        result[str(value["row"])] = value
    if set(result) != {stage.row_id for stage in STAGES} | {stage.survivor_id for stage in STAGES}:
        raise TaskFrontmatterError("Source-1376 shared-stage row identities changed.")
    return result


def validate_pair_preclose(
    execution: shutdown.Args,
    rows: dict[str, shutdown.PlanRow],
    stage: Stage,
    *,
    require_children_closed: bool,
) -> tuple[Path, bytes, Path, bytes]:
    row = rows[stage.row_id]
    survivor = rows[stage.survivor_id]
    task = shutdown.plan_path(execution.root, row)
    survivor_path = shutdown.plan_path(execution.root, survivor)
    task_payload = shutdown.task_bytes(task)
    survivor_payload = shutdown.task_bytes(survivor_path)
    _task_text, metadata = shutdown.validate_original_row(execution.root, row, task_payload)
    _survivor_text, survivor_metadata = shutdown.validate_original_row(execution.root, survivor, survivor_payload)
    if row.runat != stage.target or survivor.runat != stage.target or metadata.pending_task_items or not survivor_metadata.pending_task_items:
        raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} shared-stage plan identity changed.")
    owners = shutdown.authoritative_active_target_task_paths(execution.root, stage.target)
    if tuple(owners) != tuple(sorted((task, survivor_path))):
        raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} shared-stage ownership changed.")
    if shutdown.exact_pane_id(stage.target):
        raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} missing historical target became live.")
    if require_children_closed:
        shutdown.ensure_manager_has_no_active_children(execution.root, task, metadata)
        if metadata.is_manager and shutdown.live_source1352_senders():
            raise TaskFrontmatterError("a Source-1352 sender remains live before shared-stage manager closure.")
        for row_id in stage.prerequisites:
            loaded = shutdown.read_private_json(
                shutdown.close_receipt_path(execution.receipt_dir, (row_id,)),
                required=True,
            )
            assert loaded is not None
            shutdown.validate_close_receipt(execution, rows, (row_id,), loaded[0])
    return task, task_payload, survivor_path, survivor_payload


def validate_disposition_receipt(
    receipt: dict[str, object],
    expected: dict[str, object],
) -> None:
    if receipt.get("supplemental_disposition") != expected:
        raise TaskFrontmatterError("Source-1376 shared-stage receipt does not rederive from its reviewed binding.")


def require_stage_transition_guard(
    execution: shutdown.Args,
    rows: dict[str, shutdown.PlanRow],
    stage: Stage,
    journal: dict[str, object],
) -> None:
    """Recheck absent-pane and exact-owner state immediately before bookkeeping."""

    row = rows[stage.row_id]
    survivor = rows[stage.survivor_id]
    task = shutdown.plan_path(execution.root, row)
    survivor_path = shutdown.plan_path(execution.root, survivor)
    before_values = shutdown.string_mapping(journal.get("tasks_before"), "shared-stage task-before map")
    after_values = shutdown.string_mapping(journal.get("tasks_after"), "shared-stage task-after map")
    if set(before_values) != {row.task_ref} or set(after_values) != {row.task_ref}:
        raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} journal task boundary changed.")
    current = shutdown.task_bytes(task)
    before = before_values[row.task_ref].encode()
    after = after_values[row.task_ref].encode()
    if current == before:
        expected_owners = tuple(sorted((task, survivor_path)))
    elif current == after:
        expected_owners = (survivor_path,)
    else:
        raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} left its journal transition states.")
    survivor_payload = shutdown.task_bytes(survivor_path)
    _text, survivor_metadata = shutdown.validate_original_row(execution.root, survivor, survivor_payload)
    if not survivor_metadata.pending_task_items:
        raise TaskFrontmatterError(f"Source-1376 row {stage.survivor_id} lost its preserved queue.")
    if shutdown.exact_pane_id(stage.target):
        raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} missing historical target became live before bookkeeping.")
    if shutdown.authoritative_active_target_task_paths(execution.root, stage.target) != expected_owners:
        raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} ownership changed before bookkeeping.")


def require_immediate_stage_postcondition(
    execution: shutdown.Args,
    rows: dict[str, shutdown.PlanRow],
    stage: Stage,
    survivor_payload: bytes,
) -> None:
    survivor = shutdown.plan_path(execution.root, rows[stage.survivor_id])
    if shutdown.authoritative_active_target_task_paths(execution.root, stage.target) != (survivor,) or shutdown.task_bytes(survivor) != survivor_payload or shutdown.exact_pane_id(stage.target):
        raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} did not leave its exact sole survivor.")


def commit_stage_locked(
    args: Args,
    rows: dict[str, shutdown.PlanRow],
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    stage: Stage,
) -> dict[str, object]:
    execution = args.execution
    row = rows[stage.row_id]
    receipt_path = shutdown.close_receipt_path(execution.receipt_dir, (stage.row_id,))
    journal_path = shutdown.close_journal_path(execution.receipt_dir, (stage.row_id,))
    prior = shutdown.read_private_json(receipt_path)
    journal = shutdown.read_private_json(journal_path)
    if prior is not None and journal is not None:
        raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} has both journal and receipt state.")
    if prior is not None:
        shutdown.validate_close_receipt(execution, rows, (stage.row_id,), prior[0])
        validate_disposition_receipt(
            prior[0],
            stage_disposition(args, binding, binding_digest, approval_payload, stage),
        )
        return prior[0]
    if journal is not None:
        selected = shutdown.validate_close_journal_state_locked(execution, rows, journal_path, journal[0])
        if selected != (stage.row_id,):
            raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} recovery journal names another row.")
        receipt_value = journal[0].get("receipt")
        if not isinstance(receipt_value, dict):
            raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} recovery receipt is malformed.")
        receipt = cast(dict[str, object], receipt_value)
        validate_disposition_receipt(
            receipt,
            stage_disposition(args, binding, binding_digest, approval_payload, stage),
        )
        survivor_payload = shutdown.task_bytes(shutdown.plan_path(execution.root, rows[stage.survivor_id]))
        require_stage_transition_guard(execution, rows, stage, journal[0])
        completed = shutdown.finish_close_bookkeeping_locked(
            execution,
            rows,
            journal_path,
            journal[0],
            journal[1],
        )
        expected_disposition = receipt.get("supplemental_disposition")
        if not isinstance(expected_disposition, dict):
            raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} recovery disposition is malformed.")
        validate_disposition_receipt(completed, cast(dict[str, object], expected_disposition))
        require_immediate_stage_postcondition(execution, rows, stage, survivor_payload)
        return completed
    task, task_payload, survivor_path, survivor_payload = validate_pair_preclose(
        execution,
        rows,
        stage,
        require_children_closed=stage == SECOND_STAGE,
    )
    _task_state, checked_task_payload = shutdown.task_snapshot(task)
    _survivor_state, checked_survivor_payload = shutdown.task_snapshot(survivor_path)
    if checked_task_payload != task_payload or checked_survivor_payload != survivor_payload:
        raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} shared-stage snapshot changed.")
    text, metadata = shutdown.validate_original_row(execution.root, row, task_payload)
    if shutdown.has_pending_marker(text):
        raise TaskFrontmatterError(f"Source-1376 row {stage.row_id} retains a pending marker.")
    note = shutdown.close_record(
        execution,
        row,
        "missing-target",
        receipt_path,
        target=stage.target,
        protected_row="",
    )
    updated_task = shutdown.update_frontmatter_status(
        shutdown.append_comment(text, note),
        "done",
        "",
        execution.root,
    )
    todo = execution.root / "TODO.md"
    todo_text = todo.read_text(encoding="utf-8")
    updated_todo, before_sections, after_sections = shutdown.prepare_todo_close(
        execution.root,
        task,
        todo_text,
        stage.target,
    )
    disposition = stage_disposition(
        args,
        binding,
        binding_digest,
        approval_payload,
        stage,
    )
    receipt: dict[str, object] = {
        "schema": "omo-source1376-close/v1",
        "rows": [stage.row_id],
        "plan_sha256": shutdown.PLAN_SHA256,
        "execution_binding_sha256": shutdown.EXECUTION_BINDING_SHA256,
        "prepared_binding_sha256": shutdown.prepared_binding_digest(execution),
        "authority_sha256": shutdown.AUTHORITY_SHA256,
        "mode": "missing-target",
        "task": row.task_ref,
        "task_before_sha256": shutdown.sha256(task_payload),
        "task_after_sha256": shutdown.sha256(updated_task.encode()),
        "target": stage.target,
        "pane_before": "",
        "pane_after": "",
        "session_id": "",
        "mail": "suppressed",
        "note": note,
        "todo_before_sections": list(before_sections),
        "todo_after_sections": list(after_sections),
        "supplemental_disposition": disposition,
    }
    journal_value: dict[str, object] = {
        "schema": "omo-source1376-close-journal/v1",
        "phase": "bookkeeping",
        "rows": [stage.row_id],
        "target": stage.target,
        "receipt_path": str(receipt_path),
        "tasks_before": {row.task_ref: text},
        "tasks_after": {row.task_ref: updated_task},
        "todo_before": todo_text,
        "todo_after": updated_todo,
        "protected_sha256": {},
        "preserved_pane": "",
        "receipt": receipt,
    }
    _ = metadata
    journal_payload = shutdown.write_private_json(journal_path, journal_value, final=False)
    require_stage_transition_guard(execution, rows, stage, journal_value)
    completed = shutdown.finish_close_bookkeeping_locked(
        execution,
        rows,
        journal_path,
        journal_value,
        journal_payload,
    )
    validate_disposition_receipt(completed, disposition)
    require_immediate_stage_postcondition(execution, rows, stage, survivor_payload)
    return completed


def initial_receipt_state(args: Args) -> None:
    execution = args.execution
    expected_transfer = shutdown.transfer_receipt_path(execution.receipt_dir, ("01",))
    expected_close = shutdown.close_receipt_path(execution.receipt_dir, ("06",))
    if tuple(sorted(execution.receipt_dir.glob("transfer-*.json"))) != (expected_transfer,):
        raise TaskFrontmatterError("Source-1376 shared-stage initial transfer receipt set changed.")
    if tuple(sorted(execution.receipt_dir.glob("close-*.json"))) != (expected_close,):
        raise TaskFrontmatterError("Source-1376 shared-stage initial close receipt set changed.")
    if tuple(execution.receipt_dir.glob(".close-*.journal.json")):
        raise TaskFrontmatterError("Source-1376 shared-stage initial closure journal appeared.")
    if shutdown.path_entry_exists(execution.root / shutdown.TRANSFER_JOURNAL) or shutdown.path_entry_exists(execution.packet_output):
        raise TaskFrontmatterError("Source-1376 shared-stage initial transaction state changed.")


def prepare_and_close_first(
    args: Args,
) -> tuple[dict[str, object], str, bytes, list[dict[str, object]], dict[str, shutdown.PlanRow]]:
    execution = args.execution
    with row06.prepared_binding_extension_scope(execution):
        rows = shutdown.effective_execution_rows(execution)
        shutdown.validate_initial_state(execution, rows)
        with shutdown.root_membership_lock(execution.root), shutdown.task_target_lock(execution.root, FIRST_STAGE.target), shutdown.task_target_lock(execution.root, SECOND_STAGE.target):
            paths = shutdown.markdown_paths(execution.root)
            with ExitStack() as locks:
                for path in lock_paths(args, rows, paths):
                    locks.enter_context(shutdown.task_file_lock(path))
                shutdown.validate_operation_bindings_locked(execution, rows)
                shutdown.validate_escrow_custody_locked(execution, rows)
                row06_binding, _payload, _approval, _receipt, additions = validate_row06_chain(args, rows)
                _ = row06_binding
                prior_receipt = shutdown.read_private_json(shutdown.close_receipt_path(execution.receipt_dir, (FIRST_STAGE.row_id,)))
                prior_journal = shutdown.read_private_json(shutdown.close_journal_path(execution.receipt_dir, (FIRST_STAGE.row_id,)))
                if not args.prepared_binding_sha256:
                    if not args.reviewed_handoff or prior_receipt is not None or prior_journal is not None:
                        raise TaskFrontmatterError("a fresh Source-1376 shared-stage handoff requires pristine row-39 state.")
                    initial_receipt_state(args)
                    _ = validate_pair_preclose(execution, rows, FIRST_STAGE, require_children_closed=True)
                    _ = validate_pair_preclose(execution, rows, SECOND_STAGE, require_children_closed=False)
                    snapshots = stable_snapshot(paths)
                    binding = build_binding(args, rows, paths, snapshots)
                    binding_payload = write_immutable_binding(args.prepared_binding, binding)
                    binding_digest = shutdown.sha256(binding_payload)
                    inventory, bound_additions = validate_binding_static(args, rows, binding)
                    if additions != bound_additions:
                        raise TaskFrontmatterError("Source-1376 shared-stage inventory extension changed during publication.")
                    require_bound_inventory(execution.root, inventory)
                    _approval, approval_payload = wait_for_review_approval(args, binding, binding_digest)
                    checked_inventory, checked_additions = validate_binding_static(args, rows, binding)
                    if checked_additions != additions:
                        raise TaskFrontmatterError("Source-1376 shared-stage additions changed after review.")
                    require_bound_inventory(execution.root, checked_inventory)
                    initial_receipt_state(args)
                else:
                    binding, binding_digest, approval_payload, inventory, bound_additions = load_binding(args, rows)
                    if additions != bound_additions:
                        raise TaskFrontmatterError("Source-1376 shared-stage additions changed on resume.")
                    if prior_receipt is None:
                        mutable = frozenset(
                            {
                                shutdown.plan_path(execution.root, rows[FIRST_STAGE.row_id]),
                                (execution.root / "TODO.md").resolve(),
                            }
                        )
                        require_bound_inventory(execution.root, inventory, mutable=mutable if prior_journal else frozenset())
                        if prior_journal is None:
                            initial_receipt_state(args)
                receipt = commit_stage_locked(
                    args,
                    rows,
                    binding,
                    binding_digest,
                    approval_payload,
                    FIRST_STAGE,
                )
                print(f"closed row {FIRST_STAGE.row_id} mode={receipt['mode']}", flush=True)
                return binding, binding_digest, approval_payload, additions, rows


def expected_row37_error(execution: shutdown.Args, rows: dict[str, shutdown.PlanRow]) -> str:
    owners = tuple(
        sorted(
            (
                shutdown.plan_path(execution.root, rows[SECOND_STAGE.row_id]),
                shutdown.plan_path(execution.root, rows[SECOND_STAGE.survivor_id]),
            )
        )
    )
    refs = ", ".join(shutdown.relative_task_ref(execution.root, owner) for owner in owners)
    return f"row {SECOND_STAGE.row_id} is not the sole active target owner before closure: {refs}."


def run_main_until_second_stage(
    args: Args,
    rows: dict[str, shutdown.PlanRow],
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    additions: list[dict[str, object]],
) -> bool:
    validate_live_stage_authority(
        args,
        rows,
        binding,
        binding_digest,
        approval_payload,
        additions,
    )
    try:
        with row06.prepared_binding_extension_scope(args.execution, additions):
            shutdown.apply(args.execution)
    except TaskFrontmatterError as exc:
        if str(exc) != expected_row37_error(args.execution, rows):
            raise
        print("unchanged executor reached reviewed row-37 shared-owner stop", flush=True)
        return False
    return True


def require_second_stage_receipts(
    args: Args,
    rows: dict[str, shutdown.PlanRow],
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    *,
    row37_present: bool,
) -> None:
    execution = args.execution
    transfers = shutdown.validated_transfer_receipts(execution, rows)
    expected_schedule = shutdown.transfer_schedule(rows, include_deferred=False)
    actual_groups: list[tuple[str, ...]] = []
    for receipt in transfers:
        row_values = receipt.get("rows")
        if not isinstance(row_values, list) or any(not isinstance(row_id, str) for row_id in row_values):
            raise TaskFrontmatterError("Source-1376 row-37 stage transfer receipt rows are malformed.")
        actual_groups.append(tuple(row_values))
    actual_schedule = tuple(actual_groups)
    if actual_schedule != expected_schedule:
        raise TaskFrontmatterError("Source-1376 row-37 stage lacks the complete nondeferred transfer prefix.")
    expected_close_ids = {"06", "39", *SECOND_STAGE.prerequisites}
    if row37_present:
        expected_close_ids.add("37")
    expected_paths = {shutdown.close_receipt_path(execution.receipt_dir, (row_id,)) for row_id in expected_close_ids}
    if set(execution.receipt_dir.glob("close-*.json")) != expected_paths:
        raise TaskFrontmatterError("Source-1376 row-37 stage close receipt set changed.")
    for row_id in sorted(expected_close_ids):
        loaded = shutdown.read_private_json(
            shutdown.close_receipt_path(execution.receipt_dir, (row_id,)),
            required=True,
        )
        assert loaded is not None
        shutdown.validate_close_receipt(execution, rows, (row_id,), loaded[0])
        if row_id == FIRST_STAGE.row_id:
            validate_disposition_receipt(
                loaded[0],
                stage_disposition(
                    args,
                    binding,
                    binding_digest,
                    approval_payload,
                    FIRST_STAGE,
                ),
            )
        elif row_id == SECOND_STAGE.row_id:
            validate_disposition_receipt(
                loaded[0],
                stage_disposition(
                    args,
                    binding,
                    binding_digest,
                    approval_payload,
                    SECOND_STAGE,
                ),
            )
    journal_paths = tuple(sorted(execution.receipt_dir.glob(".close-*.journal.json")))
    expected_journal = shutdown.close_journal_path(execution.receipt_dir, (SECOND_STAGE.row_id,))
    if journal_paths not in {(), (expected_journal,)}:
        raise TaskFrontmatterError("Source-1376 row-37 stage found an unrelated close journal.")
    if shutdown.path_entry_exists(execution.root / shutdown.TRANSFER_JOURNAL) or shutdown.path_entry_exists(execution.packet_output):
        raise TaskFrontmatterError("Source-1376 row-37 stage found unexpected terminal transaction state.")


def close_second_stage(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    additions: list[dict[str, object]],
    rows: dict[str, shutdown.PlanRow],
) -> None:
    execution = args.execution
    with row06.prepared_binding_extension_scope(execution, additions):
        shutdown.validate_initial_state(execution, rows)
        paths = shutdown.markdown_paths(execution.root)
        snapshots = stable_snapshot(paths)
        with shutdown.root_membership_lock(execution.root), shutdown.task_target_lock(execution.root, SECOND_STAGE.target):
            with ExitStack() as locks:
                for path in lock_paths(args, rows, paths):
                    locks.enter_context(shutdown.task_file_lock(path))
                require_snapshot(execution.root, paths, snapshots)
                validate_live_stage_authority(
                    args,
                    rows,
                    binding,
                    binding_digest,
                    approval_payload,
                    additions,
                )
                shutdown.validate_operation_bindings_locked(execution, rows)
                shutdown.validate_escrow_custody_locked(execution, rows)
                receipt_path = shutdown.close_receipt_path(execution.receipt_dir, (SECOND_STAGE.row_id,))
                journal_path = shutdown.close_journal_path(execution.receipt_dir, (SECOND_STAGE.row_id,))
                require_second_stage_receipts(
                    args,
                    rows,
                    binding,
                    binding_digest,
                    approval_payload,
                    row37_present=shutdown.read_private_json(receipt_path) is not None,
                )
                if shutdown.read_private_json(receipt_path) is None and shutdown.read_private_json(journal_path) is None:
                    _ = validate_pair_preclose(execution, rows, SECOND_STAGE, require_children_closed=True)
                receipt = commit_stage_locked(
                    args,
                    rows,
                    binding,
                    binding_digest,
                    approval_payload,
                    SECOND_STAGE,
                )
                print(f"closed row {SECOND_STAGE.row_id} mode={receipt['mode']}", flush=True)


def validate_completed_second_stage(
    args: Args,
    rows: dict[str, shutdown.PlanRow],
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
) -> None:
    receipt_path = shutdown.close_receipt_path(args.execution.receipt_dir, (SECOND_STAGE.row_id,))
    loaded = shutdown.read_private_json(receipt_path, required=True)
    assert loaded is not None
    shutdown.validate_close_receipt(args.execution, rows, (SECOND_STAGE.row_id,), loaded[0])
    validate_disposition_receipt(
        loaded[0],
        stage_disposition(
            args,
            binding,
            binding_digest,
            approval_payload,
            SECOND_STAGE,
        ),
    )


def run(args: Args) -> int:
    try:
        binding, binding_digest, approval_payload, additions, rows = prepare_and_close_first(args)
        if args.continue_execution:
            completed = run_main_until_second_stage(
                args,
                rows,
                binding,
                binding_digest,
                approval_payload,
                additions,
            )
            if completed:
                validate_live_stage_authority(
                    args,
                    rows,
                    binding,
                    binding_digest,
                    approval_payload,
                    additions,
                )
                validate_completed_second_stage(args, rows, binding, binding_digest, approval_payload)
            else:
                close_second_stage(
                    args,
                    binding,
                    binding_digest,
                    approval_payload,
                    additions,
                    rows,
                )
                validate_live_stage_authority(
                    args,
                    rows,
                    binding,
                    binding_digest,
                    approval_payload,
                    additions,
                )
                validate_completed_second_stage(args, rows, binding, binding_digest, approval_payload)
                require_second_stage_receipts(
                    args,
                    rows,
                    binding,
                    binding_digest,
                    approval_payload,
                    row37_present=True,
                )
                with row06.prepared_binding_extension_scope(args.execution, additions):
                    shutdown.apply(args.execution)
        print("committed Source-1376 reviewed shared stages", flush=True)
        return 0
    except (OSError, TaskFrontmatterError, RuntimeError, ValueError) as exc:
        print(f"omo_source1376_shared_stage_prepare.py: {exc}", file=sys.stderr)
        return 2


def parse_args(argv: list[str]) -> Args:
    parser = argparse.ArgumentParser(add_help=False)
    _ = parser.add_argument("--shared-row06-binding", type=Path, required=True)
    _ = parser.add_argument("--shared-row06-binding-sha256", required=True)
    _ = parser.add_argument("--shared-row06-review-approval", type=Path, required=True)
    _ = parser.add_argument("--shared-prepared-binding", type=Path, required=True)
    _ = parser.add_argument("--shared-prepared-binding-sha256", default="")
    _ = parser.add_argument("--shared-review-approval-output", type=Path, required=True)
    _ = parser.add_argument("--shared-reviewed-handoff", action="store_true")
    _ = parser.add_argument("--shared-continue-execution", action="store_true")
    parsed, remaining = parser.parse_known_args(argv)
    execution = shutdown.parse_args(remaining)
    values = (
        parsed.shared_row06_binding,
        parsed.shared_row06_review_approval,
        parsed.shared_prepared_binding,
        parsed.shared_review_approval_output,
    )
    assert all(isinstance(value, Path) for value in values)
    row06_binding, row06_approval, prepared_binding, review_approval = (value.resolve() for value in values if isinstance(value, Path))
    artifacts = {row06_binding, row06_approval, prepared_binding, review_approval}
    execution_artifacts = {
        path
        for path in (
            execution.plan,
            execution.binding,
            execution.authority,
            execution.receipt_dir,
            execution.packet_output,
            execution.prepared_binding,
            execution.review_approval,
        )
        if isinstance(path, Path)
    }
    if (
        len(artifacts) != 4
        or bool(artifacts & execution_artifacts)
        or any(path.suffix != ".json" for path in artifacts)
        or any(path == execution.root or execution.root in path.parents for path in artifacts)
        or not prepared_binding.parent.is_dir()
        or not review_approval.parent.is_dir()
        or shutdown.SHA256_RE.fullmatch(str(parsed.shared_row06_binding_sha256)) is None
        or (parsed.shared_prepared_binding_sha256 and shutdown.SHA256_RE.fullmatch(str(parsed.shared_prepared_binding_sha256)) is None)
        or (bool(parsed.shared_reviewed_handoff) is bool(parsed.shared_prepared_binding_sha256))
    ):
        parser.error(
            "shared-stage artifacts must be four distinct external JSON paths; the row-06 digest is mandatory, a fresh reviewed handoff takes no shared digest, and a resume takes one exact shared digest"
        )
    return Args(
        execution,
        row06_binding,
        str(parsed.shared_row06_binding_sha256),
        row06_approval,
        prepared_binding,
        str(parsed.shared_prepared_binding_sha256),
        review_approval,
        bool(parsed.shared_reviewed_handoff),
        bool(parsed.shared_continue_execution),
    )


def main(argv: list[str] | None = None) -> int:
    return run(parse_args(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
