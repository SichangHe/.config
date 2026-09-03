#!/usr/bin/env python3
"""Commit the reviewed Source-1376 row-06 historical shared-target disposition."""

from __future__ import annotations

import argparse
import base64
import binascii
import copy
import os
import secrets
import sys
import threading
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from omo_manager import omo_source1376_shutdown as shutdown
from omo_manager.omo_agent_status import TaskFrontmatterError


ROW_ID = "06"
SURVIVING_ROW_ID = "05"
FIRST_TRANSFER_ROW_ID = "01"
TARGET = "agent_managers:14"
BINDING_SCHEMA = "omo-source1376-row06-prepared-binding/v2"
APPROVAL_SCHEMA = "omo-source1376-row06-review-approval/v2"
DISPOSITION_SCHEMA = "omo-source1376-historical-shared-close/v2"
REVIEW_SCOPE = "one reviewed Source-1376 row-06 historical shared-target disposition, exact post-first-transfer Markdown membership extension, and continuation through the unchanged signed executor"
BINDING_PURPOSE = (
    "Authorize only the deterministic row-06 missing-target metadata closure after the reviewed row-01 transfer, while preserving "
    "the exact row-05 queue as the sole active owner of agent_managers:14, then continue the immutable Source-1376 plan through "
    "the unchanged executor while accepting only the explicitly bound post-first-transfer inventory additions."
)
EXECUTION_RULE = (
    "Hold the root-membership, target, complete Markdown inventory, transaction, binding, approval, helper, and output locks; "
    "revalidate this exact reviewed snapshot; atomically prepare and consume the standard row-06 journal; then prove row 05 is "
    "byte-identical and is the only active target owner before releasing any lock. Any continuation must use the unchanged signed "
    "executor and may extend the old prepared-binding membership only by the exact immutable additions recorded here; removal, "
    "substitution, addition, or byte drift of those added records aborts."
)
CONTINUATION_POLICY = (
    "Run only the base prepared binding's unchanged implementation. Revalidate the original signed document against its original "
    "inventory plus base_inventory_additions, require every base member to remain present, and require the added members to stay "
    "byte-, mode-, size-, path-, and membership-identical on every binding read."
)
DISPOSITION_REASON = (
    "The immutable Source-1376 plan requires metadata-close row 06 without tmux while preserving row 05, then proving row 05 is the sole active owner before its queue transfer and closure."
)


@dataclass(frozen=True)
class Row06Args:
    execution: shutdown.Args
    prepared_binding: Path
    prepared_binding_sha256: str
    review_approval: Path
    reviewed_handoff: bool
    continue_execution: bool = False


@dataclass(frozen=True)
class LockedPhase:
    name: str
    transfer_receipt: dict[str, object]
    transfer_payload: bytes
    journal: tuple[dict[str, object], bytes] | None
    close_receipt: tuple[dict[str, object], bytes] | None


def base_prepared_binding_value(
    execution: shutdown.Args,
    expected_additions: list[dict[str, object]] | None = None,
) -> tuple[dict[str, object], list[dict[str, object]]]:
    """Validate the old binding without rewriting it, allowing only exact added inventory members."""

    path = execution.prepared_binding
    if path is None or execution.prepare_binding or execution.reviewed_handoff:
        raise TaskFrontmatterError("row-06 inventory extension requires the reviewed base prepared binding.")
    if shutdown.SHA256_RE.fullmatch(execution.prepared_binding_sha256) is None:
        raise TaskFrontmatterError("row-06 inventory extension lacks the reviewed base binding digest.")
    value, payload = shutdown.read_immutable_json(path)
    if shutdown.sha256(payload) != execution.prepared_binding_sha256:
        raise TaskFrontmatterError("row-06 inventory extension base binding digest changed.")
    base_inventory = shutdown.prepared_binding_inventory(value, execution.root)
    current_paths = shutdown.markdown_paths(execution.root)
    if not set(base_inventory).issubset(current_paths):
        raise TaskFrontmatterError("row-06 inventory extension cannot remove a base-bound Markdown path.")
    additions = [shutdown.snapshot_manifest_entry(execution.root, candidate, *shutdown.task_snapshot(candidate)) for candidate in current_paths if candidate not in base_inventory]
    if expected_additions is not None and additions != expected_additions:
        raise TaskFrontmatterError("row-06 signed Markdown inventory additions changed.")
    manifest = value.get("markdown_inventory")
    if not isinstance(manifest, list):
        raise TaskFrontmatterError("row-06 base prepared Markdown inventory is malformed.")
    extended = copy.deepcopy(value)
    extended["markdown_inventory"] = sorted((*manifest, *additions), key=lambda entry: str(entry.get("task", "")))
    shutdown.validate_prepared_binding_document(execution, extended)
    shutdown.validate_review_approval(
        execution,
        path,
        execution.prepared_binding_sha256,
        value,
    )
    return value, additions


@contextmanager
def prepared_binding_extension_scope(
    execution: shutdown.Args,
    expected_additions: list[dict[str, object]] | None = None,
):
    """Route main-helper binding reads through the exact reviewed inventory-extension rule."""

    if threading.current_thread() is not threading.main_thread() or threading.active_count() != 1:
        raise TaskFrontmatterError("row-06 inventory extension requires one single-threaded main execution.")
    original = shutdown.prepared_binding_value
    owner_thread = threading.get_ident()

    def extended(candidate: shutdown.Args) -> dict[str, object] | None:
        if threading.get_ident() != owner_thread or candidate is not execution:
            raise TaskFrontmatterError("row-06 inventory extension escaped its exact execution context.")
        return base_prepared_binding_value(candidate, expected_additions)[0]

    shutdown.prepared_binding_value = extended
    try:
        yield
    finally:
        replaced = shutdown.prepared_binding_value is not extended
        shutdown.prepared_binding_value = original
        if replaced:
            raise TaskFrontmatterError("row-06 inventory extension hook changed during execution.")


def helper_identity() -> tuple[dict[str, object], bytes, os.stat_result]:
    path = Path(__file__).resolve()
    payload, state = shutdown.stable_owned_read(
        path,
        modes=frozenset({0o755}),
        label="Source-1376 row-06 supplemental helper",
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


def review_gate(args: Row06Args, challenge: str) -> dict[str, object]:
    if shutdown.SHA256_RE.fullmatch(challenge) is None:
        raise TaskFrontmatterError("Source-1376 row-06 review challenge is invalid.")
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
    args: Row06Args,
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
        raise TaskFrontmatterError("Source-1376 row-06 prepared review gate is malformed.")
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
    args: Row06Args,
    binding: dict[str, object],
    binding_digest: str,
) -> tuple[dict[str, object], bytes]:
    loaded = shutdown.read_private_json(args.review_approval, required=True)
    assert loaded is not None
    receipt, payload = loaded
    unsigned = approval_unsigned(args, binding, binding_digest)
    signature_value = receipt.get("signature")
    if set(receipt) != {*unsigned, "signature"} or any(receipt.get(key) != value for key, value in unsigned.items()) or not isinstance(signature_value, str):
        raise TaskFrontmatterError("Source-1376 row-06 review approval does not match the exact prepared binding.")
    try:
        signature = base64.b64decode(signature_value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise TaskFrontmatterError("Source-1376 row-06 review signature encoding is invalid.") from exc
    shutdown.verify_review_signature(shutdown.canonical_json(unsigned), signature)
    return receipt, payload


def wait_for_review_approval(
    args: Row06Args,
    binding: dict[str, object],
    binding_digest: str,
) -> tuple[dict[str, object], bytes]:
    unsigned = approval_unsigned(args, binding, binding_digest)
    signed_payload = shutdown.canonical_json(unsigned)
    print(f"row-06 prepared binding ready under locks: {args.prepared_binding}", flush=True)
    print(f"row-06 prepared binding sha256: {binding_digest}", flush=True)
    print(f"row-06 review approval unsigned payload base64: {base64.b64encode(signed_payload).decode('ascii')}", flush=True)
    print("awaiting reviewer Ed25519 signature on stdin: SIGNATURE <base64>", flush=True)
    line = sys.stdin.readline()
    prefix = "SIGNATURE "
    if not line.startswith(prefix) or not line.endswith("\n"):
        raise TaskFrontmatterError("Source-1376 row-06 locked handoff did not receive a reviewer signature.")
    signature_value = line[len(prefix) : -1]
    try:
        signature = base64.b64decode(signature_value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise TaskFrontmatterError("Source-1376 row-06 review signature encoding is invalid.") from exc
    shutdown.verify_review_signature(signed_payload, signature)
    expected = {**unsigned, "signature": signature_value}
    payload = shutdown.write_private_json(args.review_approval, expected, final=True)
    receipt, validated_payload = validate_review_approval(args, binding, binding_digest)
    if receipt != expected or validated_payload != payload:
        raise TaskFrontmatterError("Source-1376 row-06 immutable review approval changed after publication.")
    return receipt, payload


def write_immutable_binding(path: Path, document: dict[str, object]) -> bytes:
    payload = shutdown.write_private_json(path, document, final=True)
    os.chmod(path, 0o444)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    value, validated = shutdown.read_immutable_json(path)
    if value != document or validated != payload:
        raise TaskFrontmatterError("Source-1376 row-06 prepared binding changed after publication.")
    return payload


def close_state_paths(args: Row06Args) -> tuple[Path, Path]:
    receipt = shutdown.close_receipt_path(args.execution.receipt_dir, (ROW_ID,))
    journal = shutdown.close_journal_path(args.execution.receipt_dir, (ROW_ID,))
    return receipt, journal


def exact_transfer_receipt(
    args: shutdown.Args,
    rows: dict[str, shutdown.PlanRow],
) -> tuple[dict[str, object], bytes]:
    receipts = shutdown.validated_transfer_receipts(args, rows)
    if [receipt.get("rows") for receipt in receipts] != [[FIRST_TRANSFER_ROW_ID]]:
        raise TaskFrontmatterError("row-06 disposition requires exactly the reviewed row-01 transfer receipt.")
    expected_path = shutdown.transfer_receipt_path(args.receipt_dir, (FIRST_TRANSFER_ROW_ID,))
    actual_paths = tuple(sorted(args.receipt_dir.glob("transfer-*.json")))
    if actual_paths != (expected_path,):
        raise TaskFrontmatterError("row-06 disposition found an unexpected transfer receipt set.")
    loaded = shutdown.read_private_json(expected_path, required=True)
    assert loaded is not None
    if loaded[0] != receipts[0]:
        raise TaskFrontmatterError("row-06 disposition transfer receipt changed between validation and binding.")
    return loaded


def validate_unclosed_rows(
    args: shutdown.Args,
    rows: dict[str, shutdown.PlanRow],
    transfer_receipt: dict[str, object],
    phase_rows: set[str],
) -> None:
    custody, _moved, _destination = shutdown.transfer_custody_by_row(args, [transfer_receipt], rows)
    if set(custody) != {FIRST_TRANSFER_ROW_ID}:
        raise TaskFrontmatterError("row-06 disposition transfer custody is not exactly row 01.")
    for row_id, row in rows.items():
        if row_id in phase_rows:
            continue
        payload = shutdown.task_bytes(shutdown.plan_path(args.root, row))
        if row_id == FIRST_TRANSFER_ROW_ID:
            expected_sha256, sent_record = custody[row_id]
            text = payload.decode("utf-8")
            metadata = shutdown.require_v1_metadata(text)
            if shutdown.sha256(payload) != expected_sha256 or metadata.status != "blocked" or metadata.pending_task_items or sent_record not in text:
                raise TaskFrontmatterError("transferred row 01 drifted before row-06 disposition.")
        else:
            shutdown.validate_original_row(args.root, row, payload)


def locked_phase(
    args: Row06Args,
    rows: dict[str, shutdown.PlanRow],
) -> LockedPhase:
    execution = args.execution
    transfer_receipt, transfer_payload = exact_transfer_receipt(execution, rows)
    receipt_path, journal_path = close_state_paths(args)
    close_paths = tuple(sorted(execution.receipt_dir.glob("close-*.json")))
    journal_paths = tuple(sorted(execution.receipt_dir.glob(".close-*.journal.json")))
    if any(path != receipt_path for path in close_paths) or any(path != journal_path for path in journal_paths):
        raise TaskFrontmatterError("row-06 disposition found closure state for another row.")
    close_receipt = shutdown.read_private_json(receipt_path) if receipt_path in close_paths else None
    journal = shutdown.read_private_json(journal_path) if journal_path in journal_paths else None
    if close_receipt is not None and journal is None:
        phase = "complete"
        phase_rows = {ROW_ID}
    elif journal is not None:
        phase = "journal"
        phase_rows = {ROW_ID}
        selected = shutdown.validate_close_journal_state_locked(execution, rows, journal_path, journal[0])
        if selected != (ROW_ID,):
            raise TaskFrontmatterError("row-06 recovery journal names the wrong row.")
    elif close_receipt is None:
        phase = "pristine"
        phase_rows = set()
    else:
        raise TaskFrontmatterError("row-06 disposition closure phase is inconsistent.")
    validate_unclosed_rows(execution, rows, transfer_receipt, phase_rows)
    shutdown.validate_escrow_custody_locked(execution, rows)
    return LockedPhase(phase, transfer_receipt, transfer_payload, journal, close_receipt)


def row_binding(
    root: Path,
    row: shutdown.PlanRow,
    payload: bytes,
) -> dict[str, object]:
    _text, metadata = shutdown.validate_original_row(root, row, payload)
    return {
        "row": row.row_id,
        "task": row.task_ref,
        "sha256": shutdown.sha256(payload),
        "status": metadata.status,
        "blocked_on": metadata.blocked_on,
        "target": metadata.runat,
        "pending_items": list(metadata.pending_task_items),
        "pending_items_count": len(metadata.pending_task_items),
        "queue_sha256": shutdown.queue_sha256(metadata.pending_task_items),
    }


def build_binding(
    args: Row06Args,
    rows: dict[str, shutdown.PlanRow],
    phase: LockedPhase,
    initial_paths: tuple[Path, ...],
    snapshots: dict[Path, tuple[os.stat_result, bytes]],
) -> dict[str, object]:
    execution = args.execution
    if phase.name != "pristine":
        raise TaskFrontmatterError("a new row-06 prepared binding requires pristine closure state.")
    if execution.prepared_binding is None or execution.review_approval is None:
        raise TaskFrontmatterError("row-06 disposition lacks its reviewed base binding.")
    row = rows[ROW_ID]
    survivor = rows[SURVIVING_ROW_ID]
    task = shutdown.plan_path(execution.root, row)
    survivor_task = shutdown.plan_path(execution.root, survivor)
    todo = (execution.root / "TODO.md").resolve()
    helper, _helper_payload, _helper_state = helper_identity()
    base_binding, additions = base_prepared_binding_value(execution)
    _base_binding_value, base_binding_payload = shutdown.read_immutable_json(execution.prepared_binding)
    _base_approval, base_approval_payload = shutdown.validate_review_approval(
        execution,
        execution.prepared_binding,
        execution.prepared_binding_sha256,
        base_binding,
    )
    receipt_path, journal_path = close_state_paths(args)
    challenge = secrets.token_hex(32)
    return {
        "schema": BINDING_SCHEMA,
        "created_at": datetime.now().astimezone().isoformat(),
        "purpose": BINDING_PURPOSE,
        "root": str(execution.root),
        "base": {
            "plan": {"path": str(execution.plan), "sha256": shutdown.PLAN_SHA256},
            "execution_binding": {"path": str(execution.binding), "sha256": shutdown.EXECUTION_BINDING_SHA256},
            "prepared_binding": {
                "path": str(execution.prepared_binding),
                "sha256": execution.prepared_binding_sha256,
                "current_sha256": shutdown.sha256(base_binding_payload),
            },
            "review_approval": {
                "path": str(execution.review_approval),
                "sha256": shutdown.sha256(base_approval_payload),
            },
        },
        "base_inventory_additions": additions,
        "implementation": helper,
        "continuation": {
            "executor": base_binding["implementation"],
            "inventory_policy": CONTINUATION_POLICY,
        },
        "review_gate": review_gate(args, challenge),
        "transaction": {
            "phase": "exactly-row-01-transferred-no-closure",
            "transfer_receipt": {
                "path": str(shutdown.transfer_receipt_path(execution.receipt_dir, (FIRST_TRANSFER_ROW_ID,))),
                "sha256": shutdown.sha256(phase.transfer_payload),
                "rows": [FIRST_TRANSFER_ROW_ID],
            },
            "row_05": row_binding(execution.root, survivor, snapshots[survivor_task][1]),
            "row_06": row_binding(execution.root, row, snapshots[task][1]),
            "target": TARGET,
            "pane": "",
            "active_owners_before": [survivor.task_ref, row.task_ref],
            "active_owner_after": survivor.task_ref,
            "todo": {
                "path": str(todo),
                "sha256": shutdown.sha256(snapshots[todo][1]),
            },
            "journal": str(journal_path),
            "receipt": str(receipt_path),
        },
        "markdown_inventory": [shutdown.snapshot_manifest_entry(execution.root, path, *snapshots[path]) for path in initial_paths],
        "packet_output": str(execution.packet_output),
        "protected": {
            "human_target": "hamh:1",
            "root_target": "amh:1",
            "rows": sorted(shutdown.PROTECTED_ROWS),
        },
        "boundaries": {
            "human_contact": "forbidden",
            "human_owned_sessions": "no mutation",
            "mailbox": "no access or mutation",
            "pcodx": "unused",
            "production": "no access or mutation",
            "source1352": "preserve accepted receipt and do not resend",
        },
        "execution_rule": EXECUTION_RULE,
    }


def validate_binding_static(
    args: Row06Args,
    rows: dict[str, shutdown.PlanRow],
    binding: dict[str, object],
) -> dict[Path, dict[str, object]]:
    execution = args.execution
    base = binding.get("base")
    implementation = binding.get("implementation")
    continuation = binding.get("continuation")
    gate = binding.get("review_gate")
    transaction = binding.get("transaction")
    protected = binding.get("protected")
    boundaries = binding.get("boundaries")
    additions = binding.get("base_inventory_additions")
    if execution.prepared_binding is None or execution.review_approval is None:
        raise TaskFrontmatterError("row-06 disposition lacks its reviewed base binding.")
    if not isinstance(additions, list) or any(not isinstance(entry, dict) for entry in additions):
        raise TaskFrontmatterError("row-06 prepared inventory additions are malformed.")
    base_binding, actual_additions = base_prepared_binding_value(execution, additions)
    if actual_additions != additions:
        raise TaskFrontmatterError("row-06 prepared inventory additions do not rederive.")
    _base_binding_value, base_binding_payload = shutdown.read_immutable_json(execution.prepared_binding)
    _base_approval, base_approval_payload = shutdown.validate_review_approval(
        execution,
        execution.prepared_binding,
        execution.prepared_binding_sha256,
        base_binding,
    )
    helper, _helper_payload, _helper_state = helper_identity()
    expected_base = {
        "plan": {"path": str(execution.plan), "sha256": shutdown.PLAN_SHA256},
        "execution_binding": {"path": str(execution.binding), "sha256": shutdown.EXECUTION_BINDING_SHA256},
        "prepared_binding": {
            "path": str(execution.prepared_binding),
            "sha256": execution.prepared_binding_sha256,
            "current_sha256": shutdown.sha256(base_binding_payload),
        },
        "review_approval": {
            "path": str(execution.review_approval),
            "sha256": shutdown.sha256(base_approval_payload),
        },
    }
    receipt_path, journal_path = close_state_paths(args)
    survivor = rows[SURVIVING_ROW_ID]
    row = rows[ROW_ID]
    if (
        set(binding)
        != {
            "schema",
            "created_at",
            "purpose",
            "root",
            "base",
            "base_inventory_additions",
            "implementation",
            "continuation",
            "review_gate",
            "transaction",
            "markdown_inventory",
            "packet_output",
            "protected",
            "boundaries",
            "execution_rule",
        }
        or binding.get("schema") != BINDING_SCHEMA
        or not isinstance(binding.get("created_at"), str)
        or binding.get("purpose") != BINDING_PURPOSE
        or binding.get("root") != str(execution.root)
        or base != expected_base
        or implementation != helper
        or continuation
        != {
            "executor": base_binding["implementation"],
            "inventory_policy": CONTINUATION_POLICY,
        }
        or not isinstance(gate, dict)
        or gate != review_gate(args, str(gate.get("challenge", "")))
        or not isinstance(transaction, dict)
        or set(transaction)
        != {
            "phase",
            "transfer_receipt",
            "row_05",
            "row_06",
            "target",
            "pane",
            "active_owners_before",
            "active_owner_after",
            "todo",
            "journal",
            "receipt",
        }
        or transaction.get("phase") != "exactly-row-01-transferred-no-closure"
        or transaction.get("target") != TARGET
        or transaction.get("pane") != ""
        or transaction.get("active_owners_before") != [survivor.task_ref, row.task_ref]
        or transaction.get("active_owner_after") != survivor.task_ref
        or transaction.get("journal") != str(journal_path)
        or transaction.get("receipt") != str(receipt_path)
        or binding.get("packet_output") != str(execution.packet_output)
        or protected
        != {
            "human_target": "hamh:1",
            "root_target": "amh:1",
            "rows": sorted(shutdown.PROTECTED_ROWS),
        }
        or boundaries
        != {
            "human_contact": "forbidden",
            "human_owned_sessions": "no mutation",
            "mailbox": "no access or mutation",
            "pcodx": "unused",
            "production": "no access or mutation",
            "source1352": "preserve accepted receipt and do not resend",
        }
        or binding.get("execution_rule") != EXECUTION_RULE
    ):
        raise TaskFrontmatterError("Source-1376 row-06 prepared binding breaks its reviewed contract.")
    try:
        datetime.fromisoformat(str(binding["created_at"]))
    except ValueError as exc:
        raise TaskFrontmatterError("Source-1376 row-06 prepared timestamp is invalid.") from exc
    inventory = shutdown.prepared_binding_inventory(binding, execution.root)
    base_inventory = shutdown.prepared_binding_inventory(base_binding, execution.root)
    if not set(base_inventory).issubset(inventory):
        raise TaskFrontmatterError("row-06 prepared inventory removed a base-bound path.")
    bound_additions = [inventory[path] for path in sorted(set(inventory) - set(base_inventory))]
    if bound_additions != additions:
        raise TaskFrontmatterError("row-06 prepared full inventory does not match its explicit additions.")
    return inventory


def validate_binding_phase(
    args: Row06Args,
    rows: dict[str, shutdown.PlanRow],
    binding: dict[str, object],
    phase: LockedPhase,
    inventory: dict[Path, dict[str, object]],
) -> None:
    execution = args.execution
    transaction = binding["transaction"]
    assert isinstance(transaction, dict)
    transfer = transaction.get("transfer_receipt")
    survivor_value = transaction.get("row_05")
    row_value = transaction.get("row_06")
    todo_value = transaction.get("todo")
    if (
        transfer
        != {
            "path": str(shutdown.transfer_receipt_path(execution.receipt_dir, (FIRST_TRANSFER_ROW_ID,))),
            "sha256": shutdown.sha256(phase.transfer_payload),
            "rows": [FIRST_TRANSFER_ROW_ID],
        }
        or not isinstance(survivor_value, dict)
        or not isinstance(row_value, dict)
        or not isinstance(todo_value, dict)
    ):
        raise TaskFrontmatterError("Source-1376 row-06 prepared transaction inputs changed.")
    survivor = rows[SURVIVING_ROW_ID]
    row = rows[ROW_ID]
    survivor_path = shutdown.plan_path(execution.root, survivor)
    task = shutdown.plan_path(execution.root, row)
    survivor_payload = shutdown.task_bytes(survivor_path)
    if survivor_value != row_binding(execution.root, survivor, survivor_payload):
        raise TaskFrontmatterError("row-05 custody drifted after row-06 review.")
    if row_value.get("row") != ROW_ID or row_value.get("task") != row.task_ref or row_value.get("sha256") != row.task_sha256:
        raise TaskFrontmatterError("row-06 reviewed preimage identity changed.")
    current_paths = shutdown.markdown_paths(execution.root)
    if set(current_paths) != set(inventory):
        raise TaskFrontmatterError("row-06 reviewed Markdown inventory membership changed.")
    mutable = {task, (execution.root / "TODO.md").resolve()}
    for path in current_paths:
        if phase.name != "pristine" and path in mutable:
            continue
        state, payload = shutdown.task_snapshot(path)
        entry = shutdown.snapshot_manifest_entry(execution.root, path, state, payload)
        if entry != inventory[path]:
            raise TaskFrontmatterError(f"row-06 reviewed Markdown snapshot drifted: {entry['task']}.")
    if phase.name == "pristine":
        task_payload = shutdown.task_bytes(task)
        if row_value != row_binding(execution.root, row, task_payload):
            raise TaskFrontmatterError("row-06 reviewed task preimage drifted.")
        owners = shutdown.authoritative_active_target_task_paths(execution.root, TARGET)
        if tuple(owners) != tuple(sorted((survivor_path, task))):
            raise TaskFrontmatterError("row-06 reviewed shared-target ownership changed.")
        todo = (execution.root / "TODO.md").resolve()
        if todo_value != {"path": str(todo), "sha256": shutdown.sha256(shutdown.task_bytes(todo))}:
            raise TaskFrontmatterError("row-06 reviewed TODO preimage drifted.")
    elif phase.journal is not None:
        journal = phase.journal[0]
        tasks_before = shutdown.string_mapping(journal.get("tasks_before"), "row-06 task-before map")
        todo_before = journal.get("todo_before")
        if (
            set(tasks_before) != {row.task_ref}
            or shutdown.sha256(tasks_before[row.task_ref].encode()) != row_value.get("sha256")
            or not isinstance(todo_before, str)
            or shutdown.sha256(todo_before.encode()) != todo_value.get("sha256")
        ):
            raise TaskFrontmatterError("row-06 recovery journal lost its reviewed preimages.")
    elif phase.close_receipt is None:
        raise TaskFrontmatterError("row-06 completed phase lacks its receipt.")


def supplemental_disposition(
    args: Row06Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
) -> dict[str, object]:
    implementation = binding["implementation"]
    transaction = binding["transaction"]
    assert isinstance(implementation, dict)
    assert isinstance(transaction, dict)
    survivor = transaction["row_05"]
    assert isinstance(survivor, dict)
    return {
        "schema": DISPOSITION_SCHEMA,
        "prepared_binding": str(args.prepared_binding),
        "prepared_binding_sha256": binding_digest,
        "review_approval": str(args.review_approval),
        "review_approval_sha256": shutdown.sha256(approval_payload),
        "implementation": implementation,
        "closed_row": ROW_ID,
        "surviving_row": SURVIVING_ROW_ID,
        "surviving_task": survivor["task"],
        "surviving_sha256": survivor["sha256"],
        "surviving_queue_sha256": survivor["queue_sha256"],
        "surviving_pending_items": survivor["pending_items"],
        "shared_target": TARGET,
        "target_state": "missing",
        "required_active_owners_before": transaction["active_owners_before"],
        "required_active_owner_after": transaction["active_owner_after"],
        "reason": DISPOSITION_REASON,
    }


def validate_supplemental_receipt(receipt: dict[str, object], expected: dict[str, object]) -> None:
    if receipt.get("supplemental_disposition") != expected:
        raise TaskFrontmatterError("row-06 supplemental disposition does not rederive from its reviewed binding.")


def prepare_journal(
    args: Row06Args,
    rows: dict[str, shutdown.PlanRow],
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
) -> tuple[Path, dict[str, object], bytes]:
    execution = args.execution
    row = rows[ROW_ID]
    survivor = rows[SURVIVING_ROW_ID]
    task = shutdown.plan_path(execution.root, row)
    survivor_task = shutdown.plan_path(execution.root, survivor)
    todo = execution.root / "TODO.md"
    receipt_path, journal_path = close_state_paths(args)
    task_before, task_payload = shutdown.task_snapshot(task)
    current_text, current_metadata = shutdown.validate_original_row(execution.root, row, task_payload)
    if current_metadata.pending_task_items or shutdown.has_pending_marker(current_text):
        raise TaskFrontmatterError("row-06 is not queue-empty before historical metadata closure.")
    shutdown.ensure_manager_has_no_active_children(execution.root, task, current_metadata)
    survivor_state, survivor_payload = shutdown.task_snapshot(survivor_task)
    _survivor_text, survivor_metadata = shutdown.validate_original_row(execution.root, survivor, survivor_payload)
    if not survivor_metadata.pending_task_items:
        raise TaskFrontmatterError("row-05 does not retain its exact pending queue before row-06 closure.")
    owners = shutdown.authoritative_active_target_task_paths(execution.root, TARGET)
    if tuple(owners) != tuple(sorted((survivor_task, task))):
        raise TaskFrontmatterError("row-06 does not have the reviewed two-owner pre-close state.")
    if shutdown.exact_pane_id(TARGET):
        raise TaskFrontmatterError("row-06 historical shared target unexpectedly became live.")
    note = shutdown.close_record(
        execution,
        row,
        "missing-target",
        receipt_path,
        target=TARGET,
        protected_row="",
    )
    updated_task = shutdown.update_frontmatter_status(
        shutdown.append_comment(current_text, note),
        "done",
        "",
        execution.root,
    )
    todo_text = todo.read_text(encoding="utf-8")
    updated_todo, todo_before_sections, todo_after_sections = shutdown.prepare_todo_close(
        execution.root,
        task,
        todo_text,
        TARGET,
    )
    disposition = supplemental_disposition(args, binding, binding_digest, approval_payload)
    receipt: dict[str, object] = {
        "schema": "omo-source1376-close/v1",
        "rows": [ROW_ID],
        "plan_sha256": shutdown.PLAN_SHA256,
        "execution_binding_sha256": shutdown.EXECUTION_BINDING_SHA256,
        "prepared_binding_sha256": shutdown.prepared_binding_digest(execution),
        "authority_sha256": shutdown.AUTHORITY_SHA256,
        "mode": "missing-target",
        "task": row.task_ref,
        "task_before_sha256": shutdown.sha256(task_payload),
        "task_after_sha256": shutdown.sha256(updated_task.encode()),
        "target": TARGET,
        "pane_before": "",
        "pane_after": "",
        "session_id": "",
        "mail": "suppressed",
        "note": note,
        "todo_before_sections": list(todo_before_sections),
        "todo_after_sections": list(todo_after_sections),
        "supplemental_disposition": disposition,
    }
    journal: dict[str, object] = {
        "schema": "omo-source1376-close-journal/v1",
        "phase": "bookkeeping",
        "rows": [ROW_ID],
        "target": TARGET,
        "receipt_path": str(receipt_path),
        "tasks_before": {row.task_ref: current_text},
        "tasks_after": {row.task_ref: updated_task},
        "todo_before": todo_text,
        "todo_after": updated_todo,
        "protected_sha256": {survivor.task_ref: shutdown.sha256(survivor_payload)},
        "preserved_pane": "",
        "receipt": receipt,
    }
    shutdown.validate_close_bookkeeping_derivation(
        execution,
        rows,
        (row,),
        journal,
        receipt,
        {row.task_ref: current_text},
        {row.task_ref: updated_task},
    )
    shutdown.validate_close_todo_evidence(execution.root, (row,), receipt, todo_text, updated_todo)
    validate_supplemental_receipt(receipt, disposition)
    written = shutdown.write_private_json(journal_path, journal, final=False)
    loaded = shutdown.read_private_json(journal_path, required=True)
    assert loaded is not None
    if loaded != (journal, written):
        raise TaskFrontmatterError("row-06 close journal changed after durable publication.")
    loaded_receipt = loaded[0].get("receipt")
    if not isinstance(loaded_receipt, dict):
        raise TaskFrontmatterError("row-06 durable journal lost its receipt.")
    validate_supplemental_receipt(loaded_receipt, disposition)
    if (
        not shutdown.same_file_state(task_before, task.stat())
        or shutdown.task_bytes(task) != task_payload
        or not shutdown.same_file_state(survivor_state, survivor_task.stat())
        or shutdown.task_bytes(survivor_task) != survivor_payload
    ):
        raise TaskFrontmatterError("row-05 or row-06 changed while its reviewed close journal was published.")
    return journal_path, journal, written


def finish_and_verify(
    args: Row06Args,
    rows: dict[str, shutdown.PlanRow],
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    journal_path: Path,
    journal: dict[str, object],
    journal_payload: bytes,
) -> Path:
    execution = args.execution
    expected = supplemental_disposition(args, binding, binding_digest, approval_payload)
    receipt_value = journal.get("receipt")
    if not isinstance(receipt_value, dict):
        raise TaskFrontmatterError("row-06 recovery journal lacks its receipt.")
    validate_supplemental_receipt(receipt_value, expected)
    completed = shutdown.finish_close_bookkeeping_locked(
        execution,
        rows,
        journal_path,
        journal,
        journal_payload,
    )
    if completed != receipt_value:
        raise TaskFrontmatterError("row-06 committed receipt changed from its reviewed journal.")
    receipt_path, _journal_path = close_state_paths(args)
    loaded = shutdown.read_private_json(receipt_path, required=True)
    assert loaded is not None
    if loaded[0] != completed:
        raise TaskFrontmatterError("row-06 immutable receipt changed after commit.")
    validate_supplemental_receipt(loaded[0], expected)
    shutdown.validate_close_receipt(execution, rows, (ROW_ID,), loaded[0])
    survivor = rows[SURVIVING_ROW_ID]
    survivor_path = shutdown.plan_path(execution.root, survivor)
    transaction = binding["transaction"]
    assert isinstance(transaction, dict)
    bound_row = transaction["row_05"]
    assert isinstance(bound_row, dict)
    survivor_payload = shutdown.task_bytes(survivor_path)
    if shutdown.sha256(survivor_payload) != bound_row.get("sha256"):
        raise TaskFrontmatterError("row-05 bytes changed during row-06 closure.")
    owners = shutdown.authoritative_active_target_task_paths(execution.root, TARGET)
    if owners != (survivor_path,) or shutdown.exact_pane_id(TARGET):
        raise TaskFrontmatterError("row-06 closure did not leave exactly row 05 as the missing target's active owner.")
    if shutdown.path_entry_exists(journal_path):
        raise TaskFrontmatterError("row-06 journal remained after its atomic close commit.")
    return receipt_path


def execute_locked(
    args: Row06Args,
    rows: dict[str, shutdown.PlanRow],
    initial_paths: tuple[Path, ...],
) -> Path:
    execution = args.execution
    shutdown.validate_operation_bindings_locked(execution, rows)
    if shutdown.markdown_paths(execution.root) != initial_paths:
        raise TaskFrontmatterError("row-06 root inventory changed under the complete lock set.")
    phase = locked_phase(args, rows)
    if shutdown.exact_pane_id(TARGET):
        raise TaskFrontmatterError("row-06 historical shared target unexpectedly became live.")
    if args.reviewed_handoff and not shutdown.path_entry_exists(args.prepared_binding):
        if args.prepared_binding_sha256:
            raise TaskFrontmatterError("new row-06 reviewed handoff cannot name a preexisting binding digest.")
        if shutdown.path_entry_exists(args.review_approval) or phase.name != "pristine":
            raise TaskFrontmatterError("new row-06 reviewed handoff requires unused approval and closure outputs.")
        snapshots = {path: shutdown.task_snapshot(path) for path in initial_paths}
        binding = build_binding(args, rows, phase, initial_paths, snapshots)
        binding_payload = write_immutable_binding(args.prepared_binding, binding)
        binding_digest = shutdown.sha256(binding_payload)
    else:
        if shutdown.SHA256_RE.fullmatch(args.prepared_binding_sha256) is None:
            raise TaskFrontmatterError("row-06 handoff recovery requires the exact published prepared-binding digest.")
        binding, binding_payload = shutdown.read_immutable_json(args.prepared_binding)
        binding_digest = shutdown.sha256(binding_payload)
        if binding_digest != args.prepared_binding_sha256:
            raise TaskFrontmatterError("row-06 prepared binding does not match its independently reviewed digest.")
    inventory = validate_binding_static(args, rows, binding)
    validate_binding_phase(args, rows, binding, phase, inventory)
    if shutdown.path_entry_exists(args.review_approval):
        _approval, approval_payload = validate_review_approval(args, binding, binding_digest)
    elif args.reviewed_handoff and phase.name == "pristine":
        _approval, approval_payload = wait_for_review_approval(args, binding, binding_digest)
    else:
        raise TaskFrontmatterError("row-06 recovery lacks its immutable reviewer approval.")
    shutdown.validate_operation_bindings_locked(execution, rows)
    phase = locked_phase(args, rows)
    validate_binding_phase(args, rows, binding, phase, inventory)
    if phase.name == "complete":
        assert phase.close_receipt is not None
        expected = supplemental_disposition(args, binding, binding_digest, approval_payload)
        validate_supplemental_receipt(phase.close_receipt[0], expected)
        shutdown.validate_close_receipt(execution, rows, (ROW_ID,), phase.close_receipt[0])
        survivor_path = shutdown.plan_path(execution.root, rows[SURVIVING_ROW_ID])
        if shutdown.authoritative_active_target_task_paths(execution.root, TARGET) != (survivor_path,) or shutdown.exact_pane_id(TARGET):
            raise TaskFrontmatterError("completed row-06 recovery does not leave exactly row 05 active.")
        return close_state_paths(args)[0]
    if phase.journal is None:
        journal_path, journal, journal_payload = prepare_journal(
            args,
            rows,
            binding,
            binding_digest,
            approval_payload,
        )
    else:
        journal_path = close_state_paths(args)[1]
        journal, journal_payload = phase.journal
        expected = supplemental_disposition(args, binding, binding_digest, approval_payload)
        receipt = journal.get("receipt")
        if not isinstance(receipt, dict):
            raise TaskFrontmatterError("row-06 recovery journal receipt is malformed.")
        validate_supplemental_receipt(receipt, expected)
    return finish_and_verify(
        args,
        rows,
        binding,
        binding_digest,
        approval_payload,
        journal_path,
        journal,
        journal_payload,
    )


def apply_with_inventory_extension(args: Row06Args) -> Path:
    execution = args.execution
    if execution.prepare_binding or execution.reviewed_handoff or execution.prepared_binding is None or execution.review_approval is None:
        raise TaskFrontmatterError("row-06 disposition requires the already reviewed Source-1376 execution binding.")
    rows = shutdown.effective_execution_rows(execution)
    row = rows.get(ROW_ID)
    survivor = rows.get(SURVIVING_ROW_ID)
    if row is None or survivor is None or row.runat != TARGET or survivor.runat != TARGET or row.n_items != 0 or survivor.n_items == 0:
        raise TaskFrontmatterError("row-06 historical shared-target plan identity changed.")
    shutdown.validate_initial_state(execution, rows)
    receipt_path, journal_path = close_state_paths(args)
    helper_path = Path(__file__).resolve()
    with shutdown.root_membership_lock(execution.root), shutdown.task_target_lock(execution.root, TARGET):
        initial_paths = shutdown.markdown_paths(execution.root)
        with ExitStack() as locks:
            for locked_path in sorted(
                {
                    *initial_paths,
                    *shutdown.closure_custody_paths(execution, rows),
                    *execution.receipt_dir.glob("close-*.json"),
                    *execution.receipt_dir.glob(".close-*.journal.json"),
                    shutdown.plan_path(execution.root, row),
                    shutdown.plan_path(execution.root, survivor),
                    execution.root / "TODO.md",
                    receipt_path,
                    journal_path,
                    execution.receipt_dir,
                    execution.packet_output,
                    helper_path,
                    args.prepared_binding,
                    args.review_approval,
                }
            ):
                locks.enter_context(shutdown.task_file_lock(locked_path))
            return execute_locked(args, rows, initial_paths)


def apply(args: Row06Args) -> Path:
    with prepared_binding_extension_scope(args.execution):
        return apply_with_inventory_extension(args)


def continue_source1376(args: Row06Args) -> None:
    binding, payload = shutdown.read_immutable_json(args.prepared_binding)
    binding_digest = shutdown.sha256(payload)
    if args.prepared_binding_sha256 and binding_digest != args.prepared_binding_sha256:
        raise TaskFrontmatterError("row-06 continuation binding digest changed.")
    validate_review_approval(args, binding, binding_digest)
    additions = binding.get("base_inventory_additions")
    if not isinstance(additions, list) or any(not isinstance(entry, dict) for entry in additions):
        raise TaskFrontmatterError("row-06 continuation inventory additions are malformed.")
    with prepared_binding_extension_scope(args.execution, additions):
        rows = shutdown.effective_execution_rows(args.execution)
        validate_binding_static(args, rows, binding)
        shutdown.apply(args.execution)


def run(args: Row06Args) -> int:
    try:
        receipt = apply(args)
        if args.continue_execution:
            continue_source1376(args)
    except (OSError, TaskFrontmatterError, RuntimeError, ValueError) as exc:
        print(f"omo_source1376_row06_prepare.py: {exc}", file=sys.stderr)
        return 2
    print(f"committed Source-1376 row-06 close receipt: {receipt}", flush=True)
    return 0


def parse_args(argv: list[str]) -> Row06Args:
    supplemental = argparse.ArgumentParser(add_help=False)
    _ = supplemental.add_argument("--row06-prepared-binding", type=Path, required=True)
    _ = supplemental.add_argument("--row06-prepared-binding-sha256", default="")
    _ = supplemental.add_argument("--row06-review-approval-output", type=Path, required=True)
    _ = supplemental.add_argument("--row06-reviewed-handoff", action="store_true")
    _ = supplemental.add_argument("--row06-continue-execution", action="store_true")
    parsed, remaining = supplemental.parse_known_args(argv)
    execution = shutdown.parse_args(remaining)
    binding = parsed.row06_prepared_binding
    approval = parsed.row06_review_approval_output
    assert isinstance(binding, Path)
    assert isinstance(approval, Path)
    binding = binding.resolve()
    approval = approval.resolve()
    colliding = {
        execution.plan,
        execution.binding,
        execution.authority,
        execution.receipt_dir,
        execution.packet_output,
        execution.prepared_binding,
        execution.review_approval,
    }
    if (
        binding.suffix != ".json"
        or approval.suffix != ".json"
        or binding == approval
        or binding in colliding
        or approval in colliding
        or binding.parent == execution.root
        or execution.root in binding.parents
        or approval.parent == execution.root
        or execution.root in approval.parents
        or not binding.parent.is_dir()
        or not approval.parent.is_dir()
        or (parsed.row06_prepared_binding_sha256 and shutdown.SHA256_RE.fullmatch(parsed.row06_prepared_binding_sha256) is None)
        or (not parsed.row06_reviewed_handoff and not parsed.row06_prepared_binding_sha256)
    ):
        supplemental.error("row-06 binding and approval must be distinct external JSON paths; a fresh handoff takes no digest and any resume takes one exact digest")
    return Row06Args(
        execution,
        binding,
        str(parsed.row06_prepared_binding_sha256),
        approval,
        bool(parsed.row06_reviewed_handoff),
        bool(parsed.row06_continue_execution),
    )


def main(argv: list[str] | None = None) -> int:
    return run(parse_args(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
