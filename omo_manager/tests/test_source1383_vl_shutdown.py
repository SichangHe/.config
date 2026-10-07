from __future__ import annotations

import hashlib
import os
import signal
import stat
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from typing import cast, final, override
from unittest.mock import patch

from omo_manager import omo_source1376_shutdown as shutdown
from omo_manager import omo_source1383_vl_shutdown as vl
from omo_manager.omo_agent_status import TaskFrontmatterError


def task_text(
    *,
    status: str,
    target: str,
    manager: str,
    is_manager: bool,
    items: tuple[str, ...] = (),
    blocked_on: str = "",
    body: str = "retained evidence",
) -> str:
    blocked = [f"blocked_on: {blocked_on}"] if blocked_on else []
    pending = ["pending_task_items:", *(f"  - {item}" for item in items)] if items else ["pending_task_items: []"]
    return "\n".join(
        [
            "---",
            "version: v1.0.0",
            f"status: {status}",
            *blocked,
            f"runat: {target}",
            "tool: codex",
            f"managerat: {manager}",
            f"is_manager: {str(is_manager).lower()}",
            *pending,
            "---",
            body,
            "",
        ]
    )


def make_args(root: Path, receipts: Path) -> vl.Args:
    external = root.parent
    return vl.Args(
        root,
        root / vl.AUTHORITY_REF,
        external / "private-handoff",
        "6" * 64,
        external / "marker.json",
        "1" * 64,
        external / "marker-approval.json",
        "2" * 64,
        external / "source1376-packet.json",
        "3" * 64,
        external / "source1376-envelope.json",
        "4" * 64,
        external / "source1383-binding.json",
        "5" * 64,
        external / "source1383-approval.json",
        False,
        receipts,
        external / "source1383-packet.json",
    )


def task_record(text: str, task_ref: str, pane_id: str = "") -> dict[str, object]:
    metadata = shutdown.require_v1_metadata(text)
    return {
        "task": task_ref,
        "full_text": text,
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "mode": "0644",
        "size": len(text.encode()),
        "status": metadata.status,
        "blocked_on": metadata.blocked_on,
        "target": metadata.runat,
        "manager_target": metadata.managerat,
        "is_manager": metadata.is_manager,
        "pending_items": list(metadata.pending_task_items),
        "queue_sha256": shutdown.queue_sha256(metadata.pending_task_items),
        "todo_sections": ["current"],
        "pane_id": pane_id,
    }


@final
class Source1383VlShutdownTests(unittest.TestCase):
    base: Path = Path()
    root: Path = Path()
    receipts: Path = Path()
    args: vl.Args = cast(vl.Args, cast(object, None))

    @override
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "work_logs"
        self.root.mkdir()
        self.receipts = self.base / "receipts"
        self.receipts.mkdir(mode=0o700)
        self.args = make_args(self.root, self.receipts)

    def write(self, task_ref: str, text: str) -> Path:
        path = self.root / task_ref
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path.resolve()

    def source_and_destination(self) -> tuple[str, str, Path, Path]:
        source_text = task_text(
            status="running",
            target=vl.SOURCE_TARGET,
            manager=vl.MANAGER_TARGET,
            is_manager=False,
            items=vl.SOURCE_ITEMS,
            body="sealed Source-1347 custody",
        )
        destination_text = task_text(
            status="long_running",
            target=vl.DESTINATION_TARGET,
            manager="wl:4",
            is_manager=True,
            items=(shutdown.AUTHORITY_TEXT,),
            body="Source-1376 escrow evidence",
        )
        source = self.write(vl.SOURCE_REF, source_text)
        destination = self.write(vl.DESTINATION_REF, destination_text)
        return source_text, destination_text, source, destination

    def private_handoff(self) -> tuple[Path, str]:
        handoff = self.base / "private-handoff"
        handoff.mkdir()
        for name in vl.PRIVATE_HANDOFF_FILES:
            if name == "MANIFEST.sha256":
                continue
            payload = ("\n".join(vl.SOURCE_ITEMS) + "\n").encode() if name == "QUEUE.txt" else f"{name}\n".encode()
            path = handoff / name
            path.write_bytes(payload)
            path.chmod(0o444)
        manifest = "".join(f"{hashlib.sha256((handoff / name).read_bytes()).hexdigest()}  {name}\n" for name in vl.PRIVATE_HANDOFF_FILES if name != "MANIFEST.sha256").encode()
        manifest_path = handoff / "MANIFEST.sha256"
        manifest_path.write_bytes(manifest)
        manifest_path.chmod(0o444)
        handoff.chmod(0o2555)
        self.addCleanup(handoff.chmod, 0o700)
        return handoff, hashlib.sha256(manifest).hexdigest()

    def test_transfer_postimage_preserves_exact_order_and_provenance(self) -> None:
        source, destination, _source_path, _destination_path = self.source_and_destination()

        source_after, destination_after, sent, received = vl.transfer_postimages(
            self.args,
            "a" * 64,
            b"approval",
            source,
            destination,
        )

        source_metadata = shutdown.require_v1_metadata(source_after)
        destination_metadata = shutdown.require_v1_metadata(destination_after)
        self.assertEqual((), source_metadata.pending_task_items)
        self.assertEqual("blocked", source_metadata.status)
        self.assertEqual(vl.TRANSFER_BLOCKER, source_metadata.blocked_on)
        self.assertEqual((shutdown.AUTHORITY_TEXT, *vl.SOURCE_ITEMS), destination_metadata.pending_task_items)
        self.assertIn(sent, source_after)
        self.assertIn(received, destination_after)
        self.assertIn(vl.AUTHORITY_SHA256, sent)
        self.assertIn(vl.AUTHORITY_SHA256, received)

    def test_transfer_receipt_rejects_item_order_change(self) -> None:
        source, destination, _source_path, _destination_path = self.source_and_destination()
        binding: dict[str, object] = {"roles": {vl.SOURCE_REF: {"full_text": source}, vl.DESTINATION_REF: {"full_text": destination}}}
        source_after, destination_after, sent, received = vl.transfer_postimages(self.args, "a" * 64, b"approval", source, destination)
        receipt = vl.transfer_receipt_value(
            self.args,
            "a" * 64,
            b"approval",
            source,
            source_after,
            destination,
            destination_after,
            sent,
            received,
        )
        receipt["items"] = list(reversed(vl.SOURCE_ITEMS))

        with self.assertRaisesRegex(TaskFrontmatterError, "does not rederive"):
            vl.validate_transfer_receipt(self.args, binding, "a" * 64, b"approval", receipt)

    def test_new_empty_setgid_receipt_directory_is_rejected_without_chmod(self) -> None:
        parent = self.base / "setgid-parent"
        parent.mkdir(mode=0o700)
        parent.chmod(0o2700)
        child = parent / "new-receipts"

        with self.assertRaisesRegex(TaskFrontmatterError, "lacks exact empty owner custody"):
            vl.ensure_private_dir(child)

        self.assertEqual(0o2700, stat.S_IMODE(child.stat().st_mode))
        self.assertEqual([], list(child.iterdir()))

    def test_mkdir_open_gap_replacement_is_rejected_without_chmod(self) -> None:
        parent = self.base / "receipt-parent"
        parent.mkdir(mode=0o700)
        child = parent / "new-receipts"
        displaced = parent / "helper-created"
        real_open = vl.os.open
        injected = False

        def replace_before_open(
            path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
            flags: int,
            mode: int = 0o777,
            *,
            dir_fd: int | None = None,
        ) -> int:
            nonlocal injected
            if path == child.name and dir_fd is not None and not injected:
                injected = True
                child.rename(displaced)
                child.mkdir(mode=0o700)
                child.chmod(0o2700)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        with (
            patch.object(vl.os, "open", side_effect=replace_before_open),
            self.assertRaisesRegex(TaskFrontmatterError, "lacks exact empty owner custody"),
        ):
            vl.ensure_private_dir(child)

        self.assertTrue(injected)
        self.assertEqual(0o2700, stat.S_IMODE(child.stat().st_mode))
        self.assertEqual(0o700, stat.S_IMODE(displaced.stat().st_mode))

    def test_preexisting_setgid_receipt_directory_is_never_normalized(self) -> None:
        child = self.base / "existing-receipts"
        child.mkdir(mode=0o700)
        child.chmod(0o2700)

        with self.assertRaisesRegex(TaskFrontmatterError, "pre-existing owner-private"):
            vl.ensure_private_dir(child)

        self.assertEqual(0o2700, stat.S_IMODE(child.stat().st_mode))

    def test_private_handoff_rederives_manifest_queue_and_nonwritable_tree(self) -> None:
        handoff, manifest_digest = self.private_handoff()
        args = replace(self.args, private_handoff=handoff, private_handoff_manifest_sha256=manifest_digest)

        with patch.object(vl, "private_repository_identity", return_value={"handoff_commit": vl.SOURCE1383_HANDOFF_COMMIT}):
            custody = vl.private_handoff_custody(args)

        self.assertEqual(10, custody["file_count"])
        self.assertEqual(0, custody["writable_nodes"])
        self.assertEqual(manifest_digest, custody["manifest_sha256"])
        self.assertEqual(vl.QUEUE_OUTPUT_SHA256, custody["queue_output_sha256"])

    def test_private_handoff_rejects_one_writable_node(self) -> None:
        handoff, manifest_digest = self.private_handoff()
        candidate = handoff / "REVIEW.md"
        candidate.chmod(0o644)
        args = replace(self.args, private_handoff=handoff, private_handoff_manifest_sha256=manifest_digest)

        with (
            patch.object(vl, "private_repository_identity", return_value={"handoff_commit": vl.SOURCE1383_HANDOFF_COMMIT}),
            self.assertRaisesRegex(TaskFrontmatterError, "handoff REVIEW.md"),
        ):
            vl.private_handoff_custody(args)

    def test_private_repository_identity_reproduces_local_tracking_and_remote_refs(self) -> None:
        repository = self.base / "repository"
        remote = self.base / "remote.git"
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
        subprocess.run(["git", "init", "-b", "main", str(repository)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repository), "config", "user.name", "test"], check=True)
        subprocess.run(["git", "-C", str(repository), "config", "user.email", "test@example.invalid"], check=True)
        evidence = repository / "evidence.txt"
        evidence.write_text("evidence\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repository), "add", "evidence.txt"], check=True)
        subprocess.run(["git", "-C", str(repository), "commit", "-m", "evidence"], check=True, capture_output=True)
        evidence_commit = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        handoff = repository / "handoffs/source1383-source1347-20260903"
        handoff.mkdir(parents=True)
        (handoff / "packet.txt").write_text("packet\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repository), "add", str(handoff.relative_to(repository))], check=True)
        subprocess.run(["git", "-C", str(repository), "commit", "-m", "handoff"], check=True, capture_output=True)
        handoff_commit = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        subprocess.run(["git", "-C", str(repository), "remote", "add", "origin", str(remote)], check=True)
        subprocess.run(["git", "-C", str(repository), "push", "-u", "origin", "main"], check=True, capture_output=True)

        with (
            patch.object(vl, "PRIVATE_REPOSITORY", repository),
            patch.object(vl, "PRIVATE_HANDOFF", handoff),
            patch.object(vl, "SOURCE1347_EVIDENCE_COMMIT", evidence_commit),
            patch.object(vl, "SOURCE1383_HANDOFF_COMMIT", handoff_commit),
        ):
            identity = vl.private_repository_identity()

        self.assertEqual(handoff_commit, identity["head"])
        self.assertEqual(handoff_commit, identity["origin_main"])
        self.assertEqual(handoff_commit, identity["remote_main"])
        self.assertEqual(evidence_commit, identity["source1347_evidence_commit"])

    def test_bound_source1376_chain_revalidation_rejects_artifact_drift(self) -> None:
        source_entry = {"task": vl.SOURCE_REF, "sha256": "1" * 64}
        manager_entry = {"task": vl.MANAGER_REF, "sha256": "2" * 64}
        marker_binding: dict[str, object] = {"initial_markdown_inventory": [source_entry, manager_entry]}
        packet: dict[str, object] = {
            "schema": "omo-source1376-execution-packet/v1",
            "destination": {"sha256": "3" * 64},
        }
        anchors: dict[str, dict[str, object]] = {
            "marker_binding": {"sha256": "4" * 64},
            "marker_approval": {"sha256": "5" * 64},
            "execution_packet": {"sha256": "6" * 64},
            "supplemental_packet": {"sha256": "7" * 64},
        }
        binding: dict[str, object] = {
            "source1376_chain": {
                **anchors,
                "source_and_manager_pre_handoff": {vl.SOURCE_REF: source_entry, vl.MANAGER_REF: manager_entry},
                "completed_destination_sha256": "3" * 64,
                "packet_schema": packet["schema"],
            }
        }
        path_to_name = {
            self.args.marker_binding: "marker_binding",
            self.args.marker_approval: "marker_approval",
            self.args.source1376_packet: "execution_packet",
            self.args.source1376_envelope: "supplemental_packet",
        }

        def current_anchor(path: Path, _modes: frozenset[int], _label: str) -> dict[str, object]:
            name = path_to_name[path]
            return {"sha256": "8" * 64} if name == "execution_packet" else anchors[name]

        with (
            patch.object(vl, "validate_source1376_chain", return_value=(marker_binding, {}, packet)),
            patch.object(vl, "file_anchor", side_effect=current_anchor),
            self.assertRaisesRegex(TaskFrontmatterError, "artifact custody changed"),
        ):
            vl.validate_bound_source1376_chain(self.args, binding)

    def test_run_orders_both_reviews_before_private_parent_closure(self) -> None:
        binding: dict[str, object] = {"schema": vl.BINDING_SCHEMA}
        events: list[str] = []

        def close_role(
            _args: vl.Args,
            _binding: dict[str, object],
            _digest: str,
            _approval: bytes,
            role: vl.Role,
            _markdown: tuple[Path, ...],
        ) -> dict[str, object]:
            events.append(f"close-{role.name}")
            return {}

        def review_artifact(
            _args: vl.Args,
            _binding: dict[str, object],
            _digest: str,
            _path: Path,
            _approval_path: Path,
            schema: str,
            _scope: str,
            _body: dict[str, object],
        ) -> tuple[dict[str, object], str, bytes]:
            label = "stage" if schema == vl.STAGE_ONE_SCHEMA else "branch"
            events.append(f"review-{label}")
            return {"schema": schema}, label[0] * 64, label.encode()

        with (
            patch.object(vl, "validate_source1376_chain", return_value=({}, {}, {})),
            patch.object(shutdown, "markdown_paths", return_value=()),
            patch.object(vl, "load_binding", return_value=(binding, "a" * 64, b"initial")),
            patch.object(vl, "validate_binding_unmutated"),
            patch.object(vl, "commit_transfer_locked", side_effect=lambda *_args: events.append("transfer") or {}),
            patch.object(vl, "close_role_locked", side_effect=close_role),
            patch.object(vl, "stage_one_body", side_effect=lambda *_args: events.append("stage-body") or {"schema": vl.STAGE_ONE_SCHEMA}),
            patch.object(vl, "reviewed_artifact", side_effect=review_artifact),
            patch.object(vl, "dispose_plan_and_record_parent_locked", side_effect=lambda *_args: events.append("dispose-plan") or {}),
            patch.object(vl, "branch_final_body", side_effect=lambda *_args: events.append("branch-body") or {"schema": vl.BRANCH_PACKET_SCHEMA}),
            patch.object(vl, "build_packet_locked", side_effect=lambda *_args: events.append("packet")),
        ):
            vl.run_locked(self.args, False)

        self.assertEqual(
            [
                "transfer",
                "close-source_worker",
                "stage-body",
                "review-stage",
                "dispose-plan",
                "close-private_manager",
                "branch-body",
                "review-branch",
                "packet",
            ],
            events,
        )

    def test_reviewed_artifact_drift_blocks_every_later_transition(self) -> None:
        for drift_after in ("review-stage", "review-branch"):
            with self.subTest(drift_after=drift_after):
                binding: dict[str, object] = {"schema": vl.BINDING_SCHEMA}
                events: list[str] = []

                def validate(*_args: object, **_kwargs: object) -> None:
                    events.append("validate")
                    if drift_after in events:
                        raise TaskFrontmatterError("injected protected-custody drift")

                def close_role(
                    _args: vl.Args,
                    _binding: dict[str, object],
                    _digest: str,
                    _approval: bytes,
                    role: vl.Role,
                    _markdown: tuple[Path, ...],
                ) -> dict[str, object]:
                    events.append(f"close-{role.name}")
                    return {}

                def review_artifact(
                    _args: vl.Args,
                    _binding: dict[str, object],
                    _digest: str,
                    _path: Path,
                    _approval_path: Path,
                    schema: str,
                    _scope: str,
                    _body: dict[str, object],
                ) -> tuple[dict[str, object], str, bytes]:
                    label = "stage" if schema == vl.STAGE_ONE_SCHEMA else "branch"
                    events.append(f"review-{label}")
                    return {"schema": schema}, label[0] * 64, label.encode()

                with (
                    patch.object(vl, "validate_source1376_chain", return_value=({}, {}, {})),
                    patch.object(shutdown, "markdown_paths", return_value=()),
                    patch.object(vl, "load_binding", return_value=(binding, "a" * 64, b"initial")),
                    patch.object(vl, "validate_binding_unmutated", side_effect=validate),
                    patch.object(vl, "commit_transfer_locked", side_effect=lambda *_args: events.append("transfer") or {}),
                    patch.object(vl, "close_role_locked", side_effect=close_role),
                    patch.object(vl, "stage_one_body", return_value={"schema": vl.STAGE_ONE_SCHEMA}),
                    patch.object(vl, "reviewed_artifact", side_effect=review_artifact),
                    patch.object(vl, "dispose_plan_and_record_parent_locked", side_effect=lambda *_args: events.append("dispose-plan") or {}),
                    patch.object(vl, "branch_final_body", return_value={"schema": vl.BRANCH_PACKET_SCHEMA}),
                    patch.object(vl, "build_packet_locked", side_effect=lambda *_args: events.append("packet")),
                    self.assertRaisesRegex(TaskFrontmatterError, "injected protected-custody drift"),
                ):
                    vl.run_locked(self.args, False)

                if drift_after == "review-stage":
                    self.assertNotIn("dispose-plan", events)
                    self.assertNotIn("close-private_manager", events)
                self.assertNotIn("close-amh_root", events)
                self.assertNotIn("packet", events)

    def test_parse_rejects_packet_alias_with_internal_receipt(self) -> None:
        external = self.base
        argv = [
            "--root",
            str(self.root),
            "--authority",
            str(self.root / vl.AUTHORITY_REF),
            "--private-handoff",
            str(vl.PRIVATE_HANDOFF),
            "--private-handoff-manifest-sha256",
            vl.PRIVATE_HANDOFF_MANIFEST_SHA256,
            "--marker-binding",
            str(external / "marker.json"),
            "--marker-binding-sha256",
            "1" * 64,
            "--marker-approval",
            str(external / "marker-approval.json"),
            "--marker-approval-sha256",
            "2" * 64,
            "--source1376-packet",
            str(external / "source1376.json"),
            "--source1376-packet-sha256",
            "3" * 64,
            "--source1376-envelope",
            str(external / "source1376-envelope.json"),
            "--source1376-envelope-sha256",
            "4" * 64,
            "--prepared-binding",
            str(external / "binding.json"),
            "--review-approval-output",
            str(external / "approval.json"),
            "--reviewed-handoff",
            "--receipt-dir",
            str(self.receipts),
            "--packet-output",
            str(vl.close_receipt_path(self.args, vl.ROLE_BY_NAME["source_worker"])),
        ]

        with self.assertRaises(SystemExit):
            vl.parse_args(argv)

    def test_reviewed_stage_is_recorded_before_exact_plan_disposal(self) -> None:
        repository = self.base / "private-repository"
        repository.mkdir()
        subprocess.run(["git", "init", "-b", "main", str(repository)], check=True, capture_output=True)
        plan = repository / "PLAN-vl-source1383-closure.md"
        plan_text = "temporary private-manager closure plan\n"
        plan.write_text(plan_text, encoding="utf-8")
        manager_text = task_text(
            status="long_running",
            target=vl.MANAGER_TARGET,
            manager=vl.VL_ROOT_TARGET,
            is_manager=True,
        )
        manager = self.write(vl.MANAGER_REF, manager_text)
        plan_digest = hashlib.sha256(plan_text.encode()).hexdigest()
        stage_digest = "7" * 64
        initial_approval = b"initial approval"
        stage_approval = b"stage approval"

        with (
            patch.object(vl, "PRIVATE_REPOSITORY", repository),
            patch.object(vl, "TEMPORARY_PLAN", plan),
            patch.object(vl, "TEMPORARY_PLAN_SHA256", plan_digest),
            patch.object(vl, "validate_binding_unmutated"),
        ):
            plan_anchor = vl.temporary_plan_custody()
            binding: dict[str, object] = {
                "roles": {vl.MANAGER_REF: task_record(manager_text, vl.MANAGER_REF, "%92")},
                "temporary_manager_plan": plan_anchor,
            }
            with shutdown.root_membership_lock(self.root):
                with ExitStack() as locks:
                    for path in sorted(
                        (
                            manager,
                            plan,
                            vl.disposed_plan_path(self.args),
                            vl.plan_disposal_journal_path(self.args),
                            vl.plan_disposal_receipt_path(self.args),
                        )
                    ):
                        locks.enter_context(shutdown.task_file_lock(path))
                    receipt = vl.dispose_plan_and_record_parent_locked(
                        self.args,
                        binding,
                        "a" * 64,
                        initial_approval,
                        stage_digest,
                        stage_approval,
                        (manager,),
                    )

        self.assertFalse(plan.exists())
        self.assertEqual(plan_text, vl.disposed_plan_path(self.args).read_text(encoding="utf-8"))
        recorded_plan = cast(dict[str, object], receipt["temporary_plan"])
        self.assertEqual(plan_text, recorded_plan["full_text"])
        manager_after = manager.read_text(encoding="utf-8")
        self.assertIn(stage_digest, manager_after)
        self.assertEqual((), shutdown.require_v1_metadata(manager_after).pending_task_items)

    def test_plan_recovery_rejects_newly_tracked_source_before_parent_update(self) -> None:
        repository = self.base / "private-repository"
        repository.mkdir()
        subprocess.run(["git", "init", "-b", "main", str(repository)], check=True, capture_output=True)
        plan = repository / "PLAN-vl-source1383-closure.md"
        plan_text = "temporary private-manager closure plan\n"
        plan.write_text(plan_text, encoding="utf-8")
        manager_text = task_text(
            status="long_running",
            target=vl.MANAGER_TARGET,
            manager=vl.VL_ROOT_TARGET,
            is_manager=True,
        )
        manager = self.write(vl.MANAGER_REF, manager_text)
        plan_digest = hashlib.sha256(plan_text.encode()).hexdigest()
        binding: dict[str, object]

        with (
            patch.object(vl, "PRIVATE_REPOSITORY", repository),
            patch.object(vl, "TEMPORARY_PLAN", plan),
            patch.object(vl, "TEMPORARY_PLAN_SHA256", plan_digest),
            patch.object(vl, "validate_binding_unmutated"),
        ):
            binding = {
                "roles": {vl.MANAGER_REF: task_record(manager_text, vl.MANAGER_REF, "%92")},
                "temporary_manager_plan": vl.temporary_plan_custody(),
            }
            locked_paths = (
                manager,
                plan,
                vl.disposed_plan_path(self.args),
                vl.plan_disposal_journal_path(self.args),
                vl.plan_disposal_receipt_path(self.args),
            )
            with (
                patch.object(vl, "rename_no_replace", side_effect=RuntimeError("simulated crash before custody move")),
                shutdown.root_membership_lock(self.root),
                ExitStack() as locks,
            ):
                for path in sorted(locked_paths):
                    locks.enter_context(shutdown.task_file_lock(path))
                with self.assertRaisesRegex(RuntimeError, "simulated crash"):
                    vl.dispose_plan_and_record_parent_locked(
                        self.args,
                        binding,
                        "a" * 64,
                        b"initial approval",
                        "7" * 64,
                        b"stage approval",
                        (manager,),
                    )
            subprocess.run(["git", "-C", str(repository), "add", plan.name], check=True)
            with shutdown.root_membership_lock(self.root), ExitStack() as locks:
                for path in sorted(locked_paths):
                    locks.enter_context(shutdown.task_file_lock(path))
                with self.assertRaisesRegex(TaskFrontmatterError, "untracked"):
                    vl.dispose_plan_and_record_parent_locked(
                        self.args,
                        binding,
                        "a" * 64,
                        b"initial approval",
                        "7" * 64,
                        b"stage approval",
                        (manager,),
                    )

        self.assertEqual(manager_text, manager.read_text(encoding="utf-8"))
        self.assertTrue(plan.exists())
        self.assertFalse(vl.disposed_plan_path(self.args).exists())
        self.assertFalse(vl.plan_disposal_receipt_path(self.args).exists())

    def test_native_index_exclusion_blocks_git_add_without_plan_mutation(self) -> None:
        repository = self.base / "private-repository"
        repository.mkdir()
        subprocess.run(["git", "init", "-b", "main", str(repository)], check=True, capture_output=True)
        plan = repository / "PLAN-vl-source1383-closure.md"
        plan_text = "temporary private-manager closure plan\n"
        plan.write_text(plan_text, encoding="utf-8")

        with patch.object(vl, "PRIVATE_REPOSITORY", repository), vl.git_index_exclusion("9" * 64):
            add = subprocess.run(
                ["git", "-C", str(repository), "add", plan.name],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(0, add.returncode)

        status = subprocess.run(
            ["git", "-C", str(repository), "status", "--porcelain=v1", "--untracked-files=all", "--", plan.name],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        self.assertEqual(f"?? {plan.name}\n", status)
        self.assertEqual(plan_text, plan.read_text(encoding="utf-8"))
        self.assertFalse((repository / ".git/index.lock").exists())

    def test_root_close_rejects_active_protected_hamh_dependency(self) -> None:
        root_text = task_text(status="long_running", target=vl.AMH_ROOT_TARGET, manager="wl:4", is_manager=True)
        hamh_text = task_text(status="long_running", target=vl.HUMAN_TARGET, manager=vl.AMH_ROOT_TARGET, is_manager=False, items=("human",))
        external_text = task_text(
            status="blocked",
            target="agent_managers:4",
            manager=vl.AMH_ROOT_TARGET,
            is_manager=True,
            blocked_on="protected external survivor",
        )
        root_path = self.write(vl.AMH_ROOT_REF, root_text)
        hamh_path = self.write("202608/amh_human_agent.md", hamh_text)
        external_path = self.write("amh_parity_mgr.md", external_text)
        binding: dict[str, object] = {
            "protected_hamh": {"task": "202608/amh_human_agent.md"},
            "protected_source1376_external_survivors": [{"task": "amh_parity_mgr.md", "manager_target": vl.AMH_ROOT_TARGET, "status": "blocked"}],
        }
        markdown = tuple(sorted((root_path, hamh_path, external_path)))

        with self.assertRaisesRegex(TaskFrontmatterError, "protected hamh:1 lacks exact Human closure authority"):
            vl.validate_role_close_preconditions(self.args, binding, vl.ROLE_BY_NAME["amh_root"], markdown)

        intruder = self.write(
            "intruder.md",
            task_text(status="running", target="agent_managers:99", manager=vl.AMH_ROOT_TARGET, is_manager=False),
        )
        with self.assertRaisesRegex(TaskFrontmatterError, "outside the protected"):
            vl.validate_role_close_preconditions(
                self.args,
                binding,
                vl.ROLE_BY_NAME["amh_root"],
                tuple(sorted((*markdown, intruder))),
            )

    def test_root_close_rejects_malformed_manager_child_claim(self) -> None:
        root_text = task_text(status="long_running", target=vl.AMH_ROOT_TARGET, manager="wl:4", is_manager=True)
        hamh_text = task_text(status="long_running", target=vl.HUMAN_TARGET, manager=vl.AMH_ROOT_TARGET, is_manager=False, items=("human",))
        root_path = self.write(vl.AMH_ROOT_REF, root_text)
        hamh_path = self.write("202608/amh_human_agent.md", hamh_text)
        malformed = self.write(
            "malformed-child.md",
            "---\nversion: invalid\nstatus: running\nrunat: agent_managers:99\nmanagerat: amh:1\nis_manager: false\n---\n",
        )
        binding: dict[str, object] = {
            "protected_hamh": {"task": "202608/amh_human_agent.md"},
            "protected_source1376_external_survivors": [],
        }

        with self.assertRaisesRegex(TaskFrontmatterError, "malformed record claims a child"):
            vl.validate_role_close_preconditions(
                self.args,
                binding,
                vl.ROLE_BY_NAME["amh_root"],
                tuple(sorted((root_path, hamh_path, malformed))),
            )

    def test_actual_transfer_completes_under_real_held_locks_before_timeout(self) -> None:
        source_text, destination_text, source, destination = self.source_and_destination()
        markdown = tuple(sorted((source, destination)))
        binding: dict[str, object] = {
            "roles": {
                vl.SOURCE_REF: task_record(source_text, vl.SOURCE_REF),
                vl.DESTINATION_REF: task_record(destination_text, vl.DESTINATION_REF),
            }
        }
        prior_handler = signal.getsignal(signal.SIGALRM)

        def expired(_signum: int, _frame: object) -> None:
            raise TimeoutError("real held-lock transfer self-blocked")

        signal.signal(signal.SIGALRM, expired)
        signal.alarm(3)
        try:
            with shutdown.root_membership_lock(self.root):
                with ExitStack() as locks:
                    for path in sorted((source, destination, vl.transfer_journal_path(self.args), vl.transfer_receipt_path(self.args))):
                        locks.enter_context(shutdown.task_file_lock(path))
                    receipt = vl.commit_transfer_locked(self.args, binding, "a" * 64, b"approval", markdown)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, prior_handler)
        self.assertEqual(list(vl.SOURCE_ITEMS), receipt["items"])
        self.assertEqual((), shutdown.require_v1_metadata(source.read_text(encoding="utf-8")).pending_task_items)
        self.assertEqual((shutdown.AUTHORITY_TEXT, *vl.SOURCE_ITEMS), shutdown.require_v1_metadata(destination.read_text(encoding="utf-8")).pending_task_items)

    def test_actual_close_completes_under_real_held_locks_before_timeout(self) -> None:
        source_text, destination_text, source, destination = self.source_and_destination()
        todo = self.write("TODO.md", f"current:\n{vl.SOURCE_REF} {vl.SOURCE_TARGET}\nprevious:\n")
        markdown = tuple(sorted((source, destination)))
        binding: dict[str, object] = {
            "roles": {
                vl.SOURCE_REF: task_record(source_text, vl.SOURCE_REF, "%91"),
                vl.DESTINATION_REF: task_record(destination_text, vl.DESTINATION_REF),
            }
        }
        _ = vl.commit_transfer_locked(self.args, binding, "a" * 64, b"approval", markdown)
        pane_live = True

        def exact_pane(target: str) -> str:
            if target in {vl.SOURCE_TARGET, "%91"} and pane_live:
                return "%91"
            return ""

        def stopped(_args: vl.Args, _role: vl.Role, _pane_id: str) -> str:
            nonlocal pane_live
            pane_live = False
            return "01a00000-0000-7000-8000-000000000001"

        prior_handler = signal.getsignal(signal.SIGALRM)

        def expired(_signum: int, _frame: object) -> None:
            raise TimeoutError("real held-lock close self-blocked")

        signal.signal(signal.SIGALRM, expired)
        signal.alarm(3)
        try:
            with (
                patch.object(shutdown, "exact_pane_id", side_effect=exact_pane),
                patch.object(vl, "stop_bound_target", side_effect=stopped),
                patch.object(vl, "validate_binding_unmutated"),
                shutdown.root_membership_lock(self.root),
                ExitStack() as locks,
            ):
                for path in sorted((source, destination, todo, vl.close_journal_path(self.args, vl.ROLES[0]), vl.close_receipt_path(self.args, vl.ROLES[0]))):
                    locks.enter_context(shutdown.task_file_lock(path))
                receipt = vl.close_role_locked(self.args, binding, "a" * 64, b"approval", vl.ROLES[0], markdown)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, prior_handler)
        self.assertEqual("source_worker", receipt["role"])
        self.assertEqual("done", shutdown.require_v1_metadata(source.read_text(encoding="utf-8")).status)
        self.assertEqual(("previous",), shutdown.task_row_sections(self.root, source))


if __name__ == "__main__":
    unittest.main()
