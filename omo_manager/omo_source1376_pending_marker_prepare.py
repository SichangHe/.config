#!/usr/bin/env python3
"""Consume reviewed report-only Source-1376 markers and continue shutdown."""

from __future__ import annotations

import argparse
import base64
import binascii
import copy
import json
import os
import secrets
import stat
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import cast

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from omo_manager import omo_source1376_row06_prepare as row06
from omo_manager import omo_source1376_shared_stage_prepare as shared
from omo_manager import omo_source1376_shutdown as shutdown
from omo_manager.omo_agent_status import TaskFrontmatterError
from omo_manager.omo_task_edit import clear_pending_marker
from omo_manager.omo_task_edit import pending_block_is_human_origin
from omo_manager.omo_task_edit import pending_block_lines


BINDING_SCHEMA = "omo-source1376-pending-marker-prepared-binding/v1"
APPROVAL_SCHEMA = "omo-source1376-pending-marker-review-approval/v1"
JOURNAL_SCHEMA = "omo-source1376-pending-marker-journal/v1"
RECEIPT_SCHEMA = "omo-source1376-pending-marker-disposition/v1"
ENVELOPE_SCHEMA = "omo-source1376-supplemental-custody/v1"
REVIEW_SCOPE = (
    "one root-wide Source-1376 supplement binding the exact current canonical continuation of the historical inventory additions, full "
    "custody records for every current addition, and two report-only pending-marker dispositions, each committed immediately before its "
    "standard queue transfer, with row 09 sharing the frozen review lock acquisition"
)
# 🧑 “tell those agents to document anything worth keeping long-term, move out their pending task items, then close them all”
PURPOSE = (
    "Preserve every unrelated post-base Markdown member at its exact current bytes without rewriting the historical binding, including "
    "its full text, queue, blocker, and ownership metadata. Preserve four exact agent-origin report payloads and pointers while consuming "
    "only their routing markers, because every actionable blocker is already represented in the source's exact pending_task_items queue; "
    "then bind each deterministic postimage to the unchanged Source-1376 executor immediately before that row's standard transfer."
)
EXECUTION_RULE = (
    "Publish and approve this exact current receipt prefix, canonical historical-to-current inventory continuation and custody records, "
    "root-wide Markdown snapshot, report evidence, and deterministic row-09/24 postimages while all task locks remain held; durably "
    "journal and commit row 09's postimage plus standard transfer before releasing that acquisition. Process row 24 only immediately "
    "before its scheduled transfer under an equivalent root-wide lock set. Every later operation must revalidate this signed binding, "
    "approval, current continuation, per-row disposition receipt, and the active row-06 inventory-extension hook."
)
BOUNDARIES = {
    "human_contact": "forbidden",
    "human_owned_sessions": "no mutation",
    "mailbox": "no access or mutation",
    "pcodx": "unused",
    "production": "no access or mutation",
    "source1352": "preserve accepted receipt and do not resend",
}
INITIAL_TRANSFER_PREFIX = (("01",), ("02",), ("03",), ("04",), ("05",), ("07",))
INITIAL_CLOSE_ROWS = ("06", "39")
MARKER_ROWS = ("09", "24")
INVENTORY_CONTINUATION_TASK = "mem1290_prereq.md"
INVENTORY_CONTINUATION_RULE = (
    "Preserve every member of the exact canonical current post-base Markdown set in place and outside Source-1376 lifecycle mutation. "
    "The prior row-06/shared bindings remain historical evidence; this signed supplement retains their exact singleton manifest while "
    "binding every current member's full bytes, size, digest, queue, blocker, and ownership metadata without replacing a stale digest."
)


@dataclass(frozen=True)
class Marker:
    line: int
    pointer: str
    report_path: Path
    report_sha256: str
    covered_row_id: str
    covered_queue_indices: tuple[int, ...]
    retained_summary: str


@dataclass(frozen=True)
class MarkerRow:
    row_id: str
    markers: tuple[Marker, ...]


REPORT_ROOT = Path("/tmp/omo-agent-messages-30033")
MARKER_SPECS = (
    MarkerRow(
        "09",
        (
            Marker(
                31,
                "(from agent agent_managers:40 /tmp/omo-agent-messages-30033/agent_in-progress_4e05698f6cab92a2f452f9d7485b28cdb6a6b3560d3d468b27fed71a344f964b.md)",
                REPORT_ROOT / "agent_in-progress_4e05698f6cab92a2f452f9d7485b28cdb6a6b3560d3d468b27fed71a344f964b.md",
                "ccb3a2b1c401caf43fbb0abe0907b31d2640c1f43da9fa2ab7912a4104c56a96",
                "19",
                (1, 2),
                "four preserved AMH records retain their lifecycle, evaluator-close, and explicit-release blockers without relaunch or mutation",
            ),
            Marker(
                34,
                "(from agent agent_managers:44 /tmp/omo-agent-messages-30033/agent_blocked_8605e95ff10939df19bbdd5bd4b46f3d38a1858b89ed057eb734376bab14da03.md)",
                REPORT_ROOT / "agent_blocked_8605e95ff10939df19bbdd5bd4b46f3d38a1858b89ed057eb734376bab14da03.md",
                "66c64c6686899474a1ca0d25e7c69ad8fabcf19d4c09182903bad46ba9374402",
                "23",
                (1, 2),
                "the claimed watcher issue was absent on a fresh lookup while the four underlying authority and lifecycle blockers remained",
            ),
            Marker(
                37,
                "(from agent agent_managers:51 /tmp/omo-agent-messages-30033/agent_blocked_e9ee25e16554f96a4de5682641689266439771baeed1bc0f6ee1f35d2e214963.md)",
                REPORT_ROOT / "agent_blocked_e9ee25e16554f96a4de5682641689266439771baeed1bc0f6ee1f35d2e214963.md",
                "ab823cc8433b68a2d8b59c963be7938a5e6ea859d77386e4e889e62b9a2cd62f",
                "30",
                (1,),
                "both Source-1200 records remain blocked on immutable handoff, evaluator-first integration, and explicit program-owner release",
            ),
        ),
    ),
    MarkerRow(
        "24",
        (
            Marker(
                23,
                "(from agent agent_managers:46 /tmp/omo-agent-messages-30033/agent_blocked_d48146c1eae1ab3f1db57fd553aa34f7a03185f66cff4e07076b57e2dfe7bbe6.md)",
                REPORT_ROOT / "agent_blocked_d48146c1eae1ab3f1db57fd553aa34f7a03185f66cff4e07076b57e2dfe7bbe6.md",
                "8938ac61f3ad50d21568300778ca7bd2a210f232e8391e980e72310ebbaff8a9",
                "25",
                (1,),
                "the evaluator is parked and unspent pending an immutable handoff and explicit release, with no candidate or repository inspected",
            ),
        ),
    ),
)
SPEC_BY_ROW = {spec.row_id: spec for spec in MARKER_SPECS}


@dataclass(frozen=True)
class Args:
    shared: shared.Args
    prepared_binding: Path
    prepared_binding_sha256: str
    review_approval: Path
    reviewed_handoff: bool
    envelope_output: Path


@dataclass(frozen=True)
class InventoryContinuation:
    historical: list[dict[str, object]]
    current: list[dict[str, object]]


Transfer = Callable[..., dict[str, object]]


def validate_inventory_continuation(value: InventoryContinuation) -> None:
    if len(value.historical) != 1 or not value.current:
        raise TaskFrontmatterError("Source-1376 inventory continuation must retain its historical member and bind a current set.")
    keys = {"task", "sha256", "mode", "size"}
    manifests = (("historical", value.historical), ("current", value.current))
    for label, entries in manifests:
        tasks: list[str] = []
        for entry in entries:
            task = entry.get("task")
            candidate = Path(task) if isinstance(task, str) else Path()
            if (
                set(entry) != keys
                or not isinstance(task, str)
                or not task
                or candidate.is_absolute()
                or candidate.suffix != ".md"
                or candidate.as_posix() != task
                or any(part in {".", ".."} for part in candidate.parts)
                or entry.get("mode") != "0644"
                or shutdown.SHA256_RE.fullmatch(str(entry.get("sha256", ""))) is None
                or type(entry.get("size")) is not int
                or cast(int, entry["size"]) < 0
            ):
                raise TaskFrontmatterError(f"Source-1376 {label} inventory continuation manifest is malformed.")
            tasks.append(task)
        if tasks != sorted(tasks) or len(tasks) != len(set(tasks)):
            raise TaskFrontmatterError(f"Source-1376 {label} inventory continuation manifest is not canonical.")
    historical_task = value.historical[0].get("task")
    if historical_task != INVENTORY_CONTINUATION_TASK or historical_task not in {entry.get("task") for entry in value.current}:
        raise TaskFrontmatterError("Source-1376 current inventory continuation removes or substitutes its historical member.")
    if value.historical == value.current:
        raise TaskFrontmatterError("Source-1376 inventory continuation does not record a current change.")


def inventory_custody_record(manifest: dict[str, object], payload: bytes) -> dict[str, object]:
    if manifest.get("sha256") != shutdown.sha256(payload) or manifest.get("size") != len(payload):
        raise TaskFrontmatterError("Source-1376 current inventory custody bytes do not match their manifest.")
    text = payload.decode("utf-8")
    metadata = shutdown.require_v1_metadata(text)
    return {
        **manifest,
        "full_text": text,
        "status": metadata.status,
        "blocked_on": metadata.blocked_on,
        "target": metadata.runat,
        "manager_target": metadata.managerat,
        "is_manager": metadata.is_manager,
        "pending_items": list(metadata.pending_task_items),
        "pending_items_count": len(metadata.pending_task_items),
        "queue_sha256": shutdown.queue_sha256(metadata.pending_task_items),
        "semantic_disposition": "Preserve this unrelated live task in place without queue, lifecycle, ownership, or byte mutation.",
    }


def current_inventory_custody_records(
    execution: shutdown.Args,
    continuation: InventoryContinuation,
    snapshots: dict[Path, tuple[os.stat_result, bytes]],
) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for manifest in continuation.current:
        path = (execution.root / str(manifest["task"])).resolve()
        snapshot = snapshots.get(path)
        if snapshot is None or shutdown.snapshot_manifest_entry(execution.root, path, *snapshot) != manifest:
            raise TaskFrontmatterError("Source-1376 current inventory custody snapshot changed.")
        records.append(inventory_custody_record(manifest, snapshot[1]))
    return records


def validate_inventory_custody_records(value: object, continuation: InventoryContinuation) -> None:
    if not isinstance(value, list) or len(value) != len(continuation.current) or any(not isinstance(record, dict) for record in value):
        raise TaskFrontmatterError("Source-1376 current inventory custody records are malformed.")
    for manifest, record in zip(continuation.current, value, strict=True):
        assert isinstance(record, dict)
        full_text = record.get("full_text")
        if not isinstance(full_text, str) or record != inventory_custody_record(manifest, full_text.encode("utf-8")):
            raise TaskFrontmatterError("Source-1376 current inventory custody record changed.")


def current_inventory_continuation(args: Args) -> InventoryContinuation:
    row06_binding, row06_payload = shutdown.read_immutable_json(args.shared.row06_binding)
    if shutdown.sha256(row06_payload) != args.shared.row06_binding_sha256:
        raise TaskFrontmatterError("Source-1376 row-06 binding changed before inventory continuation.")
    historical = row06_binding.get("base_inventory_additions")
    if not isinstance(historical, list) or any(not isinstance(entry, dict) for entry in historical):
        raise TaskFrontmatterError("Source-1376 row-06 historical inventory additions are malformed.")
    _base, current = row06.base_prepared_binding_value(args.shared.execution)
    continuation = InventoryContinuation(copy.deepcopy(historical), copy.deepcopy(current))
    validate_inventory_continuation(continuation)
    return continuation


@contextmanager
def inventory_continuation_scope(args: Args, continuation: InventoryContinuation) -> Iterator[None]:
    if threading.current_thread() is not threading.main_thread() or threading.active_count() != 1:
        raise TaskFrontmatterError("Source-1376 inventory continuation requires one single-threaded main execution.")
    validate_inventory_continuation(continuation)
    original = row06.base_prepared_binding_value
    owner_thread = threading.get_ident()

    def continued(
        candidate: shutdown.Args,
        expected_additions: list[dict[str, object]] | None = None,
    ) -> tuple[dict[str, object], list[dict[str, object]]]:
        if threading.get_ident() != owner_thread or candidate is not args.shared.execution:
            raise TaskFrontmatterError("Source-1376 inventory continuation escaped its exact execution context.")
        base, live = original(candidate)
        validate_inventory_continuation(InventoryContinuation(continuation.historical, live))
        if live != continuation.current:
            raise TaskFrontmatterError("Source-1376 current inventory continuation changed.")
        if expected_additions is None:
            return base, live
        if expected_additions != continuation.historical:
            raise TaskFrontmatterError("Source-1376 historical inventory continuation changed.")
        return base, copy.deepcopy(continuation.historical)

    row06.base_prepared_binding_value = continued
    try:
        yield
    finally:
        replaced = row06.base_prepared_binding_value is not continued
        row06.base_prepared_binding_value = original
        if replaced:
            raise TaskFrontmatterError("Source-1376 inventory continuation hook changed during execution.")


def marker_comment(row_id: str, marker: Marker) -> str:
    indices = ",".join(str(value) for value in marker.covered_queue_indices)
    return (
        f"Source-1376 report-only marker row={row_id} report-sha256={marker.report_sha256}: {marker.retained_summary}; "
        f"actionable custody was already recorded in plan row {marker.covered_row_id} pending_task_items indices {indices} and transfers intact to {shutdown.DESTINATION_REF}"
    )


def marker_postimage(text: str, spec: MarkerRow) -> tuple[str, list[dict[str, object]]]:
    metadata = shutdown.require_v1_metadata(text)
    records: list[dict[str, object]] = []
    lines = text.splitlines()
    for marker in spec.markers:
        if marker.line < 1 or marker.line >= len(lines) or lines[marker.line - 1].strip() != "(pending)" or lines[marker.line].strip() != marker.pointer:
            raise TaskFrontmatterError(f"Source-1376 row {spec.row_id} marker line {marker.line} changed.")
        block = pending_block_lines(text, marker.line)
        if pending_block_is_human_origin(block) or block[0].strip() != "(pending)" or block[1].strip() != marker.pointer:
            raise TaskFrontmatterError(f"Source-1376 row {spec.row_id} marker is not the exact agent-origin report block.")
        records.append(
            {
                "line": marker.line,
                "pointer": marker.pointer,
                "block": block,
                "block_sha256": shutdown.sha256(("\n".join(block) + "\n").encode()),
                "report_path": str(marker.report_path),
                "report_sha256": marker.report_sha256,
                "covered_row": marker.covered_row_id,
                "covered_queue_indices": list(marker.covered_queue_indices),
                "retained_summary": marker.retained_summary,
                "clear_kind": "report-only",
                "clear_comment": marker_comment(spec.row_id, marker),
            }
        )
    updated = text
    for marker in sorted(spec.markers, key=lambda value: value.line, reverse=True):
        updated, changed = clear_pending_marker(updated, marker.line, marker_comment(spec.row_id, marker), "report-only")
        if not changed:
            raise TaskFrontmatterError(f"Source-1376 row {spec.row_id} marker unexpectedly was already consumed.")
    updated_metadata = shutdown.require_v1_metadata(updated)
    if (
        shutdown.has_pending_marker(updated)
        or updated_metadata.status != metadata.status
        or updated_metadata.blocked_on != metadata.blocked_on
        or updated_metadata.runat != metadata.runat
        or updated_metadata.managerat != metadata.managerat
        or updated_metadata.is_manager is not metadata.is_manager
        or updated_metadata.pending_task_items != metadata.pending_task_items
        or any(marker.pointer not in updated for marker in spec.markers)
    ):
        raise TaskFrontmatterError(f"Source-1376 row {spec.row_id} marker disposition changed lifecycle, queue, or evidence semantics.")
    return updated, records


def report_anchor(marker: Marker, task_ref: str, producer_task_ref: str) -> dict[str, object]:
    payload, state = shutdown.stable_owned_read(
        marker.report_path,
        modes=frozenset({0o600}),
        label=f"Source-1376 report evidence {marker.report_path.name}",
    )
    if shutdown.sha256(payload) != marker.report_sha256:
        raise TaskFrontmatterError(f"Source-1376 report evidence changed: {marker.report_path.name}")
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TaskFrontmatterError("Source-1376 report evidence is not UTF-8.") from exc
    transfer_lines = [line for line in text.splitlines() if line.startswith("[omo-transfer: ") and line.endswith("]")]
    message_parts = text.split("message:\n", 1)
    if len(transfer_lines) != 1 or len(message_parts) != 2:
        raise TaskFrontmatterError("Source-1376 report evidence lacks its exact transfer or message boundary.")
    try:
        transfer = json.loads(transfer_lines[0][len("[omo-transfer: ") : -1])
    except json.JSONDecodeError as exc:
        raise TaskFrontmatterError("Source-1376 report transfer evidence is malformed.") from exc
    queue_item = transfer.get("queue_item") if isinstance(transfer, dict) else None
    authority = transfer.get("authority") if isinstance(transfer, dict) else None
    current_receiver = str((shutdown.WORK_LOG_ROOT / task_ref).resolve())
    historical_receiver = str((shutdown.WORK_LOG_ROOT / Path(task_ref).name).resolve())
    current_producer = str((shutdown.WORK_LOG_ROOT / producer_task_ref).resolve())
    historical_producer = str((shutdown.WORK_LOG_ROOT / Path(producer_task_ref).name).resolve())
    receiver = transfer.get("receiver") if isinstance(transfer, dict) else None
    producer = authority.get("source_task") if isinstance(authority, dict) else None
    if (
        not isinstance(queue_item, dict)
        or not isinstance(authority, dict)
        or authority.get("kind") != "agent-originated"
        or receiver not in {current_receiver, historical_receiver}
        or producer not in {current_producer, historical_producer}
        or queue_item.get("manager") != receiver
        or queue_item.get("pointer") != marker.pointer
    ):
        raise TaskFrontmatterError("Source-1376 report evidence is not the exact agent-origin routing receipt.")
    return {
        "path": str(marker.report_path),
        "mode": "0600",
        "size": len(payload),
        "sha256": marker.report_sha256,
        "payload": text,
        "message": message_parts[1],
        "routing_receiver": receiver,
        "routing_producer": producer,
        "device": state.st_dev,
        "inode": state.st_ino,
    }


def helper_identity() -> tuple[dict[str, object], bytes, os.stat_result]:
    path = Path(__file__).resolve()
    payload, state = shutdown.stable_owned_read(path, modes=frozenset({0o755}), label="Source-1376 pending-marker helper")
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


def review_gate(args: Args, challenge: str) -> dict[str, object]:
    if shutdown.SHA256_RE.fullmatch(challenge) is None:
        raise TaskFrontmatterError("Source-1376 pending-marker review challenge is invalid.")
    return {
        "schema": APPROVAL_SCHEMA,
        "reviewer": shutdown.REVIEWER_IDENTITY,
        "signature_algorithm": "Ed25519",
        "public_key_sha256": shutdown.REVIEWER_PUBLIC_KEY_SHA256,
        "challenge": challenge,
        "approval_output": str(args.review_approval),
        "scope": REVIEW_SCOPE,
    }


def approval_unsigned(args: Args, binding: dict[str, object], binding_digest: str) -> dict[str, object]:
    implementation = binding.get("implementation")
    gate = binding.get("review_gate")
    if (
        shutdown.SHA256_RE.fullmatch(binding_digest) is None
        or not isinstance(implementation, dict)
        or shutdown.SHA256_RE.fullmatch(str(implementation.get("sha256", ""))) is None
        or not isinstance(gate, dict)
        or gate != review_gate(args, str(gate.get("challenge", "")))
    ):
        raise TaskFrontmatterError("Source-1376 pending-marker review gate is malformed.")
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


def validate_review_approval(args: Args, binding: dict[str, object], binding_digest: str) -> tuple[dict[str, object], bytes]:
    loaded = shutdown.read_private_json(args.review_approval, required=True)
    assert loaded is not None
    receipt, payload = loaded
    unsigned = approval_unsigned(args, binding, binding_digest)
    signature_value = receipt.get("signature")
    if set(receipt) != {*unsigned, "signature"} or any(receipt.get(key) != value for key, value in unsigned.items()) or not isinstance(signature_value, str):
        raise TaskFrontmatterError("Source-1376 pending-marker approval does not match its exact binding.")
    try:
        signature = base64.b64decode(signature_value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise TaskFrontmatterError("Source-1376 pending-marker signature encoding is invalid.") from exc
    shutdown.verify_review_signature(shutdown.canonical_json(unsigned), signature)
    return receipt, payload


def wait_for_review_approval(args: Args, binding: dict[str, object], binding_digest: str) -> tuple[dict[str, object], bytes]:
    unsigned = approval_unsigned(args, binding, binding_digest)
    signed_payload = shutdown.canonical_json(unsigned)
    print(f"pending-marker prepared binding ready under locks: {args.prepared_binding}", flush=True)
    print(f"pending-marker prepared binding sha256: {binding_digest}", flush=True)
    print(f"pending-marker review approval unsigned payload base64: {base64.b64encode(signed_payload).decode('ascii')}", flush=True)
    print("awaiting reviewer Ed25519 signature on stdin: SIGNATURE <base64>", flush=True)
    line = sys.stdin.readline()
    prefix = "SIGNATURE "
    if not line.startswith(prefix) or not line.endswith("\n"):
        raise TaskFrontmatterError("Source-1376 pending-marker locked handoff did not receive a reviewer signature.")
    signature_value = line[len(prefix) : -1]
    try:
        signature = base64.b64decode(signature_value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise TaskFrontmatterError("Source-1376 pending-marker review signature encoding is invalid.") from exc
    shutdown.verify_review_signature(signed_payload, signature)
    expected = {**unsigned, "signature": signature_value}
    payload = shutdown.write_private_json(args.review_approval, expected, final=True)
    receipt, checked_payload = validate_review_approval(args, binding, binding_digest)
    if receipt != expected or checked_payload != payload:
        raise TaskFrontmatterError("Source-1376 pending-marker approval changed after publication.")
    return receipt, payload


def write_immutable(path: Path, document: dict[str, object], label: str) -> bytes:
    payload = shutdown.write_private_json(path, document, final=True)
    os.chmod(path, 0o444)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    checked, checked_payload = shutdown.read_immutable_json(path)
    if checked != document or checked_payload != payload:
        raise TaskFrontmatterError(f"Source-1376 {label} changed after publication.")
    return payload


def immutable_anchor(path: Path, expected_mode: int, label: str) -> tuple[dict[str, object], bytes]:
    payload, state = shutdown.stable_owned_read(path, modes=frozenset({expected_mode}), label=label)
    return (
        {
            "path": str(path),
            "mode": f"{expected_mode:04o}",
            "size": len(payload),
            "sha256": shutdown.sha256(payload),
            "device": state.st_dev,
            "inode": state.st_ino,
        },
        payload,
    )


def shared_anchors(args: Args) -> dict[str, object]:
    values: dict[str, object] = {}
    candidates = (
        ("base_prepared_binding", args.shared.execution.prepared_binding, 0o444),
        ("base_review_approval", args.shared.execution.review_approval, 0o400),
        ("row06_binding", args.shared.row06_binding, 0o444),
        ("row06_review_approval", args.shared.row06_approval, 0o400),
        ("shared_binding", args.shared.prepared_binding, 0o444),
        ("shared_review_approval", args.shared.review_approval, 0o400),
        ("row06_receipt", shutdown.close_receipt_path(args.shared.execution.receipt_dir, ("06",)), 0o400),
        ("row39_receipt", shutdown.close_receipt_path(args.shared.execution.receipt_dir, ("39",)), 0o400),
    )
    for name, path, mode in candidates:
        if path is None:
            raise TaskFrontmatterError(f"Source-1376 pending-marker base anchor is missing: {name}")
        anchor, _payload = immutable_anchor(path, mode, f"Source-1376 pending-marker {name}")
        values[name] = anchor
    return values


def completed_transfer_groups(execution: shutdown.Args, rows: dict[str, shutdown.PlanRow]) -> tuple[tuple[str, ...], ...]:
    result: list[tuple[str, ...]] = []
    for receipt in shutdown.validated_transfer_receipts(execution, rows):
        values = receipt.get("rows")
        if not isinstance(values, list) or any(not isinstance(row_id, str) for row_id in values):
            raise TaskFrontmatterError("Source-1376 pending-marker receipt prefix is malformed.")
        result.append(tuple(values))
    return tuple(result)


def receipt_anchor(path: Path) -> dict[str, object]:
    anchor, _payload = immutable_anchor(path, 0o400, f"Source-1376 prior receipt {path.name}")
    return anchor


def initial_receipt_manifest(execution: shutdown.Args, rows: dict[str, shutdown.PlanRow]) -> list[dict[str, object]]:
    groups = completed_transfer_groups(execution, rows)
    if groups != INITIAL_TRANSFER_PREFIX:
        raise TaskFrontmatterError("Source-1376 pending-marker handoff requires the exact reviewed transfer prefix through row 07.")
    expected_close = {shutdown.close_receipt_path(execution.receipt_dir, (row_id,)) for row_id in INITIAL_CLOSE_ROWS}
    actual_close = set(execution.receipt_dir.glob("close-*.json"))
    if actual_close != expected_close or tuple(execution.receipt_dir.glob(".close-*.journal.json")):
        raise TaskFrontmatterError("Source-1376 pending-marker handoff requires exactly row-06/39 closure receipts and no close journal.")
    if shutdown.path_entry_exists(execution.root / shutdown.TRANSFER_JOURNAL) or shutdown.path_entry_exists(execution.packet_output):
        raise TaskFrontmatterError("Source-1376 pending-marker handoff found unexpected transfer recovery or final packet state.")
    paths = [shutdown.transfer_receipt_path(execution.receipt_dir, group) for group in groups]
    paths.extend(sorted(expected_close))
    return [receipt_anchor(path) for path in paths]


def disposition_value(
    execution: shutdown.Args,
    base_rows: dict[str, shutdown.PlanRow],
    planned_rows: dict[str, shutdown.PlanRow],
    spec: MarkerRow,
) -> dict[str, object]:
    row = base_rows[spec.row_id]
    task = shutdown.plan_path(execution.root, row)
    state, payload = shutdown.task_snapshot(task)
    before_text, metadata = shutdown.validate_original_row(execution.root, row, payload)
    marker_after, records = marker_postimage(before_text, spec)
    reports: list[dict[str, object]] = []
    for marker, record in zip(spec.markers, records, strict=True):
        covered_row = base_rows[marker.covered_row_id]
        covered_path = shutdown.plan_path(execution.root, covered_row)
        covered_payload = shutdown.task_bytes(covered_path)
        _covered_text, covered_metadata = shutdown.validate_original_row(execution.root, covered_row, covered_payload)
        covered_items: list[str] = []
        for index in marker.covered_queue_indices:
            if index < 1 or index > len(covered_metadata.pending_task_items):
                raise TaskFrontmatterError(f"Source-1376 row {spec.row_id} report coverage escapes row {marker.covered_row_id}'s exact queue.")
            covered_items.append(covered_metadata.pending_task_items[index - 1])
        record.update(
            {
                "covered_task": covered_row.task_ref,
                "covered_task_sha256": covered_row.task_sha256,
                "covered_queue_sha256": covered_row.queue_sha256,
                "covered_pending_items": covered_items,
            }
        )
        reports.append(report_anchor(marker, row.task_ref, covered_row.task_ref))
    if [record["report_sha256"] for record in records] != [report["sha256"] for report in reports]:
        raise TaskFrontmatterError(f"Source-1376 row {spec.row_id} report anchors do not match its marker blocks.")
    return {
        "row": spec.row_id,
        "task": row.task_ref,
        "planned_sha256": planned_rows[spec.row_id].task_sha256,
        "prior_effective_sha256": row.task_sha256,
        "before_sha256": shutdown.sha256(payload),
        "before_mode": f"{stat.S_IMODE(state.st_mode):04o}",
        "before_size": len(payload),
        "marker_after_sha256": shutdown.sha256(marker_after.encode()),
        "marker_after_size": len(marker_after.encode()),
        "before_text": before_text,
        "marker_after_text": marker_after,
        "status": metadata.status,
        "blocked_on": metadata.blocked_on,
        "target": metadata.runat,
        "manager_target": metadata.managerat,
        "is_manager": metadata.is_manager,
        "pending_items": list(metadata.pending_task_items),
        "pending_items_count": len(metadata.pending_task_items),
        "queue_sha256": shutdown.queue_sha256(metadata.pending_task_items),
        "markers": records,
        "reports": reports,
        "semantic_disposition": (
            "Each exact block is an agent-origin status report whose actionable work is already present at the bound queue indices. "
            "The marker alone is consumed as report-only; its source pointer, full report payload, long-term summary, exact queue, order, "
            "blockers, and evidence are preserved. No Human acknowledgment or mail is authorized."
        ),
    }


def build_binding(
    args: Args,
    rows: dict[str, shutdown.PlanRow],
    markdown: tuple[Path, ...],
    snapshots: dict[Path, tuple[os.stat_result, bytes]],
    shared_binding_digest: str,
    shared_approval_payload: bytes,
    continuation: InventoryContinuation,
) -> dict[str, object]:
    execution = args.shared.execution
    helper, _payload, _state = helper_identity()
    planned_rows = shutdown.load_plan(execution.plan)
    challenge = secrets.token_hex(32)
    return {
        "schema": BINDING_SCHEMA,
        "created_at": datetime.now().astimezone().isoformat(),
        "purpose": PURPOSE,
        "root": str(execution.root),
        "base": {
            "plan": {"path": str(execution.plan), "sha256": shutdown.PLAN_SHA256},
            "execution_binding": {"path": str(execution.binding), "sha256": shutdown.EXECUTION_BINDING_SHA256},
            "base_prepared_binding": {"path": str(execution.prepared_binding), "sha256": execution.prepared_binding_sha256},
            "row06_binding": {"path": str(args.shared.row06_binding), "sha256": args.shared.row06_binding_sha256},
            "shared_binding": {"path": str(args.shared.prepared_binding), "sha256": shared_binding_digest},
            "shared_review_approval_sha256": shutdown.sha256(shared_approval_payload),
        },
        "prior_artifacts": shared_anchors(args),
        "prior_receipts": initial_receipt_manifest(execution, rows),
        "base_inventory_additions": continuation.historical,
        "current_inventory_additions": continuation.current,
        "current_inventory_custody_records": current_inventory_custody_records(execution, continuation, snapshots),
        "inventory_continuation_rule": INVENTORY_CONTINUATION_RULE,
        "implementation": helper,
        "review_gate": review_gate(args, challenge),
        "initial_markdown_inventory": [shutdown.snapshot_manifest_entry(execution.root, path, *snapshots[path]) for path in markdown],
        "dispositions": [disposition_value(execution, rows, planned_rows, spec) for spec in MARKER_SPECS],
        "first_marker_transfer_row": "09",
        "receipt_directory": str(execution.receipt_dir),
        "packet_output": str(execution.packet_output),
        "envelope_output": str(args.envelope_output),
        "protected": {
            "human_target": "hamh:1",
            "root_target": "amh:1",
            "rows": sorted(shutdown.PROTECTED_ROWS),
        },
        "boundaries": BOUNDARIES,
        "execution_rule": EXECUTION_RULE,
    }


def disposition_map(binding: dict[str, object]) -> dict[str, dict[str, object]]:
    values = binding.get("dispositions")
    if not isinstance(values, list) or any(not isinstance(value, dict) for value in values):
        raise TaskFrontmatterError("Source-1376 pending-marker disposition manifest is malformed.")
    result = {str(value.get("row", "")): value for value in values}
    if set(result) != set(MARKER_ROWS) or len(result) != len(values):
        raise TaskFrontmatterError("Source-1376 pending-marker disposition rows changed.")
    return result


def validate_embedded_report(marker: Marker, value: object, task_ref: str, producer_task_ref: str) -> None:
    if not isinstance(value, dict):
        raise TaskFrontmatterError("Source-1376 embedded report evidence is malformed.")
    payload = value.get("payload")
    message = value.get("message")
    receiver = value.get("routing_receiver")
    producer = value.get("routing_producer")
    if (
        set(value) != {"path", "mode", "size", "sha256", "payload", "message", "routing_receiver", "routing_producer", "device", "inode"}
        or value.get("path") != str(marker.report_path)
        or value.get("mode") != "0600"
        or value.get("sha256") != marker.report_sha256
        or not isinstance(payload, str)
        or not isinstance(message, str)
        or value.get("size") != len(payload.encode())
        or shutdown.sha256(payload.encode()) != marker.report_sha256
        or payload.split("message:\n", 1) != [payload.removesuffix(f"message:\n{message}"), message]
        or marker.pointer not in payload
        or not isinstance(receiver, str)
        or receiver
        not in {
            str((shutdown.WORK_LOG_ROOT / task_ref).resolve()),
            str((shutdown.WORK_LOG_ROOT / Path(task_ref).name).resolve()),
        }
        or receiver not in payload
        or not isinstance(producer, str)
        or producer
        not in {
            str((shutdown.WORK_LOG_ROOT / producer_task_ref).resolve()),
            str((shutdown.WORK_LOG_ROOT / Path(producer_task_ref).name).resolve()),
        }
        or producer not in payload
        or not isinstance(value.get("device"), int)
        or not isinstance(value.get("inode"), int)
    ):
        raise TaskFrontmatterError("Source-1376 embedded report evidence does not retain its reviewed payload.")


def prepared_pending_items(execution: shutdown.Args) -> dict[str, tuple[str, ...]]:
    if execution.prepared_binding is None:
        raise TaskFrontmatterError("Source-1376 pending-marker execution lacks its base prepared binding.")
    value, payload = shutdown.read_immutable_json(execution.prepared_binding)
    if shutdown.sha256(payload) != execution.prepared_binding_sha256:
        raise TaskFrontmatterError("Source-1376 pending-marker base prepared binding digest changed.")
    rows = value.get("rows")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise TaskFrontmatterError("Source-1376 pending-marker base prepared row manifest is malformed.")
    result: dict[str, tuple[str, ...]] = {}
    for row in rows:
        assert isinstance(row, dict)
        row_id = row.get("row")
        items = row.get("pending_items")
        if not isinstance(row_id, str) or row_id in result or not isinstance(items, list) or any(not isinstance(item, str) for item in items):
            raise TaskFrontmatterError("Source-1376 pending-marker base prepared queues are malformed.")
        result[row_id] = tuple(items)
    return result


def validate_disposition_static(
    execution: shutdown.Args,
    base_rows: dict[str, shutdown.PlanRow],
    planned_rows: dict[str, shutdown.PlanRow],
    spec: MarkerRow,
    value: dict[str, object],
) -> None:
    row = base_rows[spec.row_id]
    before_text = value.get("before_text")
    marker_after_text = value.get("marker_after_text")
    if not isinstance(before_text, str) or not isinstance(marker_after_text, str):
        raise TaskFrontmatterError(f"Source-1376 row {spec.row_id} disposition text is malformed.")
    metadata = shutdown.require_v1_metadata(before_text)
    expected_after, records = marker_postimage(before_text, spec)
    prepared_items = prepared_pending_items(execution)
    for marker, record in zip(spec.markers, records, strict=True):
        covered_row = base_rows[marker.covered_row_id]
        queue = prepared_items.get(marker.covered_row_id)
        if queue is None or len(queue) != covered_row.n_items or shutdown.queue_sha256(queue) != covered_row.queue_sha256:
            raise TaskFrontmatterError(f"Source-1376 row {spec.row_id} report coverage queue changed.")
        covered_items: list[str] = []
        for index in marker.covered_queue_indices:
            if index < 1 or index > len(queue):
                raise TaskFrontmatterError(f"Source-1376 row {spec.row_id} report coverage escapes row {marker.covered_row_id}.")
            covered_items.append(queue[index - 1])
        record.update(
            {
                "covered_task": covered_row.task_ref,
                "covered_task_sha256": covered_row.task_sha256,
                "covered_queue_sha256": covered_row.queue_sha256,
                "covered_pending_items": covered_items,
            }
        )
    reports = value.get("reports")
    if not isinstance(reports, list) or len(reports) != len(spec.markers):
        raise TaskFrontmatterError(f"Source-1376 row {spec.row_id} report list is malformed.")
    for marker, report in zip(spec.markers, reports, strict=True):
        validate_embedded_report(marker, report, row.task_ref, base_rows[marker.covered_row_id].task_ref)
    expected_keys = {
        "row",
        "task",
        "planned_sha256",
        "prior_effective_sha256",
        "before_sha256",
        "before_mode",
        "before_size",
        "marker_after_sha256",
        "marker_after_size",
        "before_text",
        "marker_after_text",
        "status",
        "blocked_on",
        "target",
        "manager_target",
        "is_manager",
        "pending_items",
        "pending_items_count",
        "queue_sha256",
        "markers",
        "reports",
        "semantic_disposition",
    }
    if (
        set(value) != expected_keys
        or value.get("row") != spec.row_id
        or value.get("task") != row.task_ref
        or value.get("planned_sha256") != planned_rows[spec.row_id].task_sha256
        or value.get("prior_effective_sha256") != row.task_sha256
        or value.get("before_sha256") != row.task_sha256
        or value.get("before_mode") != "0644"
        or value.get("before_size") != len(before_text.encode())
        or shutdown.sha256(before_text.encode()) != row.task_sha256
        or value.get("marker_after_text") != expected_after
        or value.get("marker_after_sha256") != shutdown.sha256(expected_after.encode())
        or value.get("marker_after_size") != len(expected_after.encode())
        or value.get("status") != metadata.status
        or value.get("blocked_on") != metadata.blocked_on
        or value.get("target") != metadata.runat
        or value.get("manager_target") != metadata.managerat
        or value.get("is_manager") is not metadata.is_manager
        or value.get("pending_items") != list(metadata.pending_task_items)
        or value.get("pending_items_count") != row.n_items
        or value.get("queue_sha256") != row.queue_sha256
        or value.get("markers") != records
        or [record["report_sha256"] for record in records] != [report.get("sha256") for report in reports if isinstance(report, dict)]
        or value.get("semantic_disposition")
        != (
            "Each exact block is an agent-origin status report whose actionable work is already present at the bound queue indices. "
            "The marker alone is consumed as report-only; its source pointer, full report payload, long-term summary, exact queue, order, "
            "blockers, and evidence are preserved. No Human acknowledgment or mail is authorized."
        )
    ):
        raise TaskFrontmatterError(f"Source-1376 row {spec.row_id} disposition breaks its reviewed semantics.")


def validate_anchor_manifest(expected: object, actual: list[dict[str, object]], label: str) -> None:
    if expected != actual:
        raise TaskFrontmatterError(f"Source-1376 pending-marker {label} changed.")


def validate_binding_static(
    args: Args,
    binding: dict[str, object],
    base_rows: dict[str, shutdown.PlanRow],
    continuation: InventoryContinuation,
) -> list[dict[str, object]]:
    execution = args.shared.execution
    helper, _payload, _state = helper_identity()
    planned_rows = shutdown.load_plan(execution.plan)
    gate = binding.get("review_gate")
    base = binding.get("base")
    protected = binding.get("protected")
    expected_base: dict[str, object] = {
        "plan": {"path": str(execution.plan), "sha256": shutdown.PLAN_SHA256},
        "execution_binding": {"path": str(execution.binding), "sha256": shutdown.EXECUTION_BINDING_SHA256},
        "base_prepared_binding": {"path": str(execution.prepared_binding), "sha256": execution.prepared_binding_sha256},
        "row06_binding": {"path": str(args.shared.row06_binding), "sha256": args.shared.row06_binding_sha256},
        "shared_binding": {"path": str(args.shared.prepared_binding), "sha256": args.shared.prepared_binding_sha256},
    }
    loaded_shared, shared_digest, shared_approval_payload, _inventory, additions = shared.load_binding(
        args.shared,
        base_rows,
        args.shared.prepared_binding_sha256,
    )
    _ = loaded_shared
    validate_inventory_continuation(continuation)
    expected_base["shared_review_approval_sha256"] = shutdown.sha256(shared_approval_payload)
    if shared_digest != args.shared.prepared_binding_sha256:
        raise TaskFrontmatterError("Source-1376 pending-marker shared binding digest changed.")
    if (
        set(binding)
        != {
            "schema",
            "created_at",
            "purpose",
            "root",
            "base",
            "prior_artifacts",
            "prior_receipts",
            "base_inventory_additions",
            "current_inventory_additions",
            "current_inventory_custody_records",
            "inventory_continuation_rule",
            "implementation",
            "review_gate",
            "initial_markdown_inventory",
            "dispositions",
            "first_marker_transfer_row",
            "receipt_directory",
            "packet_output",
            "envelope_output",
            "protected",
            "boundaries",
            "execution_rule",
        }
        or binding.get("schema") != BINDING_SCHEMA
        or not isinstance(binding.get("created_at"), str)
        or binding.get("purpose") != PURPOSE
        or binding.get("root") != str(execution.root)
        or base != expected_base
        or binding.get("prior_artifacts") != shared_anchors(args)
        or additions != continuation.historical
        or binding.get("base_inventory_additions") != continuation.historical
        or binding.get("current_inventory_additions") != continuation.current
        or binding.get("inventory_continuation_rule") != INVENTORY_CONTINUATION_RULE
        or binding.get("implementation") != helper
        or not isinstance(gate, dict)
        or gate != review_gate(args, str(gate.get("challenge", "")))
        or binding.get("first_marker_transfer_row") != "09"
        or binding.get("receipt_directory") != str(execution.receipt_dir)
        or binding.get("packet_output") != str(execution.packet_output)
        or binding.get("envelope_output") != str(args.envelope_output)
        or protected != {"human_target": "hamh:1", "root_target": "amh:1", "rows": sorted(shutdown.PROTECTED_ROWS)}
        or binding.get("boundaries") != BOUNDARIES
        or binding.get("execution_rule") != EXECUTION_RULE
    ):
        raise TaskFrontmatterError("Source-1376 pending-marker binding breaks its reviewed contract.")
    try:
        datetime.fromisoformat(str(binding["created_at"]))
    except ValueError as exc:
        raise TaskFrontmatterError("Source-1376 pending-marker timestamp is invalid.") from exc
    initial_inventory = shutdown.prepared_binding_inventory(
        {"markdown_inventory": binding.get("initial_markdown_inventory")},
        execution.root,
    )
    for entry in continuation.current:
        continuation_path = (execution.root / str(entry["task"])).resolve()
        if initial_inventory.get(continuation_path) != entry:
            raise TaskFrontmatterError("Source-1376 pending-marker initial inventory does not bind every current continuation member.")
    validate_inventory_custody_records(binding.get("current_inventory_custody_records"), continuation)
    values = disposition_map(binding)
    for spec in MARKER_SPECS:
        validate_disposition_static(execution, base_rows, planned_rows, spec, values[spec.row_id])
    prior_receipts = binding.get("prior_receipts")
    if not isinstance(prior_receipts, list) or any(not isinstance(value, dict) for value in prior_receipts):
        raise TaskFrontmatterError("Source-1376 pending-marker prior receipt manifest is malformed.")
    current_initial_paths = [shutdown.transfer_receipt_path(execution.receipt_dir, group) for group in INITIAL_TRANSFER_PREFIX]
    current_initial_paths.extend(sorted(shutdown.close_receipt_path(execution.receipt_dir, (row_id,)) for row_id in INITIAL_CLOSE_ROWS))
    validate_anchor_manifest(prior_receipts, [receipt_anchor(path) for path in current_initial_paths], "prior receipt anchors")
    return additions


def load_binding(
    args: Args,
    base_rows: dict[str, shutdown.PlanRow],
    continuation: InventoryContinuation,
    expected_digest: str = "",
) -> tuple[dict[str, object], str, bytes, list[dict[str, object]]]:
    binding, payload = shutdown.read_immutable_json(args.prepared_binding)
    digest = shutdown.sha256(payload)
    required = expected_digest or args.prepared_binding_sha256
    if shutdown.SHA256_RE.fullmatch(required) is None or digest != required:
        raise TaskFrontmatterError("Source-1376 pending-marker binding digest changed.")
    additions = validate_binding_static(args, binding, base_rows, continuation)
    _approval, approval_payload = validate_review_approval(args, binding, digest)
    return binding, digest, approval_payload, additions


def marker_journal_path(execution: shutdown.Args, row_id: str) -> Path:
    return execution.receipt_dir / f".marker-{row_id}.journal.json"


def marker_receipt_path(execution: shutdown.Args, row_id: str) -> Path:
    return execution.receipt_dir / f"marker-{row_id}.json"


def marker_standard_receipt_path(execution: shutdown.Args, row_id: str) -> Path:
    return shutdown.transfer_receipt_path(execution.receipt_dir, (row_id,))


def marker_artifact_rows(
    args: Args,
    binding_digest: str,
    approval_payload: bytes,
) -> frozenset[str]:
    execution = args.shared.execution
    active: set[str] = set()
    approval_digest = shutdown.sha256(approval_payload)
    for row_id in MARKER_ROWS:
        journal = shutdown.read_private_json(marker_journal_path(execution, row_id))
        receipt = shutdown.read_private_json(marker_receipt_path(execution, row_id))
        standard = shutdown.read_private_json(marker_standard_receipt_path(execution, row_id))
        if journal is not None:
            if (
                journal[0].get("schema") != JOURNAL_SCHEMA
                or journal[0].get("row") != row_id
                or journal[0].get("prepared_binding_sha256") != binding_digest
                or journal[0].get("review_approval_sha256") != approval_digest
            ):
                raise TaskFrontmatterError(f"Source-1376 row {row_id} marker journal is not bound to the reviewed supplement.")
            active.add(row_id)
        if receipt is not None:
            if (
                receipt[0].get("schema") != RECEIPT_SCHEMA
                or receipt[0].get("row") != row_id
                or receipt[0].get("prepared_binding_sha256") != binding_digest
                or receipt[0].get("review_approval_sha256") != approval_digest
            ):
                raise TaskFrontmatterError(f"Source-1376 row {row_id} marker receipt is not bound to the reviewed supplement.")
            active.add(row_id)
        if standard is not None and journal is None and receipt is None:
            raise TaskFrontmatterError(f"Source-1376 row {row_id} standard transfer lacks its signed marker disposition chain.")
        if receipt is not None and standard is None:
            raise TaskFrontmatterError(f"Source-1376 row {row_id} marker receipt lacks its standard transfer receipt.")
    return frozenset(active)


def recompute_prepared_drifts(value: dict[str, object]) -> None:
    row_values = value.get("rows")
    destination = value.get("destination")
    if not isinstance(row_values, list) or not isinstance(destination, dict):
        raise TaskFrontmatterError("Source-1376 pending-marker base prepared binding is malformed.")
    drifts: list[dict[str, object]] = []
    for entry in row_values:
        if not isinstance(entry, dict):
            raise TaskFrontmatterError("Source-1376 pending-marker base prepared row is malformed.")
        if entry.get("drifted_after_prior_binding") is True:
            drifts.append(
                {
                    "kind": "row",
                    "row": str(entry["row"]),
                    "task": str(entry["task"]),
                    "planned_sha256": str(entry["planned_sha256"]),
                    "prior_bound_sha256": str(entry["prior_bound_sha256"]),
                    "current_sha256": str(entry["current_sha256"]),
                    "disposition": str(entry["disposition"]),
                }
            )
    if destination.get("drifted_after_prior_binding") is True:
        drifts.append(
            {
                "kind": "destination",
                "task": shutdown.DESTINATION_REF,
                "prior_bound_sha256": str(destination["prior_bound_sha256"]),
                "current_sha256": str(destination["current_sha256"]),
                "disposition": str(destination["disposition"]),
            }
        )
    value["drifts"] = drifts


def overlay_prepared_binding(
    execution: shutdown.Args,
    base_value: dict[str, object],
    binding: dict[str, object],
    active_rows: frozenset[str],
) -> dict[str, object]:
    if not active_rows.issubset(MARKER_ROWS):
        raise TaskFrontmatterError("Source-1376 pending-marker overlay contains an unknown row.")
    value = copy.deepcopy(base_value)
    rows = value.get("rows")
    inventory = value.get("markdown_inventory")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows) or not isinstance(inventory, list) or any(not isinstance(entry, dict) for entry in inventory):
        raise TaskFrontmatterError("Source-1376 pending-marker base prepared manifest is malformed.")
    dispositions = disposition_map(binding)
    row_map = {str(row.get("row", "")): row for row in rows if isinstance(row, dict)}
    inventory_map = {str(entry.get("task", "")): entry for entry in inventory if isinstance(entry, dict)}
    if len(row_map) != len(rows) or len(inventory_map) != len(inventory):
        raise TaskFrontmatterError("Source-1376 pending-marker base prepared manifest is duplicated.")
    for row_id in active_rows:
        disposition = dispositions[row_id]
        row = row_map.get(row_id)
        task_ref = str(disposition["task"])
        inventory_entry = inventory_map.get(task_ref)
        if row is None or inventory_entry is None or row.get("current_sha256") != disposition.get("before_sha256"):
            raise TaskFrontmatterError(f"Source-1376 row {row_id} overlay does not start at its reviewed preimage.")
        row["current_sha256"] = disposition["marker_after_sha256"]
        row["drifted_after_prior_binding"] = row["current_sha256"] != row["prior_bound_sha256"]
        row["size"] = disposition["marker_after_size"]
        row["disposition"] = (
            f"Signed Source-1376 report-only marker disposition row {row_id}; preserve exact queue, pointers, embedded report payloads, summaries, and blockers through standard transfer and closure."
        )
        inventory_entry["sha256"] = disposition["marker_after_sha256"]
        inventory_entry["size"] = disposition["marker_after_size"]
    recompute_prepared_drifts(value)
    prior = shutdown.load_execution_rows(execution.plan, execution.binding)
    effective = shutdown.prepared_binding_rows(value, prior)
    for row_id, row in effective.items():
        expected = dispositions[row_id]["marker_after_sha256"] if row_id in active_rows else shutdown.prepared_binding_rows(base_value, prior)[row_id].task_sha256
        if row.task_sha256 != expected:
            raise TaskFrontmatterError(f"Source-1376 row {row_id} overlay changed an unreviewed digest.")
    return value


def validate_marker_receipt(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    rows: dict[str, shutdown.PlanRow],
    row_id: str,
    value: dict[str, object],
) -> dict[str, object]:
    execution = args.shared.execution
    disposition = disposition_map(binding)[row_id]
    standard_path = marker_standard_receipt_path(execution, row_id)
    loaded = shutdown.read_private_json(standard_path, required=True)
    assert loaded is not None
    standard, standard_payload = loaded
    receipt_rows, _moving = shutdown.validate_transfer_receipt_against_plan(standard, rows, execution)
    sources = standard.get("sources")
    if receipt_rows != (row_id,) or not isinstance(sources, list) or len(sources) != 1 or not isinstance(sources[0], dict):
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker receipt has an invalid standard transfer.")
    source = cast(dict[str, object], sources[0])
    expected = {
        "schema": RECEIPT_SCHEMA,
        "row": row_id,
        "task": disposition["task"],
        "plan_sha256": shutdown.PLAN_SHA256,
        "execution_binding_sha256": shutdown.EXECUTION_BINDING_SHA256,
        "base_prepared_binding_sha256": execution.prepared_binding_sha256,
        "prepared_binding": str(args.prepared_binding),
        "prepared_binding_sha256": binding_digest,
        "review_approval": str(args.review_approval),
        "review_approval_sha256": shutdown.sha256(approval_payload),
        "implementation": binding["implementation"],
        "before_sha256": disposition["before_sha256"],
        "marker_after_sha256": disposition["marker_after_sha256"],
        "queue_sha256": disposition["queue_sha256"],
        "markers": disposition["markers"],
        "semantic_disposition": disposition["semantic_disposition"],
        "standard_transfer_receipt": str(standard_path),
        "standard_transfer_receipt_sha256": shutdown.sha256(standard_payload),
        "standard_transfer_source_after_sha256": source.get("after_sha256"),
        "destination_before_sha256": standard.get("destination_before_sha256"),
        "destination_after_sha256": standard.get("destination_after_sha256"),
        "marker_journal": value.get("marker_journal"),
        "marker_journal_sha256": value.get("marker_journal_sha256"),
        "human_ack": "suppressed",
        "report_pointers_preserved": True,
    }
    if set(value) != set(expected) or any(value.get(key) != expected_value for key, expected_value in expected.items() if key not in {"marker_journal", "marker_journal_sha256"}):
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker receipt breaks its signed custody chain.")
    embedded_journal = value.get("marker_journal")
    journal_sha = value.get("marker_journal_sha256")
    if (
        not isinstance(embedded_journal, dict)
        or not isinstance(journal_sha, str)
        or shutdown.SHA256_RE.fullmatch(journal_sha) is None
        or shutdown.sha256(shutdown.canonical_json(embedded_journal)) != journal_sha
        or embedded_journal.get("schema") != JOURNAL_SCHEMA
        or embedded_journal.get("row") != row_id
        or embedded_journal.get("task") != disposition["task"]
        or embedded_journal.get("prepared_binding_sha256") != binding_digest
        or embedded_journal.get("review_approval_sha256") != shutdown.sha256(approval_payload)
        or embedded_journal.get("task_before") != disposition["before_text"]
        or embedded_journal.get("task_marker_after") != disposition["marker_after_text"]
        or embedded_journal.get("expected_destination_sha256") != standard.get("destination_before_sha256")
        or embedded_journal.get("standard_transfer_receipt") != str(standard_path)
        or embedded_journal.get("marker_receipt") != str(marker_receipt_path(execution, row_id))
        or embedded_journal.get("human_ack") != "suppressed"
        or embedded_journal.get("report_pointers_preserved") is not True
    ):
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker receipt lacks its journal digest.")
    return standard


def validate_marker_chain(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    rows: dict[str, shutdown.PlanRow],
) -> None:
    execution = args.shared.execution
    active = marker_artifact_rows(args, binding_digest, approval_payload)
    for row_id in MARKER_ROWS:
        receipt = shutdown.read_private_json(marker_receipt_path(execution, row_id))
        if receipt is not None:
            _ = validate_marker_receipt(args, binding, binding_digest, approval_payload, rows, row_id, receipt[0])
        elif row_id in active:
            journal = shutdown.read_private_json(marker_journal_path(execution, row_id), required=True)
            assert journal is not None
            validate_marker_journal(args, binding, binding_digest, approval_payload, rows, row_id, journal[0], journal[1])


@contextmanager
def prepared_binding_overlay_scope(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    continuation: InventoryContinuation,
) -> Iterator[None]:
    execution = args.shared.execution
    if threading.current_thread() is not threading.main_thread() or threading.active_count() != 1:
        raise TaskFrontmatterError("Source-1376 pending-marker overlay requires one single-threaded main execution.")
    delegate = shutdown.prepared_binding_value
    owner_thread = threading.get_ident()

    def overlaid(candidate: shutdown.Args) -> dict[str, object] | None:
        if threading.get_ident() != owner_thread or candidate is not execution:
            raise TaskFrontmatterError("Source-1376 pending-marker overlay escaped its exact execution context.")
        base_value = delegate(candidate)
        if base_value is None:
            raise TaskFrontmatterError("Source-1376 pending-marker overlay lost its base prepared binding.")
        base_rows = shutdown.prepared_binding_rows(base_value, shutdown.load_execution_rows(candidate.plan, candidate.binding))
        checked_binding, checked_digest, checked_approval, _additions = load_binding(args, base_rows, continuation, binding_digest)
        if checked_binding != binding or checked_digest != binding_digest or checked_approval != approval_payload:
            raise TaskFrontmatterError("Source-1376 pending-marker live authority changed.")
        active = marker_artifact_rows(args, binding_digest, approval_payload)
        value = overlay_prepared_binding(candidate, base_value, binding, active)
        rows = shutdown.prepared_binding_rows(value, shutdown.load_execution_rows(candidate.plan, candidate.binding))
        validate_marker_chain(args, binding, binding_digest, approval_payload, rows)
        return value

    shutdown.prepared_binding_value = overlaid
    try:
        yield
    finally:
        replaced = shutdown.prepared_binding_value is not overlaid
        shutdown.prepared_binding_value = delegate
        if replaced:
            raise TaskFrontmatterError("Source-1376 pending-marker overlay hook changed during execution.")


def marker_journal_value(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    row_id: str,
    expected_destination_sha256: str,
    markdown: tuple[Path, ...],
) -> dict[str, object]:
    execution = args.shared.execution
    disposition = disposition_map(binding)[row_id]
    task = (execution.root / str(disposition["task"])).resolve()
    destination = (execution.root / shutdown.DESTINATION_REF).resolve()
    payloads = {path: shutdown.task_bytes(path) for path in markdown}
    if task not in payloads or destination not in payloads:
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker transaction lost source or destination membership.")
    return {
        "schema": JOURNAL_SCHEMA,
        "row": row_id,
        "task": disposition["task"],
        "plan_sha256": shutdown.PLAN_SHA256,
        "execution_binding_sha256": shutdown.EXECUTION_BINDING_SHA256,
        "base_prepared_binding_sha256": execution.prepared_binding_sha256,
        "prepared_binding": str(args.prepared_binding),
        "prepared_binding_sha256": binding_digest,
        "review_approval": str(args.review_approval),
        "review_approval_sha256": shutdown.sha256(approval_payload),
        "implementation": binding["implementation"],
        "task_before": disposition["before_text"],
        "task_marker_after": disposition["marker_after_text"],
        "expected_destination_sha256": expected_destination_sha256,
        "markdown_paths": [str(path) for path in markdown],
        "unchanged_sha256": {shutdown.relative_task_ref(execution.root, path): shutdown.sha256(payload) for path, payload in payloads.items() if path not in {task, destination}},
        "standard_transfer_receipt": str(marker_standard_receipt_path(execution, row_id)),
        "marker_receipt": str(marker_receipt_path(execution, row_id)),
        "human_ack": "suppressed",
        "report_pointers_preserved": True,
    }


def root_transfer_journal_for_row(execution: shutdown.Args, row_id: str) -> tuple[dict[str, object], bytes] | None:
    loaded = shutdown.read_private_json(execution.root / shutdown.TRANSFER_JOURNAL)
    if loaded is None:
        return None
    if loaded[0].get("rows") != [row_id]:
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker recovery found another active transfer journal.")
    return loaded


def validate_marker_journal(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    rows: dict[str, shutdown.PlanRow],
    row_id: str,
    value: dict[str, object],
    payload: bytes,
) -> None:
    execution = args.shared.execution
    disposition = disposition_map(binding)[row_id]
    expected_keys = {
        "schema",
        "row",
        "task",
        "plan_sha256",
        "execution_binding_sha256",
        "base_prepared_binding_sha256",
        "prepared_binding",
        "prepared_binding_sha256",
        "review_approval",
        "review_approval_sha256",
        "implementation",
        "task_before",
        "task_marker_after",
        "expected_destination_sha256",
        "markdown_paths",
        "unchanged_sha256",
        "standard_transfer_receipt",
        "marker_receipt",
        "human_ack",
        "report_pointers_preserved",
    }
    markdown_values = value.get("markdown_paths")
    unchanged = value.get("unchanged_sha256")
    expected_destination = value.get("expected_destination_sha256")
    if (
        set(value) != expected_keys
        or value.get("schema") != JOURNAL_SCHEMA
        or value.get("row") != row_id
        or value.get("task") != disposition["task"]
        or value.get("plan_sha256") != shutdown.PLAN_SHA256
        or value.get("execution_binding_sha256") != shutdown.EXECUTION_BINDING_SHA256
        or value.get("base_prepared_binding_sha256") != execution.prepared_binding_sha256
        or value.get("prepared_binding") != str(args.prepared_binding)
        or value.get("prepared_binding_sha256") != binding_digest
        or value.get("review_approval") != str(args.review_approval)
        or value.get("review_approval_sha256") != shutdown.sha256(approval_payload)
        or value.get("implementation") != binding["implementation"]
        or value.get("task_before") != disposition["before_text"]
        or value.get("task_marker_after") != disposition["marker_after_text"]
        or not isinstance(expected_destination, str)
        or shutdown.SHA256_RE.fullmatch(expected_destination) is None
        or not isinstance(markdown_values, list)
        or any(not isinstance(path, str) for path in markdown_values)
        or not isinstance(unchanged, dict)
        or any(not isinstance(key, str) or not isinstance(digest, str) for key, digest in unchanged.items())
        or value.get("standard_transfer_receipt") != str(marker_standard_receipt_path(execution, row_id))
        or value.get("marker_receipt") != str(marker_receipt_path(execution, row_id))
        or value.get("human_ack") != "suppressed"
        or value.get("report_pointers_preserved") is not True
        or shutdown.canonical_json(value) != payload
    ):
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker journal breaks its signed transaction.")
    markdown = shutdown.markdown_paths(execution.root)
    if {str(path) for path in markdown} != set(markdown_values):
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker journal Markdown membership changed.")
    task = (execution.root / str(disposition["task"])).resolve()
    destination = (execution.root / shutdown.DESTINATION_REF).resolve()
    expected_unchanged = {shutdown.relative_task_ref(execution.root, path): shutdown.sha256(shutdown.task_bytes(path)) for path in markdown if path not in {task, destination}}
    if unchanged != expected_unchanged:
        raise TaskFrontmatterError(f"Source-1376 row {row_id} unrelated Markdown changed during marker recovery.")
    standard = shutdown.read_private_json(marker_standard_receipt_path(execution, row_id))
    root_journal = root_transfer_journal_for_row(execution, row_id)
    allowed_source = {str(disposition["before_text"]).encode(), str(disposition["marker_after_text"]).encode()}
    if standard is not None:
        receipt_rows, _items = shutdown.validate_transfer_receipt_against_plan(standard[0], rows, execution)
        sources = standard[0].get("sources")
        if receipt_rows != (row_id,) or not isinstance(sources, list) or len(sources) != 1 or not isinstance(sources[0], dict):
            raise TaskFrontmatterError(f"Source-1376 row {row_id} marker journal standard receipt is malformed.")
        source_after = sources[0].get("after_sha256")
        if not isinstance(source_after, str):
            raise TaskFrontmatterError(f"Source-1376 row {row_id} marker journal standard receipt lacks its postimage.")
        current = shutdown.task_bytes(task)
        if shutdown.sha256(current) != source_after:
            raise TaskFrontmatterError(f"Source-1376 row {row_id} marker journal source differs from its standard receipt.")
    elif root_journal is not None:
        sources_before = root_journal[0].get("sources_before")
        sources_after = root_journal[0].get("sources_after")
        if not isinstance(sources_before, dict) or not isinstance(sources_after, dict) or sources_before.get(disposition["task"]) != disposition["marker_after_text"]:
            raise TaskFrontmatterError(f"Source-1376 row {row_id} transfer recovery lost its marker postimage.")
        candidate_after = sources_after.get(disposition["task"])
        if not isinstance(candidate_after, str):
            raise TaskFrontmatterError(f"Source-1376 row {row_id} transfer recovery source postimage is malformed.")
        allowed_source.add(candidate_after.encode())
        if shutdown.task_bytes(task) not in allowed_source:
            raise TaskFrontmatterError(f"Source-1376 row {row_id} source conflicts with its transfer recovery journal.")
    elif shutdown.task_bytes(task) not in allowed_source:
        raise TaskFrontmatterError(f"Source-1376 row {row_id} source left its marker transaction states.")


def marker_receipt_value(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    rows: dict[str, shutdown.PlanRow],
    row_id: str,
    journal_payload: bytes,
) -> dict[str, object]:
    execution = args.shared.execution
    disposition = disposition_map(binding)[row_id]
    standard_path = marker_standard_receipt_path(execution, row_id)
    loaded = shutdown.read_private_json(standard_path, required=True)
    assert loaded is not None
    standard, standard_payload = loaded
    receipt_rows, _items = shutdown.validate_transfer_receipt_against_plan(standard, rows, execution)
    sources = standard.get("sources")
    if receipt_rows != (row_id,) or not isinstance(sources, list) or len(sources) != 1 or not isinstance(sources[0], dict):
        raise TaskFrontmatterError(f"Source-1376 row {row_id} standard transfer receipt is malformed.")
    try:
        journal_value = json.loads(journal_payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker journal payload is malformed.") from exc
    if not isinstance(journal_value, dict) or shutdown.canonical_json(journal_value) != journal_payload:
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker journal payload is noncanonical.")
    return {
        "schema": RECEIPT_SCHEMA,
        "row": row_id,
        "task": disposition["task"],
        "plan_sha256": shutdown.PLAN_SHA256,
        "execution_binding_sha256": shutdown.EXECUTION_BINDING_SHA256,
        "base_prepared_binding_sha256": execution.prepared_binding_sha256,
        "prepared_binding": str(args.prepared_binding),
        "prepared_binding_sha256": binding_digest,
        "review_approval": str(args.review_approval),
        "review_approval_sha256": shutdown.sha256(approval_payload),
        "implementation": binding["implementation"],
        "before_sha256": disposition["before_sha256"],
        "marker_after_sha256": disposition["marker_after_sha256"],
        "queue_sha256": disposition["queue_sha256"],
        "markers": disposition["markers"],
        "semantic_disposition": disposition["semantic_disposition"],
        "standard_transfer_receipt": str(standard_path),
        "standard_transfer_receipt_sha256": shutdown.sha256(standard_payload),
        "standard_transfer_source_after_sha256": sources[0].get("after_sha256"),
        "destination_before_sha256": standard.get("destination_before_sha256"),
        "destination_after_sha256": standard.get("destination_after_sha256"),
        "marker_journal": journal_value,
        "marker_journal_sha256": shutdown.sha256(journal_payload),
        "human_ack": "suppressed",
        "report_pointers_preserved": True,
    }


def transfer_prefix_before(rows: dict[str, shutdown.PlanRow], row_id: str) -> tuple[tuple[str, ...], ...]:
    schedule = shutdown.transfer_schedule(rows, include_deferred=False)
    group = (row_id,)
    try:
        index = schedule.index(group)
    except ValueError as exc:
        raise TaskFrontmatterError(f"Source-1376 row {row_id} is absent from the standard transfer schedule.") from exc
    return schedule[:index]


def commit_marker_locked(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    rows: dict[str, shutdown.PlanRow],
    row_id: str,
    expected_destination_sha256: str,
    markdown: tuple[Path, ...],
    held: shutdown._HeldPreparedLocks,
    original_transfer: Transfer,
) -> dict[str, object]:
    execution = args.shared.execution
    disposition = disposition_map(binding)[row_id]
    task = (execution.root / str(disposition["task"])).resolve()
    journal_path = marker_journal_path(execution, row_id)
    receipt_path = marker_receipt_path(execution, row_id)
    journal = shutdown.read_private_json(journal_path)
    marker_receipt = shutdown.read_private_json(receipt_path)
    standard_receipt = shutdown.read_private_json(marker_standard_receipt_path(execution, row_id))
    if marker_receipt is not None:
        if standard_receipt is None:
            raise TaskFrontmatterError(f"Source-1376 row {row_id} completed marker receipt lost its standard transfer.")
        _ = validate_marker_receipt(args, binding, binding_digest, approval_payload, rows, row_id, marker_receipt[0])
        if journal is not None:
            validate_marker_journal(args, binding, binding_digest, approval_payload, rows, row_id, journal[0], journal[1])
            if marker_receipt[0].get("marker_journal_sha256") != shutdown.sha256(journal[1]):
                raise TaskFrontmatterError(f"Source-1376 row {row_id} completed marker receipt names another recovery journal.")
            shutdown.remove_private_json(journal_path, journal[1])
        return standard_receipt[0]
    if journal is None:
        if standard_receipt is not None or root_transfer_journal_for_row(execution, row_id) is not None:
            raise TaskFrontmatterError(f"Source-1376 row {row_id} transfer state appeared without its marker journal.")
        if completed_transfer_groups(execution, rows) != transfer_prefix_before(rows, row_id):
            raise TaskFrontmatterError(f"Source-1376 row {row_id} marker disposition is not immediately before its scheduled transfer.")
        state, payload = shutdown.task_snapshot(task)
        if shutdown.sha256(payload) != disposition["before_sha256"] or payload.decode("utf-8") != disposition["before_text"]:
            raise TaskFrontmatterError(f"Source-1376 row {row_id} marker preimage changed before journal publication.")
        value = marker_journal_value(args, binding, binding_digest, approval_payload, row_id, expected_destination_sha256, markdown)
        journal_payload = shutdown.write_private_json(journal_path, value, final=False)
        journal = (value, journal_payload)
        if not shutdown.same_file_state(state, task.stat()) or shutdown.task_bytes(task) != payload:
            raise TaskFrontmatterError(f"Source-1376 row {row_id} changed while its marker journal was published.")
    validate_marker_journal(args, binding, binding_digest, approval_payload, rows, row_id, journal[0], journal[1])
    if journal[0].get("expected_destination_sha256") != expected_destination_sha256:
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker recovery destination preimage changed.")
    state, current = shutdown.task_snapshot(task)
    before_payload = str(disposition["before_text"]).encode()
    marker_after = str(disposition["marker_after_text"])
    marker_after_payload = marker_after.encode()
    if current == before_payload:
        shutdown.replace_if_unchanged_locked(task, marker_after, state)
        shutdown.fsync_task_directories(task)
    elif current != marker_after_payload and root_transfer_journal_for_row(execution, row_id) is None and standard_receipt is None:
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker recovery source has an unknown postimage.")
    effective_rows = shutdown.effective_execution_rows(execution)
    if effective_rows[row_id].task_sha256 != disposition["marker_after_sha256"]:
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker overlay did not expose its reviewed postimage.")
    rows.clear()
    rows.update(effective_rows)
    root_transfer_journal = root_transfer_journal_for_row(execution, row_id)
    if standard_receipt is None or root_transfer_journal is not None:
        standard = original_transfer(
            execution,
            rows,
            (row_id,),
            expected_destination_sha256,
            _held_prepared_locks=held,
        )
    else:
        standard = standard_receipt[0]
        receipt_rows, _moving = shutdown.validate_transfer_receipt_against_plan(standard, rows, execution)
        if receipt_rows != (row_id,) or standard.get("destination_before_sha256") != expected_destination_sha256:
            raise TaskFrontmatterError(f"Source-1376 row {row_id} existing standard transfer does not match its marker journal.")
    expected_marker_receipt = marker_receipt_value(args, binding, binding_digest, approval_payload, rows, row_id, journal[1])
    prior_marker_receipt = shutdown.read_private_json(receipt_path)
    if prior_marker_receipt is None:
        marker_payload = shutdown.write_private_json(receipt_path, expected_marker_receipt, final=True)
    elif prior_marker_receipt[0] == expected_marker_receipt:
        marker_payload = prior_marker_receipt[1]
    else:
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker receipt conflicts with its standard transfer.")
    checked_marker = shutdown.read_private_json(receipt_path, required=True)
    assert checked_marker is not None
    if checked_marker != (expected_marker_receipt, marker_payload):
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker receipt changed after publication.")
    _ = validate_marker_receipt(args, binding, binding_digest, approval_payload, rows, row_id, checked_marker[0])
    shutdown.remove_private_json(journal_path, journal[1])
    if shutdown.path_entry_exists(journal_path):
        raise TaskFrontmatterError(f"Source-1376 row {row_id} marker journal remained after commit.")
    return standard


def marker_lock_paths(
    args: Args,
    rows: dict[str, shutdown.PlanRow],
    markdown: tuple[Path, ...],
) -> tuple[Path, ...]:
    execution = args.shared.execution
    values: set[Path] = {
        *markdown,
        *shutdown.closure_custody_paths(execution, rows),
        *execution.receipt_dir.glob("transfer-*.json"),
        *execution.receipt_dir.glob("close-*.json"),
        *execution.receipt_dir.glob("marker-*.json"),
        *execution.receipt_dir.glob(".close-*.journal.json"),
        *execution.receipt_dir.glob(".marker-*.journal.json"),
        *shutdown.operation_binding_paths(execution, rows),
        execution.root / "TODO.md",
        execution.root / shutdown.TRANSFER_JOURNAL,
        execution.root / shutdown.LEGACY_TRANSFER_JOURNAL,
        execution.receipt_dir,
        execution.packet_output,
        args.prepared_binding,
        args.review_approval,
        args.envelope_output,
        args.shared.row06_binding,
        args.shared.row06_approval,
        args.shared.prepared_binding,
        args.shared.review_approval,
        Path(__file__).resolve(),
    }
    if execution.prepared_binding is not None:
        values.add(execution.prepared_binding)
    if execution.review_approval is not None:
        values.add(execution.review_approval)
    for row_id in MARKER_ROWS:
        values.update(
            {
                marker_journal_path(execution, row_id),
                marker_receipt_path(execution, row_id),
                marker_standard_receipt_path(execution, row_id),
            }
        )
    return tuple(sorted(path.resolve() for path in values))


def validate_initial_state_locked(
    execution: shutdown.Args,
    rows: dict[str, shutdown.PlanRow],
    held: shutdown._HeldPreparedLocks,
) -> None:
    if threading.current_thread() is not threading.main_thread() or threading.active_count() != 1:
        raise TaskFrontmatterError("Source-1376 locked initial validation requires one single-threaded main execution.")
    paths = held.require(execution.root, ())
    if shutdown.markdown_paths(execution.root) != paths:
        raise TaskFrontmatterError("Source-1376 locked initial task membership changed.")
    destination = (execution.root / shutdown.DESTINATION_REF).resolve()
    receipt_paths = (
        *execution.receipt_dir.glob("transfer-*.json"),
        *execution.receipt_dir.glob("close-*.json"),
        *execution.receipt_dir.glob(".close-*.journal.json"),
    )
    transfer_journal_path = execution.root / shutdown.TRANSFER_JOURNAL
    legacy_transfer_journal_path = execution.root / shutdown.LEGACY_TRANSFER_JOURNAL
    required_paths = tuple(
        sorted(
            {
                *paths,
                *receipt_paths,
                *shutdown.operation_binding_paths(execution, rows),
                execution.root / "TODO.md",
                transfer_journal_path,
                legacy_transfer_journal_path,
            }
        )
    )
    _ = held.require(execution.root, required_paths)
    shutdown.validate_operation_bindings_locked(execution, rows)
    if shutdown.path_entry_exists(legacy_transfer_journal_path):
        raise TaskFrontmatterError("legacy closure-transfer recovery state is present.")
    planned_paths = {shutdown.plan_path(execution.root, row) for row in rows.values()}
    if not planned_paths.issubset(paths) or destination not in paths:
        raise TaskFrontmatterError("Source-1376 initial task-record inventory drifted.")
    todo_text = (execution.root / "TODO.md").read_text(encoding="utf-8")
    for row in rows.values():
        task = shutdown.plan_path(execution.root, row)
        if len(shutdown.todo_sections_in_text(execution.root, task, todo_text)) > 1:
            raise TaskFrontmatterError(f"plan row {row.row_id} has ambiguous TODO custody.")
    transfers = shutdown.validated_transfer_receipts(execution, rows)
    transfer_custody, moved, rolling_destination = shutdown.transfer_custody_by_row(execution, transfers, rows)
    closed_rows: set[str] = set()
    for receipt_path in execution.receipt_dir.glob("close-*.json"):
        loaded = shutdown.read_private_json(receipt_path, required=True)
        assert loaded is not None
        receipt = loaded[0]
        row_values = receipt.get("rows")
        if not isinstance(row_values, list) or any(not isinstance(row_id, str) or row_id not in rows for row_id in row_values):
            raise TaskFrontmatterError("Source-1376 close receipt rows are malformed.")
        row_ids = tuple(row_values)
        if receipt_path != shutdown.close_receipt_path(execution.receipt_dir, row_ids) or closed_rows.intersection(row_ids):
            raise TaskFrontmatterError("Source-1376 close receipts have duplicate rows or unexpected filenames.")
        shutdown.validate_close_receipt(execution, rows, row_ids, receipt)
        closed_rows.update(row_ids)
    close_journal_paths = tuple(execution.receipt_dir.glob(".close-*.journal.json"))
    if len(close_journal_paths) > 1:
        raise TaskFrontmatterError("more than one Source-1376 close journal is active.")
    journal_rows: set[str] = set()
    if close_journal_paths:
        loaded = shutdown.read_private_json(close_journal_paths[0], required=True)
        assert loaded is not None
        journal_rows.update(shutdown.validate_close_journal_state_locked(execution, rows, close_journal_paths[0], loaded[0]))
        if journal_rows - closed_rows and journal_rows & closed_rows:
            raise TaskFrontmatterError("Source-1376 close journal only partially overlaps completed receipts.")
    transfer_journal = shutdown.read_private_json(transfer_journal_path)
    transfer_journal_rows: set[str] = set()
    journal_moved: tuple[str, ...] = ()
    journal_destination_after = False
    if transfer_journal is not None:
        if close_journal_paths:
            raise TaskFrontmatterError("transfer and close recovery journals cannot coexist.")
        journal_row_ids, journal_moved, journal_after_sha256, journal_destination_after = shutdown.validate_transfer_journal_state_locked(
            execution,
            rows,
            paths,
            rolling_destination,
            transfer_journal[0],
        )
        transfer_journal_rows.update(journal_row_ids)
        if transfer_journal_rows.intersection(transfer_custody):
            raise TaskFrontmatterError("Source-1376 transfer journal repeats a completed transfer row.")
    else:
        journal_after_sha256 = rolling_destination
    for row_id, row in rows.items():
        if row_id in shutdown.PROTECTED_ROWS or row_id in closed_rows or row_id in journal_rows or row_id in transfer_journal_rows:
            continue
        payload = shutdown.task_bytes(shutdown.plan_path(execution.root, row))
        if row_id in transfer_custody:
            expected_sha256, sent_record = transfer_custody[row_id]
            text = payload.decode("utf-8")
            metadata = shutdown.require_v1_metadata(text)
            if shutdown.sha256(payload) != expected_sha256 or metadata.status != "blocked" or metadata.pending_task_items or sent_record not in text:
                raise TaskFrontmatterError(f"transferred row {row_id} drifted before closure.")
        else:
            _ = shutdown.validate_original_row(execution.root, row, payload)
    destination_payload = shutdown.task_bytes(destination)
    destination_text = destination_payload.decode("utf-8")
    destination_metadata = shutdown.require_v1_metadata(destination_text)
    expected_destination = journal_after_sha256 if journal_destination_after else rolling_destination
    expected_items = (shutdown.AUTHORITY_TEXT, *moved, *(journal_moved if journal_destination_after else ()))
    if (
        shutdown.sha256(destination_payload) != expected_destination
        or destination_metadata.status == "done"
        or not destination_metadata.is_manager
        or destination_metadata.runat != "cedit:15"
        or destination_metadata.pending_task_items != expected_items
        or shutdown.task_row_sections(execution.root, destination) != ("current",)
    ):
        raise TaskFrontmatterError("Source-1376 escrow owner drifted from reviewed rolling custody.")
    parsed, malformed = shutdown.active_metadata(execution.root, paths)
    if tuple(path for path, metadata in parsed.items() if metadata.runat == "cedit:15") != (destination,):
        raise TaskFrontmatterError("Source-1376 initial escrow target ownership is not singular.")
    if any(shutdown.raw_target_claims(text, "cedit:15") for text in malformed.values()):
        raise TaskFrontmatterError("a malformed record claims the Source-1376 escrow target.")


def commit_marker_with_locks(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    base_rows: dict[str, shutdown.PlanRow],
    rows: dict[str, shutdown.PlanRow],
    continuation: InventoryContinuation,
    row_id: str,
    expected_destination_sha256: str,
    original_transfer: Transfer,
) -> dict[str, object]:
    execution = args.shared.execution
    targets = sorted(
        {
            "cedit:15",
            rows[row_id].runat,
            shared.FIRST_STAGE.target,
            shared.SECOND_STAGE.target,
        }
    )
    with shutdown.root_membership_lock(execution.root):
        with ExitStack() as target_locks:
            for target in targets:
                target_locks.enter_context(shutdown.task_target_lock(execution.root, target))
            markdown = shutdown.markdown_paths(execution.root)
            locked_paths = marker_lock_paths(args, rows, markdown)
            with ExitStack() as locks:
                for path in locked_paths:
                    locks.enter_context(shutdown.task_file_lock(path))
                held = shutdown._HeldPreparedLocks(shutdown._HELD_PREPARED_LOCKS_KEY, execution.root, markdown, locked_paths)
                locks.callback(held.invalidate)
                if shutdown.markdown_paths(execution.root) != markdown:
                    raise TaskFrontmatterError("Source-1376 pending-marker Markdown membership changed under root locks.")
                shutdown.validate_operation_bindings_locked(execution, rows)
                validate_marker_chain(args, binding, binding_digest, approval_payload, rows)
                checked, digest, checked_approval, checked_additions = load_binding(args, base_rows, continuation, binding_digest)
                if checked != binding or digest != binding_digest or checked_approval != approval_payload or checked_additions != continuation.historical:
                    raise TaskFrontmatterError("Source-1376 pending-marker live authority changed before marker commit.")
                shared_binding, shared_digest, shared_approval, _inventory, shared_additions = shared.load_binding(
                    args.shared,
                    base_rows,
                    args.shared.prepared_binding_sha256,
                )
                if shared_additions != continuation.historical:
                    raise TaskFrontmatterError("Source-1376 pending-marker shared inventory additions changed before marker commit.")
                shared.validate_live_stage_authority(
                    args.shared,
                    base_rows,
                    shared_binding,
                    shared_digest,
                    shared_approval,
                    continuation.historical,
                )
                prefix = transfer_prefix_before(rows, row_id)
                standard = shutdown.read_private_json(marker_standard_receipt_path(execution, row_id))
                expected_groups = (*prefix, (row_id,)) if standard is not None else prefix
                if completed_transfer_groups(execution, rows) != expected_groups:
                    raise TaskFrontmatterError(f"Source-1376 row {row_id} transfer prefix changed before marker commit.")
                transfers = shutdown.validated_transfer_receipts(execution, rows)
                _custody, _moved, rolling_destination = shutdown.transfer_custody_by_row(execution, transfers, rows)
                expected_rolling = expected_destination_sha256
                if standard is not None:
                    receipt_rows, _items = shutdown.validate_transfer_receipt_against_plan(standard[0], rows, execution)
                    if receipt_rows != (row_id,) or standard[0].get("destination_before_sha256") != expected_destination_sha256:
                        raise TaskFrontmatterError(f"Source-1376 row {row_id} completed transfer changed before marker recovery.")
                    expected_rolling = str(standard[0].get("destination_after_sha256"))
                if rolling_destination != expected_rolling:
                    raise TaskFrontmatterError(f"Source-1376 row {row_id} destination prefix changed before marker commit.")
                if root_transfer_journal_for_row(execution, row_id) is None:
                    shutdown.validate_escrow_custody_locked(execution, rows)
                return commit_marker_locked(
                    args,
                    binding,
                    binding_digest,
                    approval_payload,
                    rows,
                    row_id,
                    expected_destination_sha256,
                    markdown,
                    held,
                    original_transfer,
                )


@contextmanager
def runtime_scope(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    base_rows: dict[str, shutdown.PlanRow],
    continuation: InventoryContinuation,
) -> Iterator[None]:
    execution = args.shared.execution
    if threading.current_thread() is not threading.main_thread() or threading.active_count() != 1:
        raise TaskFrontmatterError("Source-1376 pending-marker runtime requires one single-threaded main execution.")
    original_row06_scope = row06.prepared_binding_extension_scope
    original_transfer = shutdown.transfer_rows
    original_run_main = shared.run_main_until_second_stage
    owner_thread = threading.get_ident()

    @contextmanager
    def combined_row06_scope(candidate: shutdown.Args, additions: list[dict[str, object]] | None = None) -> Iterator[None]:
        if threading.get_ident() != owner_thread or candidate is not execution:
            raise TaskFrontmatterError("Source-1376 pending-marker combined overlay escaped its exact execution context.")
        with original_row06_scope(candidate, additions):
            with prepared_binding_overlay_scope(args, binding, binding_digest, approval_payload, continuation):
                yield

    def routed_transfer(
        candidate: shutdown.Args,
        rows: dict[str, shutdown.PlanRow],
        row_ids: tuple[str, ...],
        expected_destination_sha256: str,
        *,
        require_prepared_snapshot: bool = False,
        _held_prepared_locks: shutdown._HeldPreparedLocks | None = None,
    ) -> dict[str, object]:
        if threading.get_ident() != owner_thread or candidate is not execution:
            raise TaskFrontmatterError("Source-1376 pending-marker transfer router escaped its exact execution context.")
        if row_ids not in {("09",), ("24",)}:
            return original_transfer(
                candidate,
                rows,
                row_ids,
                expected_destination_sha256,
                require_prepared_snapshot=require_prepared_snapshot,
                _held_prepared_locks=_held_prepared_locks,
            )
        if require_prepared_snapshot or _held_prepared_locks is not None:
            raise TaskFrontmatterError(f"Source-1376 row {row_ids[0]} marker transfer received an unexpected outer lock capability.")
        return commit_marker_with_locks(
            args,
            binding,
            binding_digest,
            approval_payload,
            base_rows,
            rows,
            continuation,
            row_ids[0],
            expected_destination_sha256,
            original_transfer,
        )

    def routed_run_main(
        shared_args: shared.Args,
        rows: dict[str, shutdown.PlanRow],
        shared_binding: dict[str, object],
        shared_binding_digest: str,
        shared_approval_payload: bytes,
        additions: list[dict[str, object]],
    ) -> bool:
        if threading.get_ident() != owner_thread or shared_args is not args.shared:
            raise TaskFrontmatterError("Source-1376 pending-marker shared continuation escaped its exact execution context.")
        completed = original_run_main(
            shared_args,
            rows,
            shared_binding,
            shared_binding_digest,
            shared_approval_payload,
            additions,
        )
        with combined_row06_scope(execution, additions):
            current = shutdown.effective_execution_rows(execution)
        rows.clear()
        rows.update(current)
        return completed

    row06.prepared_binding_extension_scope = combined_row06_scope
    shutdown.transfer_rows = routed_transfer
    shared.run_main_until_second_stage = routed_run_main
    try:
        yield
    finally:
        scope_changed = row06.prepared_binding_extension_scope is not combined_row06_scope
        transfer_changed = shutdown.transfer_rows is not routed_transfer
        continuation_changed = shared.run_main_until_second_stage is not routed_run_main
        row06.prepared_binding_extension_scope = original_row06_scope
        shutdown.transfer_rows = original_transfer
        shared.run_main_until_second_stage = original_run_main
        if scope_changed or transfer_changed or continuation_changed:
            raise TaskFrontmatterError("Source-1376 pending-marker runtime hooks changed during execution.")


def require_initial_inventory(
    execution: shutdown.Args,
    binding: dict[str, object],
    markdown: tuple[Path, ...],
) -> None:
    inventory = shutdown.prepared_binding_inventory(
        {"markdown_inventory": binding.get("initial_markdown_inventory")},
        execution.root,
    )
    if set(inventory) != set(markdown):
        raise TaskFrontmatterError("Source-1376 pending-marker reviewed Markdown membership changed.")
    for path in markdown:
        state, payload = shutdown.task_snapshot(path)
        if shutdown.snapshot_manifest_entry(execution.root, path, state, payload) != inventory[path]:
            raise TaskFrontmatterError(f"Source-1376 pending-marker reviewed snapshot changed: {shutdown.relative_task_ref(execution.root, path)}")


def publish_and_transfer_first(
    args: Args,
    base_rows: dict[str, shutdown.PlanRow],
    continuation: InventoryContinuation,
) -> tuple[dict[str, object], str, bytes]:
    execution = args.shared.execution
    if (
        shutdown.path_entry_exists(args.prepared_binding)
        or shutdown.path_entry_exists(args.review_approval)
        or shutdown.path_entry_exists(args.envelope_output)
        or any(shutdown.path_entry_exists(marker_journal_path(execution, row_id)) for row_id in MARKER_ROWS)
        or any(shutdown.path_entry_exists(marker_receipt_path(execution, row_id)) for row_id in MARKER_ROWS)
    ):
        raise TaskFrontmatterError("a fresh Source-1376 pending-marker handoff requires unused supplemental outputs.")
    targets = sorted(
        {
            "cedit:15",
            base_rows["09"].runat,
            shared.FIRST_STAGE.target,
            shared.SECOND_STAGE.target,
        }
    )
    with row06.prepared_binding_extension_scope(execution, continuation.historical):
        with shutdown.root_membership_lock(execution.root):
            with ExitStack() as target_locks:
                for target in targets:
                    target_locks.enter_context(shutdown.task_target_lock(execution.root, target))
                markdown = shutdown.markdown_paths(execution.root)
                locked_paths = marker_lock_paths(args, base_rows, markdown)
                with ExitStack() as locks:
                    for path in locked_paths:
                        locks.enter_context(shutdown.task_file_lock(path))
                    held = shutdown._HeldPreparedLocks(shutdown._HELD_PREPARED_LOCKS_KEY, execution.root, markdown, locked_paths)
                    locks.callback(held.invalidate)
                    if shutdown.markdown_paths(execution.root) != markdown:
                        raise TaskFrontmatterError("Source-1376 pending-marker inventory changed during frozen handoff.")
                    validate_initial_state_locked(execution, base_rows, held)
                    shutdown.validate_operation_bindings_locked(execution, base_rows)
                    shutdown.validate_escrow_custody_locked(execution, base_rows)
                    initial_receipt_manifest(execution, base_rows)
                    snapshots = {path: shutdown.task_snapshot(path) for path in markdown}
                    shared_binding, shared_digest, shared_approval, _inventory, checked_additions = shared.load_binding(
                        args.shared,
                        base_rows,
                        args.shared.prepared_binding_sha256,
                    )
                    _ = shared_binding
                    if checked_additions != continuation.historical:
                        raise TaskFrontmatterError("Source-1376 pending-marker row-06 inventory additions changed.")
                    shared.validate_live_stage_authority(
                        args.shared,
                        base_rows,
                        shared_binding,
                        shared_digest,
                        shared_approval,
                        continuation.historical,
                    )
                    binding = build_binding(args, base_rows, markdown, snapshots, shared_digest, shared_approval, continuation)
                    binding_payload = write_immutable(args.prepared_binding, binding, "pending-marker prepared binding")
                    binding_digest = shutdown.sha256(binding_payload)
                    validate_binding_static(args, binding, base_rows, continuation)
                    require_initial_inventory(execution, binding, markdown)
                    _approval, approval_payload = wait_for_review_approval(args, binding, binding_digest)
                    checked, digest, checked_approval, _checked_additions = load_binding(args, base_rows, continuation, binding_digest)
                    if checked != binding or digest != binding_digest or checked_approval != approval_payload:
                        raise TaskFrontmatterError("Source-1376 pending-marker authority changed after locked review.")
                    require_initial_inventory(execution, binding, markdown)
                    shared.validate_live_stage_authority(
                        args.shared,
                        base_rows,
                        shared_binding,
                        shared_digest,
                        shared_approval,
                        continuation.historical,
                    )
                    with prepared_binding_overlay_scope(args, binding, binding_digest, approval_payload, continuation):
                        rows = shutdown.effective_execution_rows(execution)
                        receipt = commit_marker_locked(
                            args,
                            binding,
                            binding_digest,
                            approval_payload,
                            rows,
                            "09",
                            str(shutdown.validated_transfer_receipts(execution, rows)[-1]["destination_after_sha256"]),
                            markdown,
                            held,
                            shutdown.transfer_rows,
                        )
                        if receipt.get("rows") != ["09"]:
                            raise TaskFrontmatterError("Source-1376 frozen marker handoff did not commit row 09.")
                    return binding, binding_digest, approval_payload


def load_base_state(args: Args, continuation: InventoryContinuation) -> dict[str, shutdown.PlanRow]:
    execution = args.shared.execution
    with row06.prepared_binding_extension_scope(execution):
        rows = shutdown.effective_execution_rows(execution)
        _binding, _digest, _approval, _inventory, additions = shared.load_binding(
            args.shared,
            rows,
            args.shared.prepared_binding_sha256,
        )
        if additions != continuation.historical:
            raise TaskFrontmatterError("Source-1376 shared binding historical inventory additions changed.")
        return rows


def recover_marker_journals(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    base_rows: dict[str, shutdown.PlanRow],
    continuation: InventoryContinuation,
) -> None:
    execution = args.shared.execution
    original_transfer = shutdown.transfer_rows
    with row06.prepared_binding_extension_scope(execution, continuation.historical):
        with prepared_binding_overlay_scope(args, binding, binding_digest, approval_payload, continuation):
            for row_id in MARKER_ROWS:
                journal = shutdown.read_private_json(marker_journal_path(execution, row_id))
                if journal is None:
                    continue
                expected_destination = journal[0].get("expected_destination_sha256")
                if not isinstance(expected_destination, str):
                    raise TaskFrontmatterError(f"Source-1376 row {row_id} recovery journal lacks its destination preimage.")
                rows = shutdown.effective_execution_rows(execution)
                _ = commit_marker_with_locks(
                    args,
                    binding,
                    binding_digest,
                    approval_payload,
                    base_rows,
                    rows,
                    continuation,
                    row_id,
                    expected_destination,
                    original_transfer,
                )


def validate_final_main_custody_locked(
    execution: shutdown.Args,
    rows: dict[str, shutdown.PlanRow],
) -> None:
    transfers = shutdown.validated_transfer_receipts(execution, rows)
    _custody, _moved, destination_sha256 = shutdown.transfer_custody_by_row(execution, transfers, rows)
    shutdown.validate_escrow_custody_locked(execution, rows)
    shutdown.build_packet_locked(execution, rows, destination_sha256)


def build_envelope(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    continuation: InventoryContinuation,
) -> None:
    execution = args.shared.execution
    with row06.prepared_binding_extension_scope(execution, continuation.historical):
        with prepared_binding_overlay_scope(args, binding, binding_digest, approval_payload, continuation):
            rows = shutdown.effective_execution_rows(execution)
            targets = sorted(
                {
                    "cedit:15",
                    *(row.runat for row_id, row in rows.items() if row_id not in shutdown.PROTECTED_ROWS and not row.runat.partition(":")[0].startswith("h")),
                }
            )
            with shutdown.root_membership_lock(execution.root):
                with ExitStack() as target_locks:
                    for target in targets:
                        target_locks.enter_context(shutdown.task_target_lock(execution.root, target))
                    markdown = shutdown.markdown_paths(execution.root)
                    with ExitStack() as locks:
                        for path in marker_lock_paths(args, rows, markdown):
                            locks.enter_context(shutdown.task_file_lock(path))
                        shutdown.validate_operation_bindings_locked(execution, rows)
                        validate_marker_chain(args, binding, binding_digest, approval_payload, rows)
                        if any(shutdown.path_entry_exists(marker_journal_path(execution, row_id)) for row_id in MARKER_ROWS):
                            raise TaskFrontmatterError("Source-1376 pending-marker recovery journal remains before supplemental packet publication.")
                        validate_final_main_custody_locked(execution, rows)
                        packet_anchor, _packet_payload = immutable_anchor(execution.packet_output, 0o444, "Source-1376 execution packet")
                        binding_anchor, _binding_payload = immutable_anchor(args.prepared_binding, 0o444, "Source-1376 pending-marker binding")
                        approval_anchor, _approval_payload = immutable_anchor(args.review_approval, 0o400, "Source-1376 pending-marker approval")
                        marker_receipts: list[dict[str, object]] = []
                        for row_id in MARKER_ROWS:
                            path = marker_receipt_path(execution, row_id)
                            loaded = shutdown.read_private_json(path, required=True)
                            assert loaded is not None
                            _ = validate_marker_receipt(args, binding, binding_digest, approval_payload, rows, row_id, loaded[0])
                            marker_receipts.append({"anchor": receipt_anchor(path), "receipt": loaded[0]})
                        body: dict[str, object] = {
                            "schema": ENVELOPE_SCHEMA,
                            "execution_packet": packet_anchor,
                            "supplemental_binding": binding_anchor,
                            "supplemental_review_approval": approval_anchor,
                            "marker_receipts": marker_receipts,
                            "human_authority": {
                                "source": f"{shutdown.AUTHORITY_REF}:3-3",
                                "sha256": shutdown.AUTHORITY_SHA256,
                                "text": shutdown.AUTHORITY_TEXT,
                            },
                            "protected": {
                                "human_target": "hamh:1",
                                "root_target": "amh:1",
                                "rows": sorted(shutdown.PROTECTED_ROWS),
                            },
                            "boundaries": BOUNDARIES,
                            "watcher_postcondition": (
                                "A later independent read-only watcher scan must show the historical missing agent_managers:57 / amh1232_arb_mgr.md problem absent; this packet does not substitute for that scan."
                            ),
                            "recovery_records_absent": [
                                shutdown.TRANSFER_JOURNAL,
                                shutdown.LEGACY_TRANSFER_JOURNAL,
                                ".close-*.journal.json",
                                ".marker-*.journal.json",
                            ],
                        }
                        if shutdown.path_entry_exists(args.envelope_output):
                            existing, _payload = shutdown.read_immutable_json(args.envelope_output)
                            candidate = dict(existing)
                            created_at = candidate.pop("created_at", None)
                            if not isinstance(created_at, str) or candidate != body:
                                raise TaskFrontmatterError("existing Source-1376 supplemental custody packet differs from current evidence.")
                            return
                        packet = {**body, "created_at": datetime.now().astimezone().isoformat()}
                        _ = write_immutable(args.envelope_output, packet, "pending-marker supplemental custody packet")


def run(args: Args) -> int:
    try:
        continuation = current_inventory_continuation(args)
        with inventory_continuation_scope(args, continuation):
            base_rows = load_base_state(args, continuation)
            if args.reviewed_handoff:
                binding, binding_digest, approval_payload = publish_and_transfer_first(args, base_rows, continuation)
            else:
                binding, binding_digest, approval_payload, checked_additions = load_binding(
                    args,
                    base_rows,
                    continuation,
                    args.prepared_binding_sha256,
                )
                if checked_additions != continuation.historical:
                    raise TaskFrontmatterError("Source-1376 pending-marker inventory extension changed on resume.")
                recover_marker_journals(args, binding, binding_digest, approval_payload, base_rows, continuation)
                if shutdown.read_private_json(marker_receipt_path(args.shared.execution, "09")) is None:
                    raise TaskFrontmatterError("reviewed Source-1376 marker handoff ended before the first row-09 transfer commit; publish a fresh binding.")
            with runtime_scope(args, binding, binding_digest, approval_payload, base_rows, continuation):
                result = shared.run(args.shared)
            if result != 0:
                raise RuntimeError("unchanged Source-1376 shared-stage continuation failed closed")
            build_envelope(args, binding, binding_digest, approval_payload, continuation)
        print(f"committed Source-1376 pending-marker dispositions and supplemental custody packet: {args.envelope_output}", flush=True)
        return 0
    except (OSError, TaskFrontmatterError, RuntimeError, ValueError) as exc:
        print(f"omo_source1376_pending_marker_prepare.py: {exc}", file=sys.stderr)
        return 2


def parse_args(argv: list[str]) -> Args:
    parser = argparse.ArgumentParser(add_help=False)
    _ = parser.add_argument("--marker-prepared-binding", type=Path, required=True)
    _ = parser.add_argument("--marker-prepared-binding-sha256", default="")
    _ = parser.add_argument("--marker-review-approval-output", type=Path, required=True)
    _ = parser.add_argument("--marker-reviewed-handoff", action="store_true")
    _ = parser.add_argument("--marker-envelope-output", type=Path, required=True)
    parsed, remaining = parser.parse_known_args(argv)
    shared_args = shared.parse_args(remaining)
    values = (parsed.marker_prepared_binding, parsed.marker_review_approval_output, parsed.marker_envelope_output)
    assert all(isinstance(value, Path) for value in values)
    prepared, approval, envelope = (value.resolve() for value in values if isinstance(value, Path))
    artifacts = {prepared, approval, envelope}
    execution = shared_args.execution
    collisions = {
        path
        for path in (
            execution.plan,
            execution.binding,
            execution.authority,
            execution.receipt_dir,
            execution.packet_output,
            execution.prepared_binding,
            execution.review_approval,
            shared_args.row06_binding,
            shared_args.row06_approval,
            shared_args.prepared_binding,
            shared_args.review_approval,
        )
        if isinstance(path, Path)
    }
    operational_paths = {
        execution.root / "TODO.md",
        execution.root / shutdown.TRANSFER_JOURNAL,
        execution.root / shutdown.LEGACY_TRANSFER_JOURNAL,
        Path(__file__).resolve(),
        *(value.report_path for spec in MARKER_SPECS for value in spec.markers),
        *(marker_journal_path(execution, row_id) for row_id in MARKER_ROWS),
        *(marker_receipt_path(execution, row_id) for row_id in MARKER_ROWS),
        *(marker_standard_receipt_path(execution, row_id) for row_id in MARKER_ROWS),
    }
    if (
        len(artifacts) != 3
        or bool(artifacts & collisions)
        or bool(artifacts & operational_paths)
        or any(execution.receipt_dir == path.parent or execution.receipt_dir in path.parents for path in artifacts)
        or any(path.suffix != ".json" for path in artifacts)
        or any(path == execution.root or execution.root in path.parents for path in artifacts)
        or any(not path.parent.is_dir() for path in artifacts)
        or (parsed.marker_prepared_binding_sha256 and shutdown.SHA256_RE.fullmatch(str(parsed.marker_prepared_binding_sha256)) is None)
        or (bool(parsed.marker_reviewed_handoff) is bool(parsed.marker_prepared_binding_sha256))
        or not shared_args.continue_execution
    ):
        parser.error("marker artifacts must be three distinct external JSON paths; fresh reviewed handoff takes no marker digest, resume takes one exact digest, and shared continuation is mandatory")
    return Args(
        shared_args,
        prepared,
        str(parsed.marker_prepared_binding_sha256),
        approval,
        bool(parsed.marker_reviewed_handoff),
        envelope,
    )


def main(argv: list[str] | None = None) -> int:
    return run(parse_args(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
