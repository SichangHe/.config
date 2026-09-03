from __future__ import annotations

import hashlib
import base64
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from omo_manager import omo_source1376_row06_prepare as row06_prepare
from omo_manager import omo_source1376_shutdown as shutdown
from omo_manager.omo_agent_status import parse_task_metadata


def task_text(
    runat: str,
    items: tuple[str, ...] = (),
    *,
    status: str = "blocked",
    is_manager: bool = False,
    managerat: str = "mgr:1",
    blocked_on: str = "parked",
) -> str:
    lines = [
        "---",
        "version: v1.0.0",
        f"status: {status}",
        *([f"blocked_on: {blocked_on}"] if status == "blocked" else []),
        f"runat: {runat}",
        "tool: codex",
        f"managerat: {managerat}",
        f"is_manager: {str(is_manager).lower()}",
    ]
    if items:
        lines.extend(("pending_task_items:", *(f"  - {item}" for item in items)))
    else:
        lines.append("pending_task_items: []")
    lines.extend(("---", f"body for {runat}"))
    return "\n".join(lines) + "\n"


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def row(row_id: str, task_ref: str, text: str, *, transfer: str = "HOLD-PFX") -> shutdown.PlanRow:
    metadata = parse_task_metadata(text, Path("/tmp"))
    assert metadata is not None
    return shutdown.PlanRow(
        row_id=row_id,
        task_ref=task_ref,
        status=metadata.status,
        is_manager=metadata.is_manager,
        runat=metadata.runat,
        managerat=metadata.managerat,
        n_items=len(metadata.pending_task_items),
        task_sha256=digest(text),
        queue_sha256=shutdown.queue_sha256(metadata.pending_task_items),
        transfer=transfer,
        flags=(),
    )


class Source1376ShutdownTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.receipts = self.root / "receipts"
        self.receipts.mkdir(mode=0o700)
        self.plan = self.root / "plan.txt"
        self.plan.write_text("plan\n", encoding="utf-8")
        self.binding = self.root / "binding.json"
        self.binding.write_text("{}\n", encoding="utf-8")
        self.authority = self.root / "authority.txt"
        self.authority.write_text("authority\n", encoding="utf-8")
        self.packet = self.root.parent / f"{self.root.name}-packet.json"
        self.addCleanup(self.packet.unlink, missing_ok=True)
        self.prepared = self.root.parent / f"{self.root.name}-prepared.json"
        self.addCleanup(self.prepared.unlink, missing_ok=True)
        self.approval = self.root.parent / f"{self.root.name}-review-approval.json"
        self.addCleanup(self.approval.unlink, missing_ok=True)
        self.args = shutdown.Args(self.root, self.plan, self.binding, self.authority, self.receipts, self.packet)
        self.escrow_guard = patch.object(shutdown, "validate_escrow_custody_locked")
        self.escrow_guard.start()
        self.addCleanup(self.escrow_guard.stop)

    def write_todo(self, rows: tuple[tuple[str, str], ...]) -> None:
        values = "\n".join(f"{task_ref} {target}" for task_ref, target in rows)
        (self.root / "TODO.md").write_text(
            f"current:\n{values}\n\nhuman pending:\n\nlow priority:\n\nprevious:\n",
            encoding="utf-8",
        )

    def destination(self) -> str:
        text = task_text(
            "cedit:15",
            (shutdown.AUTHORITY_TEXT,),
            status="long_running",
            is_manager=True,
            managerat="wl:4",
            blocked_on="",
        )
        (self.root / shutdown.DESTINATION_REF).write_text(text, encoding="utf-8")
        return text

    def prepared_args(self, digest_value: str = "", *, prepare: bool, reviewed_handoff: bool = False) -> shutdown.Args:
        return shutdown.Args(
            self.root,
            self.plan,
            self.binding,
            self.authority,
            self.receipts,
            self.packet,
            self.prepared,
            digest_value,
            prepare,
            reviewed_handoff,
            self.approval,
        )

    def publish_small_prepared_binding(
        self,
        source_text: str,
        current_source_text: str,
        destination_text: str,
        current_destination_text: str,
    ) -> tuple[dict[str, shutdown.PlanRow], str]:
        source = self.root / "source.md"
        source.write_text(current_source_text, encoding="utf-8")
        (self.root / shutdown.DESTINATION_REF).write_text(current_destination_text, encoding="utf-8")
        self.write_todo((("source.md", "agent_managers:1"), (shutdown.DESTINATION_REF, "cedit:15")))
        rows = {"01": row("01", "source.md", source_text)}
        with (
            patch.object(shutdown, "DESTINATION_INITIAL_SHA256", digest(destination_text)),
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "load_plan", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "source1352_anchor", return_value={"sha256": "1" * 64, "resent": False}),
            patch.object(shutdown, "transfer_schedule", return_value=(("01",),)),
        ):
            path, prepared_digest = shutdown.publish_prepared_binding(self.prepared_args(prepare=True))
        self.assertEqual(self.prepared, path)
        self.write_test_approval(prepared_digest)
        return rows, prepared_digest

    def write_test_approval(self, prepared_digest: str) -> None:
        document = json.loads(self.prepared.read_text(encoding="utf-8"))
        unsigned = shutdown.review_approval_unsigned(
            self.prepared_args(prepared_digest, prepare=False),
            self.prepared,
            prepared_digest,
            document,
        )
        shutdown.write_private_json(
            self.approval,
            {**unsigned, "signature": base64.b64encode(b"test-signature".ljust(64, b"\0")).decode("ascii")},
            final=True,
        )

    def test_loads_exact_immutable_plan(self) -> None:
        rows = shutdown.load_plan(Path("/ssd1/sichangheagent/amh1376-transfer-plan-20260902.md"))
        self.assertEqual(84, len(rows))
        self.assertEqual("202608/amh1232_term_eval.md", rows["17"].task_ref)

    def test_loads_exact_supplemental_execution_binding(self) -> None:
        rows = shutdown.load_execution_rows(shutdown.PLAN_PATH, shutdown.EXECUTION_BINDING_PATH)
        self.assertEqual(84, len(rows))
        self.assertEqual("done", rows["29"].status)
        self.assertEqual(shutdown.ROW29_CURRENT_SHA256, rows["29"].task_sha256)
        self.assertEqual(
            "ebd60e85d87ae6c7fca6280ee8988c990becbb8027c7b22b5ac5f64a5f02619b",
            shutdown.DESTINATION_INITIAL_SHA256,
        )

    def test_review_signature_verifier_accepts_valid_ed25519_signature(self) -> None:
        private_key = self.root / "reviewer-private.pem"
        public_key = self.root / "reviewer-public.pem"
        message = self.root / "review-message.json"
        signature = self.root / "review-message.sig"
        message_payload = b'{"review":"independent","verdict":"PASS"}\n'
        message.write_bytes(message_payload)
        subprocess.run(
            ("/usr/bin/openssl", "genpkey", "-algorithm", "Ed25519", "-out", str(private_key)),
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ("/usr/bin/openssl", "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)),
            check=True,
            capture_output=True,
        )
        subprocess.run(
            (
                "/usr/bin/openssl",
                "pkeyutl",
                "-sign",
                "-inkey",
                str(private_key),
                "-rawin",
                "-in",
                str(message),
                "-out",
                str(signature),
            ),
            check=True,
            capture_output=True,
        )
        public_payload = public_key.read_bytes()
        with (
            patch.object(shutdown, "REVIEWER_PUBLIC_KEY_PEM", public_payload),
            patch.object(shutdown, "REVIEWER_PUBLIC_KEY_SHA256", hashlib.sha256(public_payload).hexdigest()),
        ):
            shutdown.verify_review_signature(message_payload, signature.read_bytes())

    def test_new_or_existing_setgid_receipt_directory_is_never_normalized(self) -> None:
        new_path = self.root / "new-receipts"
        real_mkdir = os.mkdir

        def inherited_setgid(path: str, mode: int = 0o777, *, dir_fd: int | None = None) -> None:
            real_mkdir(path, mode, dir_fd=dir_fd)
            os.chmod(path, 0o2700, dir_fd=dir_fd)

        with (
            patch.object(os, "mkdir", side_effect=inherited_setgid),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "inherited setgid is not normalized"),
        ):
            shutdown.ensure_private_dir(new_path)
        self.assertEqual(0o2700, stat.S_IMODE(new_path.stat().st_mode))

        existing = self.root / "existing-receipts"
        existing.mkdir(mode=0o700)
        os.chmod(existing, 0o2700)
        with self.assertRaisesRegex(shutdown.TaskFrontmatterError, "0700"):
            shutdown.ensure_private_dir(existing)
        self.assertEqual(0o2700, stat.S_IMODE(existing.stat().st_mode))

    def test_new_receipt_directory_replacement_before_normalization_is_rejected(self) -> None:
        path = self.root / "racy-receipts"
        displaced = self.root / "displaced-receipts"
        real_stat = os.stat
        replaced = False

        def replace_before_named_stat(name: object, *args: object, **kwargs: object) -> os.stat_result:
            nonlocal replaced
            dir_fd = kwargs.get("dir_fd")
            if name == path.name and isinstance(dir_fd, int) and not replaced:
                os.rename(path.name, displaced.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                os.mkdir(path.name, mode=0o700, dir_fd=dir_fd)
                replaced = True
            return real_stat(name, *args, **kwargs)  # type: ignore[arg-type]

        with (
            patch.object(os, "stat", side_effect=replace_before_named_stat),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "exact custody"),
        ):
            shutdown.ensure_private_dir(path)

        self.assertTrue(replaced)
        self.assertTrue(path.is_dir())
        self.assertTrue(displaced.is_dir())

    def test_new_setgid_replacement_before_open_is_rejected_without_chmod(self) -> None:
        path = self.root / "preopen-racy-receipts"
        displaced = self.root / "preopen-displaced-receipts"
        real_open = os.open
        replaced = False

        def replace_before_child_open(name: object, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
            nonlocal replaced
            if name == path.name and isinstance(dir_fd, int) and not replaced:
                os.rename(path.name, displaced.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                os.mkdir(path.name, mode=0o700, dir_fd=dir_fd)
                os.chmod(path.name, 0o2700, dir_fd=dir_fd)
                replaced = True
            return real_open(name, flags, mode, dir_fd=dir_fd)  # type: ignore[arg-type]

        with (
            patch.object(os, "open", side_effect=replace_before_child_open),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "inherited setgid is not normalized"),
        ):
            shutdown.ensure_private_dir(path)

        self.assertTrue(replaced)
        self.assertEqual(0o2700, stat.S_IMODE(path.stat().st_mode))
        self.assertEqual(0o700, stat.S_IMODE(displaced.stat().st_mode))

    def test_prepared_binding_records_locked_row_and_destination_drift_without_mutation(self) -> None:
        source_text = task_text("agent_managers:1", ("move me",))
        source_current = source_text + "evidence appended after prior binding\n"
        destination_text = task_text(
            "cedit:15",
            (shutdown.AUTHORITY_TEXT,),
            status="long_running",
            is_manager=True,
            managerat="wl:4",
            blocked_on="",
        )
        destination_current = destination_text + "coordinator report evidence\n"
        _rows, prepared_digest = self.publish_small_prepared_binding(
            source_text,
            source_current,
            destination_text,
            destination_current,
        )

        self.assertEqual(prepared_digest, digest(self.prepared.read_text(encoding="utf-8")))
        self.assertEqual(0o444, stat.S_IMODE(self.prepared.stat().st_mode))
        document = json.loads(self.prepared.read_text(encoding="utf-8"))
        self.assertEqual(shutdown.PREPARED_BINDING_SCHEMA, document["schema"])
        self.assertEqual(digest(source_text), document["rows"][0]["planned_sha256"])
        self.assertEqual(digest(source_text), document["rows"][0]["prior_bound_sha256"])
        self.assertEqual(digest(source_current), document["rows"][0]["current_sha256"])
        self.assertEqual(["move me"], document["rows"][0]["pending_items"])
        self.assertEqual("parked", document["rows"][0]["blocked_on"])
        self.assertEqual(digest(destination_text), document["destination"]["prior_bound_sha256"])
        self.assertEqual(digest(destination_current), document["destination"]["current_sha256"])
        self.assertEqual(["row", "destination"], [entry["kind"] for entry in document["drifts"]])
        self.assertEqual([shutdown.TRANSFER_JOURNAL, shutdown.LEGACY_TRANSFER_JOURNAL], document["recovery_records_absent"])
        self.assertEqual(source_current, (self.root / "source.md").read_text(encoding="utf-8"))
        self.assertEqual(destination_current, (self.root / shutdown.DESTINATION_REF).read_text(encoding="utf-8"))
        self.assertEqual([], list(self.receipts.iterdir()))

    def test_prepared_binding_rejects_dangling_legacy_transfer_recovery_entry(self) -> None:
        source_text = task_text("agent_managers:1", ("move me",))
        (self.root / "source.md").write_text(source_text, encoding="utf-8")
        destination_text = self.destination()
        self.write_todo((("source.md", "agent_managers:1"), (shutdown.DESTINATION_REF, "cedit:15")))
        (self.root / shutdown.LEGACY_TRANSFER_JOURNAL).symlink_to(self.root / "missing-legacy-target")
        rows = {"01": row("01", "source.md", source_text)}

        with (
            patch.object(shutdown, "DESTINATION_INITIAL_SHA256", digest(destination_text)),
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "load_plan", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "source1352_anchor", return_value={"sha256": "1" * 64, "resent": False}),
            patch.object(shutdown, "transfer_schedule", return_value=(("01",),)),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "legacy closure-transfer"),
        ):
            shutdown.publish_prepared_binding(self.prepared_args(prepare=True))

        self.assertFalse(self.prepared.exists())
        self.assertEqual([], list(self.receipts.iterdir()))

    def test_transfers_historical_nonblocked_queue_and_recovers_partial_write(self) -> None:
        source_text = task_text(
            "agent_managers:1",
            ("first", "second"),
            status="long_running",
            is_manager=True,
            managerat="amh:1",
            blocked_on="",
        )
        source = self.root / "source.md"
        source.write_text(source_text, encoding="utf-8")
        destination_text = self.destination()
        self.write_todo((("source.md", "agent_managers:1"), (shutdown.DESTINATION_REF, "cedit:15")))
        rows = {"01": row("01", "source.md", source_text)}
        real_replace = shutdown.replace_if_unchanged_locked
        calls = 0

        def interrupt_second(path: Path, text: str, before: object) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise KeyboardInterrupt
            real_replace(path, text, before)  # type: ignore[arg-type]

        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "replace_if_unchanged_locked", side_effect=interrupt_second),
            self.assertRaises(KeyboardInterrupt),
        ):
            shutdown.transfer_rows(self.args, rows, ("01",), digest(destination_text))

        self.assertTrue((self.root / shutdown.TRANSFER_JOURNAL).is_file())
        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
        ):
            receipt = shutdown.transfer_rows(self.args, rows, ("01",), digest(destination_text))

        self.assertFalse((self.root / shutdown.TRANSFER_JOURNAL).exists())
        source_metadata = parse_task_metadata(source.read_text(encoding="utf-8"), self.root)
        destination_metadata = parse_task_metadata((self.root / shutdown.DESTINATION_REF).read_text(encoding="utf-8"), self.root)
        assert source_metadata is not None
        assert destination_metadata is not None
        self.assertEqual("blocked", source_metadata.status)
        self.assertEqual((), source_metadata.pending_task_items)
        self.assertEqual((shutdown.AUTHORITY_TEXT, "first", "second"), destination_metadata.pending_task_items)
        self.assertEqual(["01"], receipt["rows"])

    def test_first_transfer_revalidates_and_commits_under_complete_prepared_lock_set(self) -> None:
        source_text = task_text("agent_managers:1", ("move me",))
        source_current = source_text + "reviewed evidence\n"
        destination_text = task_text(
            "cedit:15",
            (shutdown.AUTHORITY_TEXT,),
            status="long_running",
            is_manager=True,
            managerat="wl:4",
            blocked_on="",
        )
        destination_current = destination_text + "reviewed coordinator evidence\n"
        rows, prepared_digest = self.publish_small_prepared_binding(
            source_text,
            source_current,
            destination_text,
            destination_current,
        )
        args = self.prepared_args(prepared_digest, prepare=False)
        active_files: set[Path] = set()
        membership = False
        real_validate = shutdown.validate_prepared_snapshot_locked
        real_finish = shutdown.finish_transfer_journal_locked

        @contextmanager
        def membership_lock(_root: Path):
            nonlocal membership
            membership = True
            try:
                yield
            finally:
                membership = False

        @contextmanager
        def file_lock(path: Path):
            resolved = path.resolve()
            active_files.add(resolved)
            try:
                yield
            finally:
                active_files.remove(resolved)

        def assert_snapshot_locked(
            locked_args: shutdown.Args,
            locked_rows: dict[str, shutdown.PlanRow],
            initial_paths: tuple[Path, ...],
        ) -> None:
            self.assertTrue(membership)
            self.assertTrue(set(shutdown.prepared_binding_lock_paths(locked_args, locked_rows, initial_paths)).issubset(active_files))
            real_validate(locked_args, locked_rows, initial_paths)

        def assert_receipt_committed(*call_args: object, **call_kwargs: object) -> dict[str, object]:
            receipt = real_finish(*call_args, **call_kwargs)  # type: ignore[arg-type]
            self.assertTrue(membership)
            self.assertTrue((self.receipts / "transfer-01.json").is_file())
            self.assertFalse((self.root / shutdown.TRANSFER_JOURNAL).exists())
            return receipt

        with (
            patch.object(shutdown, "DESTINATION_INITIAL_SHA256", digest(destination_text)),
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "load_plan", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "source1352_anchor", return_value={"sha256": "1" * 64, "resent": False}),
            patch.object(shutdown, "transfer_schedule", return_value=(("01",),)),
            patch.object(shutdown, "verify_review_signature"),
            patch.object(shutdown, "root_membership_lock", side_effect=membership_lock),
            patch.object(shutdown, "task_file_lock", side_effect=file_lock),
            patch.object(shutdown, "validate_prepared_snapshot_locked", side_effect=assert_snapshot_locked),
            patch.object(shutdown, "finish_transfer_journal_locked", side_effect=assert_receipt_committed),
        ):
            receipt = shutdown.transfer_rows(
                args,
                shutdown.effective_execution_rows(args),
                ("01",),
                digest(destination_current),
                require_prepared_snapshot=True,
            )

        self.assertEqual(prepared_digest, receipt["prepared_binding_sha256"])
        self.assertIs(True, receipt["legacy_recovery_absent"])
        self.assertFalse(membership)
        self.assertEqual(set(), active_files)
        source_metadata = parse_task_metadata((self.root / "source.md").read_text(encoding="utf-8"), self.root)
        destination_metadata = parse_task_metadata((self.root / shutdown.DESTINATION_REF).read_text(encoding="utf-8"), self.root)
        assert source_metadata is not None
        assert destination_metadata is not None
        self.assertEqual((), source_metadata.pending_task_items)
        self.assertEqual((shutdown.AUTHORITY_TEXT, "move me"), destination_metadata.pending_task_items)

    def test_reviewed_handoff_holds_snapshot_locks_through_approval_and_first_receipt(self) -> None:
        source_text = task_text("agent_managers:1", ("move me",))
        source_current = source_text + "drift captured by the held snapshot\n"
        source = self.root / "source.md"
        source.write_text(source_current, encoding="utf-8")
        destination_text = self.destination()
        self.write_todo((("source.md", "agent_managers:1"), (shutdown.DESTINATION_REF, "cedit:15")))
        rows = {"01": row("01", "source.md", source_text)}
        args = self.prepared_args(prepare=False, reviewed_handoff=True)
        active_files: set[Path] = set()
        membership = False
        approved_digest = ""
        real_finish = shutdown.finish_transfer_journal_locked

        @contextmanager
        def membership_lock(_root: Path):
            nonlocal membership
            membership = True
            try:
                yield
            finally:
                membership = False

        @contextmanager
        def file_lock(path: Path):
            resolved = path.resolve()
            active_files.add(resolved)
            try:
                yield
            finally:
                active_files.remove(resolved)

        def approve(
            locked_args: shutdown.Args,
            path: Path,
            prepared_digest: str,
            document: dict[str, object],
        ) -> str:
            nonlocal approved_digest
            self.assertTrue(membership)
            self.assertIs(args, locked_args)
            self.assertEqual(self.prepared, path)
            self.assertEqual(prepared_digest, digest(path.read_text(encoding="utf-8")))
            initial_paths = shutdown.markdown_paths(self.root)
            expected = {candidate.resolve() for candidate in shutdown.prepared_binding_lock_paths(args, rows, initial_paths)}
            self.assertTrue(expected.issubset(active_files))
            self.assertIn((self.receipts / "transfer-01.json").resolve(), active_files)
            self.assertEqual(digest(source_current), document["rows"][0]["current_sha256"])
            self.write_test_approval(prepared_digest)
            approved_digest = prepared_digest
            return digest(self.approval.read_text(encoding="utf-8"))

        def assert_receipt_committed(*call_args: object, **call_kwargs: object) -> dict[str, object]:
            receipt = real_finish(*call_args, **call_kwargs)  # type: ignore[arg-type]
            self.assertTrue(membership)
            self.assertTrue(active_files)
            self.assertTrue((self.receipts / "transfer-01.json").is_file())
            return receipt

        with (
            patch.object(shutdown, "DESTINATION_INITIAL_SHA256", digest(destination_text)),
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "load_plan", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "source1352_anchor", return_value={"sha256": "1" * 64, "resent": False}),
            patch.object(shutdown, "transfer_schedule", return_value=(("01",),)),
            patch.object(shutdown, "verify_review_signature"),
            patch.object(shutdown, "root_membership_lock", side_effect=membership_lock),
            patch.object(shutdown, "task_file_lock", side_effect=file_lock),
            patch.object(shutdown, "wait_for_review_approval", side_effect=approve),
            patch.object(shutdown, "finish_transfer_journal_locked", side_effect=assert_receipt_committed),
        ):
            path, prepared_digest = shutdown.publish_prepared_binding(args)

        self.assertEqual(self.prepared, path)
        self.assertEqual(prepared_digest, approved_digest)
        self.assertFalse(membership)
        self.assertEqual(set(), active_files)
        receipt = json.loads((self.receipts / "transfer-01.json").read_text(encoding="utf-8"))
        self.assertEqual(prepared_digest, receipt["prepared_binding_sha256"])
        source_metadata = parse_task_metadata(source.read_text(encoding="utf-8"), self.root)
        assert source_metadata is not None
        self.assertEqual((), source_metadata.pending_task_items)

    def test_reviewed_handoff_rejects_inexact_approval_before_any_transfer(self) -> None:
        source_text = task_text("agent_managers:1", ("move me",))
        (self.root / "source.md").write_text(source_text, encoding="utf-8")
        destination_text = self.destination()
        self.write_todo((("source.md", "agent_managers:1"), (shutdown.DESTINATION_REF, "cedit:15")))
        rows = {"01": row("01", "source.md", source_text)}
        args = self.prepared_args(prepare=False, reviewed_handoff=True)

        with (
            patch.object(shutdown, "DESTINATION_INITIAL_SHA256", digest(destination_text)),
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "load_plan", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "source1352_anchor", return_value={"sha256": "1" * 64, "resent": False}),
            patch.object(shutdown, "transfer_schedule", return_value=(("01",),)),
            patch.object(
                shutdown.sys,
                "stdin",
                io.StringIO(f"SIGNATURE {base64.b64encode(bytes(64)).decode('ascii')}\n"),
            ),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "approval signature is invalid"),
        ):
            shutdown.publish_prepared_binding(args)

        self.assertTrue(self.prepared.is_file())
        self.assertFalse((self.root / shutdown.TRANSFER_JOURNAL).exists())
        self.assertFalse((self.receipts / "transfer-01.json").exists())
        self.assertEqual(source_text, (self.root / "source.md").read_text(encoding="utf-8"))
        self.assertEqual(destination_text, (self.root / shutdown.DESTINATION_REF).read_text(encoding="utf-8"))

    def test_reviewed_handoff_rejects_unsafe_packet_path_before_publication(self) -> None:
        unsafe_packets = (
            self.prepared,
            self.root / "in-root-packet.json",
            self.root.parent / f"{self.root.name}-missing-parent" / "packet.json",
        )
        for packet in unsafe_packets:
            with self.subTest(packet=packet):
                args = shutdown.replace(
                    self.prepared_args(prepare=False, reviewed_handoff=True),
                    packet_output=packet,
                )
                with self.assertRaisesRegex(shutdown.TaskFrontmatterError, "distinct external paths in existing directories"):
                    shutdown.publish_prepared_binding(args)

                self.assertFalse(self.prepared.exists())
                self.assertFalse(self.approval.exists())
                self.assertFalse(packet.exists())
                self.assertEqual([], list(self.receipts.iterdir()))

    def test_invalidated_held_lock_capability_cannot_skip_transfer_locks(self) -> None:
        source_text = task_text("agent_managers:1", ("move me",))
        source = self.root / "source.md"
        source.write_text(source_text, encoding="utf-8")
        destination_text = self.destination()
        self.write_todo((("source.md", "agent_managers:1"), (shutdown.DESTINATION_REF, "cedit:15")))
        rows = {"01": row("01", "source.md", source_text)}
        initial_paths = shutdown.markdown_paths(self.root)
        required = tuple(
            {
                *initial_paths,
                self.root / "TODO.md",
                *shutdown.operation_binding_paths(self.args, rows),
                self.root / shutdown.TRANSFER_JOURNAL,
                self.root / shutdown.LEGACY_TRANSFER_JOURNAL,
                self.receipts / "transfer-01.json",
                self.receipts,
            }
        )
        capability = shutdown._HeldPreparedLocks(
            shutdown._HELD_PREPARED_LOCKS_KEY,
            self.root,
            initial_paths,
            required,
        )
        capability.invalidate()

        with self.assertRaisesRegex(shutdown.TaskFrontmatterError, "lacks the live complete prepared-lock capability"):
            shutdown.transfer_rows(
                self.args,
                rows,
                ("01",),
                digest(destination_text),
                _held_prepared_locks=capability,
            )

        self.assertFalse((self.root / shutdown.TRANSFER_JOURNAL).exists())
        self.assertFalse((self.receipts / "transfer-01.json").exists())
        self.assertEqual(source_text, source.read_text(encoding="utf-8"))
        self.assertEqual(destination_text, (self.root / shutdown.DESTINATION_REF).read_text(encoding="utf-8"))

    def test_row06_reviewed_journal_is_consumed_atomically_and_preserves_shared_owner(self) -> None:
        survivor_text = task_text("agent_managers:14", ("preserve exact queue",))
        row_text = task_text("agent_managers:14")
        survivor_path = self.root / "survivor.md"
        row_path = self.root / "empty.md"
        survivor_path.write_text(survivor_text, encoding="utf-8")
        row_path.write_text(row_text, encoding="utf-8")
        self.write_todo((("survivor.md", "agent_managers:14"), ("empty.md", "agent_managers:14")))
        rows = {
            "05": row("05", "survivor.md", survivor_text),
            "06": row("06", "empty.md", row_text, transfer="-"),
        }
        args = self.prepared_args("a" * 64, prepare=False)
        supplemental_args = row06_prepare.Row06Args(
            args,
            self.root.parent / f"{self.root.name}-row06-binding.json",
            "b" * 64,
            self.root.parent / f"{self.root.name}-row06-approval.json",
            False,
        )
        self.addCleanup(supplemental_args.prepared_binding.unlink, missing_ok=True)
        self.addCleanup(supplemental_args.review_approval.unlink, missing_ok=True)
        binding = {
            "implementation": {
                "path": str(Path(row06_prepare.__file__).resolve()),
                "mode": "0755",
                "size": 1,
                "sha256": "c" * 64,
            },
            "transaction": {
                "row_05": {
                    "task": "survivor.md",
                    "sha256": digest(survivor_text),
                    "queue_sha256": shutdown.queue_sha256(("preserve exact queue",)),
                    "pending_items": ["preserve exact queue"],
                },
                "active_owners_before": ["survivor.md", "empty.md"],
                "active_owner_after": "survivor.md",
            },
        }
        approval_payload = b'{"reviewed":"row06"}\n'

        with (
            patch.object(shutdown, "validate_operation_bindings_locked"),
            patch.object(shutdown, "validate_escrow_custody_locked"),
            patch.object(shutdown, "ensure_manager_has_no_active_children"),
            patch.object(shutdown, "exact_pane_id", return_value=""),
        ):
            journal_path, journal, journal_payload = row06_prepare.prepare_journal(
                supplemental_args,
                rows,
                binding,
                "b" * 64,
                approval_payload,
            )
            self.assertEqual(row_text, row_path.read_text(encoding="utf-8"))
            self.assertEqual(survivor_text, survivor_path.read_text(encoding="utf-8"))
            receipt_path = row06_prepare.finish_and_verify(
                supplemental_args,
                rows,
                binding,
                "b" * 64,
                approval_payload,
                journal_path,
                journal,
                journal_payload,
            )

        row_metadata = parse_task_metadata(row_path.read_text(encoding="utf-8"), self.root)
        survivor_metadata = parse_task_metadata(survivor_path.read_text(encoding="utf-8"), self.root)
        assert row_metadata is not None
        assert survivor_metadata is not None
        self.assertEqual("done", row_metadata.status)
        self.assertEqual((), row_metadata.pending_task_items)
        self.assertEqual(("preserve exact queue",), survivor_metadata.pending_task_items)
        self.assertFalse(journal_path.exists())
        self.assertEqual(self.receipts / "close-06.json", receipt_path)
        completed = json.loads(receipt_path.read_text(encoding="utf-8"))
        disposition = completed["supplemental_disposition"]
        self.assertEqual(row06_prepare.DISPOSITION_SCHEMA, disposition["schema"])
        self.assertEqual("05", disposition["surviving_row"])
        self.assertEqual(digest(survivor_text), disposition["surviving_sha256"])

    def test_row06_handoff_revalidates_locked_phase_after_approval_before_commit(self) -> None:
        survivor_text = task_text("agent_managers:14", ("preserve exact queue",))
        row_text = task_text("agent_managers:14")
        rows = {
            "05": row("05", "survivor.md", survivor_text),
            "06": row("06", "empty.md", row_text, transfer="-"),
        }
        args = row06_prepare.Row06Args(
            self.prepared_args("a" * 64, prepare=False),
            self.root.parent / f"{self.root.name}-row06-binding.json",
            "",
            self.root.parent / f"{self.root.name}-row06-approval.json",
            True,
        )
        self.addCleanup(args.prepared_binding.unlink, missing_ok=True)
        self.addCleanup(args.review_approval.unlink, missing_ok=True)
        phase = row06_prepare.LockedPhase("pristine", {"rows": ["01"]}, b"transfer", None, None)
        binding = {"implementation": {"sha256": "b" * 64}}
        journal_path = self.receipts / ".close-06.journal.json"
        receipt_path = self.receipts / "close-06.json"

        with (
            patch.object(shutdown, "validate_operation_bindings_locked"),
            patch.object(shutdown, "markdown_paths", return_value=()),
            patch.object(shutdown, "exact_pane_id", return_value=""),
            patch.object(row06_prepare, "locked_phase", side_effect=(phase, phase)) as phase_check,
            patch.object(row06_prepare, "build_binding", return_value=binding),
            patch.object(row06_prepare, "write_immutable_binding", return_value=b"binding\n"),
            patch.object(row06_prepare, "validate_binding_static", return_value={}),
            patch.object(row06_prepare, "validate_binding_phase"),
            patch.object(row06_prepare, "wait_for_review_approval", return_value=({}, b"approval\n")),
            patch.object(
                row06_prepare,
                "prepare_journal",
                return_value=(journal_path, {"receipt": {}}, b"journal\n"),
            ),
            patch.object(row06_prepare, "finish_and_verify", return_value=receipt_path) as finish,
        ):
            result = row06_prepare.execute_locked(args, rows, ())

        self.assertEqual(receipt_path, result)
        self.assertEqual(2, phase_check.call_count)
        finish.assert_called_once()

    def test_row06_handoff_resumes_digest_pinned_binding_before_approval(self) -> None:
        survivor_text = task_text("agent_managers:14", ("preserve exact queue",))
        row_text = task_text("agent_managers:14")
        rows = {
            "05": row("05", "survivor.md", survivor_text),
            "06": row("06", "empty.md", row_text, transfer="-"),
        }
        binding_path = self.root.parent / f"{self.root.name}-row06-binding.json"
        approval_path = self.root.parent / f"{self.root.name}-row06-approval.json"
        self.addCleanup(binding_path.unlink, missing_ok=True)
        self.addCleanup(approval_path.unlink, missing_ok=True)
        binding = {"implementation": {"sha256": "b" * 64}}
        binding_payload = shutdown.canonical_json(binding)
        binding_path.write_bytes(binding_payload)
        binding_path.chmod(0o444)
        binding_digest = hashlib.sha256(binding_payload).hexdigest()
        args = row06_prepare.Row06Args(
            self.prepared_args("a" * 64, prepare=False),
            binding_path,
            binding_digest,
            approval_path,
            True,
        )
        phase = row06_prepare.LockedPhase("pristine", {"rows": ["01"]}, b"transfer", None, None)
        journal_path = self.receipts / ".close-06.journal.json"
        receipt_path = self.receipts / "close-06.json"

        with (
            patch.object(shutdown, "validate_operation_bindings_locked"),
            patch.object(shutdown, "markdown_paths", return_value=()),
            patch.object(shutdown, "exact_pane_id", return_value=""),
            patch.object(row06_prepare, "locked_phase", side_effect=(phase, phase)),
            patch.object(row06_prepare, "build_binding") as build,
            patch.object(row06_prepare, "write_immutable_binding") as publish,
            patch.object(row06_prepare, "validate_binding_static", return_value={}),
            patch.object(row06_prepare, "validate_binding_phase"),
            patch.object(row06_prepare, "wait_for_review_approval", return_value=({}, b"approval\n")) as approve,
            patch.object(
                row06_prepare,
                "prepare_journal",
                return_value=(journal_path, {"receipt": {}}, b"journal\n"),
            ),
            patch.object(row06_prepare, "finish_and_verify", return_value=receipt_path),
        ):
            result = row06_prepare.execute_locked(args, rows, ())

        self.assertEqual(receipt_path, result)
        build.assert_not_called()
        publish.assert_not_called()
        approve.assert_called_once_with(args, binding, binding_digest)

    def test_row06_inventory_extension_binds_only_exact_added_markdown(self) -> None:
        base_task = self.root / "base.md"
        added_task = self.root / "added.md"
        base_task.write_text("base\n", encoding="utf-8")
        base_state, base_payload = shutdown.task_snapshot(base_task)
        base_document = {
            "markdown_inventory": [
                shutdown.snapshot_manifest_entry(self.root, base_task, base_state, base_payload),
            ]
        }
        base_payload_json = shutdown.canonical_json(base_document)
        self.prepared.write_bytes(base_payload_json)
        self.prepared.chmod(0o444)
        added_task.write_text("added\n", encoding="utf-8")
        execution = shutdown.replace(
            self.prepared_args(hashlib.sha256(base_payload_json).hexdigest(), prepare=False),
            review_approval=self.approval,
        )

        with (
            patch.object(shutdown, "validate_prepared_binding_document"),
            patch.object(shutdown, "validate_review_approval"),
        ):
            value, additions = row06_prepare.base_prepared_binding_value(execution)

        self.assertEqual(base_document, value)
        self.assertEqual(["added.md"], [entry["task"] for entry in additions])
        added_task.write_text("added drift\n", encoding="utf-8")
        with (
            patch.object(shutdown, "validate_prepared_binding_document"),
            patch.object(shutdown, "validate_review_approval"),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "signed Markdown inventory additions changed"),
        ):
            row06_prepare.base_prepared_binding_value(execution, additions)

    def test_row06_inventory_extension_scope_is_exact_and_restored(self) -> None:
        execution = self.prepared_args("a" * 64, prepare=False)
        other_execution = shutdown.replace(execution)
        original = shutdown.prepared_binding_value
        base = {"schema": "base"}

        with patch.object(row06_prepare, "base_prepared_binding_value", return_value=(base, [])) as load:
            with row06_prepare.prepared_binding_extension_scope(execution, []):
                self.assertEqual(base, shutdown.prepared_binding_value(execution))
                with self.assertRaisesRegex(shutdown.TaskFrontmatterError, "escaped its exact execution context"):
                    shutdown.prepared_binding_value(other_execution)

        self.assertIs(original, shutdown.prepared_binding_value)
        load.assert_called_once_with(execution, [])

    def test_row06_continuation_uses_bound_additions_and_restores_adapter(self) -> None:
        binding_path = self.root.parent / f"{self.root.name}-row06-continuation.json"
        approval_path = self.root.parent / f"{self.root.name}-row06-continuation-approval.json"
        self.addCleanup(binding_path.unlink, missing_ok=True)
        self.addCleanup(approval_path.unlink, missing_ok=True)
        additions = [{"task": "added.md", "sha256": "a" * 64, "mode": "0644", "size": 1}]
        binding = {"base_inventory_additions": additions}
        binding_payload = shutdown.canonical_json(binding)
        binding_path.write_bytes(binding_payload)
        binding_path.chmod(0o444)
        execution = self.prepared_args("a" * 64, prepare=False)
        args = row06_prepare.Row06Args(
            execution,
            binding_path,
            hashlib.sha256(binding_payload).hexdigest(),
            approval_path,
            False,
            True,
        )
        original = shutdown.prepared_binding_value
        base = {"schema": "base"}
        observed: list[dict[str, object] | None] = []

        def effective(candidate: shutdown.Args) -> dict[str, shutdown.PlanRow]:
            observed.append(shutdown.prepared_binding_value(candidate))
            return {}

        def execute(candidate: shutdown.Args) -> None:
            observed.append(shutdown.prepared_binding_value(candidate))

        with (
            patch.object(row06_prepare, "validate_review_approval"),
            patch.object(row06_prepare, "base_prepared_binding_value", return_value=(base, additions)) as load,
            patch.object(shutdown, "effective_execution_rows", side_effect=effective),
            patch.object(row06_prepare, "validate_binding_static", return_value={}),
            patch.object(shutdown, "apply", side_effect=execute) as apply,
        ):
            row06_prepare.continue_source1376(args)

        self.assertEqual([base, base], observed)
        self.assertEqual([(execution, additions), (execution, additions)], [entry.args for entry in load.call_args_list])
        apply.assert_called_once_with(execution)
        self.assertIs(original, shutdown.prepared_binding_value)

    def test_row06_continuation_rejects_added_inventory_drift_and_restores_adapter(self) -> None:
        binding_path = self.root.parent / f"{self.root.name}-row06-drift.json"
        approval_path = self.root.parent / f"{self.root.name}-row06-drift-approval.json"
        self.addCleanup(binding_path.unlink, missing_ok=True)
        self.addCleanup(approval_path.unlink, missing_ok=True)
        additions = [{"task": "added.md", "sha256": "a" * 64, "mode": "0644", "size": 1}]
        binding = {"base_inventory_additions": additions}
        binding_payload = shutdown.canonical_json(binding)
        binding_path.write_bytes(binding_payload)
        binding_path.chmod(0o444)
        execution = self.prepared_args("a" * 64, prepare=False)
        args = row06_prepare.Row06Args(
            execution,
            binding_path,
            hashlib.sha256(binding_payload).hexdigest(),
            approval_path,
            False,
            True,
        )
        original = shutdown.prepared_binding_value

        def effective(candidate: shutdown.Args) -> dict[str, shutdown.PlanRow]:
            _ = shutdown.prepared_binding_value(candidate)
            return {}

        with (
            patch.object(row06_prepare, "validate_review_approval"),
            patch.object(
                row06_prepare,
                "base_prepared_binding_value",
                side_effect=shutdown.TaskFrontmatterError("row-06 signed Markdown inventory additions changed."),
            ),
            patch.object(shutdown, "effective_execution_rows", side_effect=effective),
            patch.object(row06_prepare, "validate_binding_static", return_value={}),
            patch.object(shutdown, "apply") as apply,
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "signed Markdown inventory additions changed"),
        ):
            row06_prepare.continue_source1376(args)

        apply.assert_not_called()
        self.assertIs(original, shutdown.prepared_binding_value)

    def test_row06_continuation_restores_adapter_when_executor_fails(self) -> None:
        binding_path = self.root.parent / f"{self.root.name}-row06-error.json"
        approval_path = self.root.parent / f"{self.root.name}-row06-error-approval.json"
        self.addCleanup(binding_path.unlink, missing_ok=True)
        self.addCleanup(approval_path.unlink, missing_ok=True)
        binding = {"base_inventory_additions": []}
        binding_payload = shutdown.canonical_json(binding)
        binding_path.write_bytes(binding_payload)
        binding_path.chmod(0o444)
        execution = self.prepared_args("a" * 64, prepare=False)
        args = row06_prepare.Row06Args(
            execution,
            binding_path,
            hashlib.sha256(binding_payload).hexdigest(),
            approval_path,
            False,
            True,
        )
        original = shutdown.prepared_binding_value

        with (
            patch.object(row06_prepare, "validate_review_approval"),
            patch.object(row06_prepare, "base_prepared_binding_value", return_value=({"schema": "base"}, [])),
            patch.object(shutdown, "effective_execution_rows", return_value={}),
            patch.object(row06_prepare, "validate_binding_static", return_value={}),
            patch.object(shutdown, "apply", side_effect=shutdown.TaskFrontmatterError("executor failed")),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "executor failed"),
        ):
            row06_prepare.continue_source1376(args)

        self.assertIs(original, shutdown.prepared_binding_value)

    def test_row06_signed_binding_rejects_post_approval_drift_without_closure_mutation(self) -> None:
        survivor_text = task_text("agent_managers:14", ("preserve exact queue",))
        row_text = task_text("agent_managers:14")
        survivor_path = self.root / "survivor.md"
        row_path = self.root / "empty.md"
        survivor_path.write_text(survivor_text, encoding="utf-8")
        row_path.write_text(row_text, encoding="utf-8")
        self.write_todo((("survivor.md", "agent_managers:14"), ("empty.md", "agent_managers:14")))
        todo_path = self.root / "TODO.md"
        todo_text = todo_path.read_text(encoding="utf-8")
        rows = {
            "05": row("05", "survivor.md", survivor_text),
            "06": row("06", "empty.md", row_text, transfer="-"),
        }
        self.prepared.write_text("{}\n", encoding="utf-8")
        self.prepared.chmod(0o444)
        binding_path = self.root.parent / f"{self.root.name}-row06-binding.json"
        approval_path = self.root.parent / f"{self.root.name}-row06-approval.json"
        self.addCleanup(binding_path.unlink, missing_ok=True)
        self.addCleanup(approval_path.unlink, missing_ok=True)
        execution = self.prepared_args("a" * 64, prepare=False)
        initial_args = row06_prepare.Row06Args(execution, binding_path, "", approval_path, True)
        phase = row06_prepare.LockedPhase("pristine", {"rows": ["01"]}, b"transfer\n", None, None)
        initial_paths = shutdown.markdown_paths(self.root)
        snapshots = {path: shutdown.task_snapshot(path) for path in initial_paths}
        private_key = self.root / "row06-reviewer-private.pem"
        public_key = self.root / "row06-reviewer-public.pem"
        message = self.root / "row06-review.json"
        signature = self.root / "row06-review.sig"
        subprocess.run(
            ("/usr/bin/openssl", "genpkey", "-algorithm", "Ed25519", "-out", str(private_key)),
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ("/usr/bin/openssl", "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)),
            check=True,
            capture_output=True,
        )
        public_payload = public_key.read_bytes()
        public_digest = hashlib.sha256(public_payload).hexdigest()
        base_stub = {
            "implementation": {
                "path": str(Path(shutdown.__file__).resolve()),
                "mode": "0755",
                "size": 1,
                "sha256": "d" * 64,
            },
            "markdown_inventory": [shutdown.snapshot_manifest_entry(self.root, path, *snapshots[path]) for path in initial_paths],
        }

        with (
            patch.object(shutdown, "REVIEWER_PUBLIC_KEY_PEM", public_payload),
            patch.object(shutdown, "REVIEWER_PUBLIC_KEY_SHA256", public_digest),
            patch.object(shutdown, "validate_review_approval", return_value=({}, b"base-approval\n")),
            patch.object(row06_prepare, "base_prepared_binding_value", return_value=(base_stub, [])),
        ):
            binding = row06_prepare.build_binding(initial_args, rows, phase, initial_paths, snapshots)
            binding_payload = row06_prepare.write_immutable_binding(binding_path, binding)
            binding_digest = hashlib.sha256(binding_payload).hexdigest()
            execution_args = row06_prepare.Row06Args(execution, binding_path, binding_digest, approval_path, False)
            unsigned = row06_prepare.approval_unsigned(execution_args, binding, binding_digest)
            message.write_bytes(shutdown.canonical_json(unsigned))
            subprocess.run(
                (
                    "/usr/bin/openssl",
                    "pkeyutl",
                    "-sign",
                    "-inkey",
                    str(private_key),
                    "-rawin",
                    "-in",
                    str(message),
                    "-out",
                    str(signature),
                ),
                check=True,
                capture_output=True,
            )
            shutdown.write_private_json(
                approval_path,
                {**unsigned, "signature": base64.b64encode(signature.read_bytes()).decode("ascii")},
                final=True,
            )
            phase_calls = 0

            def drift_after_approval(*_args: object) -> row06_prepare.LockedPhase:
                nonlocal phase_calls
                phase_calls += 1
                if phase_calls == 2:
                    survivor_path.write_text(survivor_text + "post-approval drift\n", encoding="utf-8")
                return phase

            with (
                patch.object(shutdown, "validate_operation_bindings_locked"),
                patch.object(row06_prepare, "locked_phase", side_effect=drift_after_approval),
                self.assertRaisesRegex(shutdown.TaskFrontmatterError, "row 05 task bytes drifted|row-05 custody drifted"),
            ):
                row06_prepare.execute_locked(execution_args, rows, initial_paths)

        self.assertEqual(2, phase_calls)
        self.assertEqual(row_text, row_path.read_text(encoding="utf-8"))
        self.assertEqual(todo_text, todo_path.read_text(encoding="utf-8"))
        self.assertFalse((self.receipts / ".close-06.journal.json").exists())
        self.assertFalse((self.receipts / "close-06.json").exists())

    def test_row06_signed_recovery_rejects_tampered_journal_and_receipt_without_task_mutation(self) -> None:
        survivor_text = task_text("agent_managers:14", ("preserve exact queue",))
        row_text = task_text("agent_managers:14")
        survivor_path = self.root / "survivor.md"
        row_path = self.root / "empty.md"
        survivor_path.write_text(survivor_text, encoding="utf-8")
        row_path.write_text(row_text, encoding="utf-8")
        self.write_todo((("survivor.md", "agent_managers:14"), ("empty.md", "agent_managers:14")))
        todo_path = self.root / "TODO.md"
        todo_text = todo_path.read_text(encoding="utf-8")
        rows = {
            "05": row("05", "survivor.md", survivor_text),
            "06": row("06", "empty.md", row_text, transfer="-"),
        }
        self.prepared.write_text("{}\n", encoding="utf-8")
        self.prepared.chmod(0o444)
        binding_path = self.root.parent / f"{self.root.name}-row06-binding.json"
        approval_path = self.root.parent / f"{self.root.name}-row06-approval.json"
        self.addCleanup(binding_path.unlink, missing_ok=True)
        self.addCleanup(approval_path.unlink, missing_ok=True)
        execution = self.prepared_args("a" * 64, prepare=False)
        initial_args = row06_prepare.Row06Args(execution, binding_path, "", approval_path, True)
        phase = row06_prepare.LockedPhase("pristine", {"rows": ["01"]}, b"transfer\n", None, None)
        initial_paths = shutdown.markdown_paths(self.root)
        snapshots = {path: shutdown.task_snapshot(path) for path in initial_paths}
        base_stub = {
            "implementation": {
                "path": str(Path(shutdown.__file__).resolve()),
                "mode": "0755",
                "size": 1,
                "sha256": "d" * 64,
            },
            "markdown_inventory": [shutdown.snapshot_manifest_entry(self.root, path, *snapshots[path]) for path in initial_paths],
        }

        with (
            patch.object(shutdown, "validate_review_approval", return_value=({}, b"base-approval\n")),
            patch.object(row06_prepare, "base_prepared_binding_value", return_value=(base_stub, [])),
        ):
            binding = row06_prepare.build_binding(initial_args, rows, phase, initial_paths, snapshots)
            binding_payload = row06_prepare.write_immutable_binding(binding_path, binding)
        binding_digest = hashlib.sha256(binding_payload).hexdigest()
        execution_args = row06_prepare.Row06Args(execution, binding_path, binding_digest, approval_path, False)
        unsigned = row06_prepare.approval_unsigned(execution_args, binding, binding_digest)
        approval_payload = shutdown.write_private_json(
            approval_path,
            {**unsigned, "signature": base64.b64encode(bytes(64)).decode("ascii")},
            final=True,
        )
        with (
            patch.object(shutdown, "ensure_manager_has_no_active_children"),
            patch.object(shutdown, "exact_pane_id", return_value=""),
        ):
            journal_path, journal, journal_payload = row06_prepare.prepare_journal(
                execution_args,
                rows,
                binding,
                binding_digest,
                approval_payload,
            )
        loaded = shutdown.read_private_json(journal_path, required=True)
        assert loaded is not None
        tampered = json.loads(json.dumps(loaded[0]))
        tampered["receipt"]["supplemental_disposition"]["reason"] = "tampered recovery provenance"
        tampered_payload = shutdown.replace_private_json(journal_path, journal_payload, tampered, final=False)

        with (
            patch.object(shutdown, "validate_operation_bindings_locked"),
            patch.object(shutdown, "validate_review_approval", return_value=({}, b"base-approval\n")),
            patch.object(shutdown, "verify_review_signature"),
            patch.object(row06_prepare, "base_prepared_binding_value", return_value=(base_stub, [])),
            patch.object(row06_prepare, "exact_transfer_receipt", return_value=({"rows": ["01"]}, b"transfer\n")),
            patch.object(row06_prepare, "validate_unclosed_rows"),
            patch.object(shutdown, "exact_pane_id", return_value=""),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "supplemental disposition does not rederive"),
        ):
            row06_prepare.execute_locked(execution_args, rows, initial_paths)

        self.assertEqual(row_text, row_path.read_text(encoding="utf-8"))
        self.assertEqual(survivor_text, survivor_path.read_text(encoding="utf-8"))
        self.assertEqual(todo_text, todo_path.read_text(encoding="utf-8"))
        self.assertFalse((self.receipts / "close-06.json").exists())

        restored_payload = shutdown.replace_private_json(journal_path, tampered_payload, journal, final=False)
        with (
            patch.object(shutdown, "validate_operation_bindings_locked"),
            patch.object(shutdown, "validate_escrow_custody_locked"),
            patch.object(shutdown, "exact_pane_id", return_value=""),
        ):
            receipt_path = row06_prepare.finish_and_verify(
                execution_args,
                rows,
                binding,
                binding_digest,
                approval_payload,
                journal_path,
                journal,
                restored_payload,
            )
        terminal_row = row_path.read_text(encoding="utf-8")
        terminal_todo = todo_path.read_text(encoding="utf-8")
        loaded_receipt = shutdown.read_private_json(receipt_path, required=True)
        assert loaded_receipt is not None
        tampered_receipt = json.loads(json.dumps(loaded_receipt[0]))
        tampered_receipt["supplemental_disposition"]["reason"] = "tampered terminal provenance"
        shutdown.replace_private_json(receipt_path, loaded_receipt[1], tampered_receipt, final=True)

        with (
            patch.object(shutdown, "validate_operation_bindings_locked"),
            patch.object(shutdown, "validate_review_approval", return_value=({}, b"base-approval\n")),
            patch.object(shutdown, "verify_review_signature"),
            patch.object(row06_prepare, "base_prepared_binding_value", return_value=(base_stub, [])),
            patch.object(row06_prepare, "exact_transfer_receipt", return_value=({"rows": ["01"]}, b"transfer\n")),
            patch.object(row06_prepare, "validate_unclosed_rows"),
            patch.object(shutdown, "exact_pane_id", return_value=""),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "supplemental disposition does not rederive"),
        ):
            row06_prepare.execute_locked(execution_args, rows, initial_paths)

        self.assertEqual(terminal_row, row_path.read_text(encoding="utf-8"))
        self.assertEqual(terminal_todo, todo_path.read_text(encoding="utf-8"))
        self.assertEqual(survivor_text, survivor_path.read_text(encoding="utf-8"))

    def test_post_review_snapshot_drift_aborts_before_journal_or_receipt(self) -> None:
        source_text = task_text("agent_managers:1", ("move me",))
        destination_text = task_text(
            "cedit:15",
            (shutdown.AUTHORITY_TEXT,),
            status="long_running",
            is_manager=True,
            managerat="wl:4",
            blocked_on="",
        )
        rows, prepared_digest = self.publish_small_prepared_binding(
            source_text,
            source_text,
            destination_text,
            destination_text,
        )
        source = self.root / "source.md"
        source.write_text(source_text + "unreviewed drift\n", encoding="utf-8")
        destination_before = (self.root / shutdown.DESTINATION_REF).read_bytes()
        args = self.prepared_args(prepared_digest, prepare=False)

        with (
            patch.object(shutdown, "DESTINATION_INITIAL_SHA256", digest(destination_text)),
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "load_plan", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "source1352_anchor", return_value={"sha256": "1" * 64, "resent": False}),
            patch.object(shutdown, "transfer_schedule", return_value=(("01",),)),
            patch.object(shutdown, "verify_review_signature"),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "snapshot drifted"),
        ):
            shutdown.transfer_rows(
                args,
                shutdown.effective_execution_rows(args),
                ("01",),
                digest(destination_text),
                require_prepared_snapshot=True,
            )

        self.assertFalse((self.root / shutdown.TRANSFER_JOURNAL).exists())
        self.assertFalse((self.receipts / "transfer-01.json").exists())
        self.assertEqual(destination_before, (self.root / shutdown.DESTINATION_REF).read_bytes())

    def test_legacy_transfer_recovery_state_after_review_blocks_first_transfer(self) -> None:
        source_text = task_text("agent_managers:1", ("move me",))
        destination_text = task_text(
            "cedit:15",
            (shutdown.AUTHORITY_TEXT,),
            status="long_running",
            is_manager=True,
            managerat="wl:4",
            blocked_on="",
        )
        rows, prepared_digest = self.publish_small_prepared_binding(
            source_text,
            source_text,
            destination_text,
            destination_text,
        )
        legacy = self.root / shutdown.LEGACY_TRANSFER_JOURNAL
        legacy.write_text("{}\n", encoding="utf-8")
        args = self.prepared_args(prepared_digest, prepare=False)

        with (
            patch.object(shutdown, "DESTINATION_INITIAL_SHA256", digest(destination_text)),
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "load_plan", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "source1352_anchor", return_value={"sha256": "1" * 64, "resent": False}),
            patch.object(shutdown, "transfer_schedule", return_value=(("01",),)),
            patch.object(shutdown, "verify_review_signature"),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "legacy closure-transfer"),
        ):
            shutdown.transfer_rows(
                args,
                shutdown.effective_execution_rows(args),
                ("01",),
                digest(destination_text),
                require_prepared_snapshot=True,
            )

        self.assertFalse((self.root / shutdown.TRANSFER_JOURNAL).exists())
        self.assertFalse((self.receipts / "transfer-01.json").exists())
        self.assertEqual(destination_text, (self.root / shutdown.DESTINATION_REF).read_text(encoding="utf-8"))

    def test_group_transfer_preserves_duplicate_multiplicity(self) -> None:
        first_text = task_text("agent_managers:64", ("same item",), status="long_running", blocked_on="")
        second_text = task_text("agent_managers:65", ("same item",), status="long_running", blocked_on="")
        (self.root / "first.md").write_text(first_text, encoding="utf-8")
        (self.root / "second.md").write_text(second_text, encoding="utf-8")
        destination_text = self.destination()
        self.write_todo(
            (
                ("first.md", "agent_managers:64"),
                ("second.md", "agent_managers:65"),
                (shutdown.DESTINATION_REF, "cedit:15"),
            )
        )
        rows = {
            "44": row("44", "first.md", first_text),
            "45": row("45", "second.md", second_text),
        }
        with (
            patch.object(shutdown, "DESTINATION_INITIAL_SHA256", digest(destination_text)),
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
        ):
            shutdown.transfer_rows(self.args, rows, ("44", "45"), digest(destination_text))

        metadata = parse_task_metadata((self.root / shutdown.DESTINATION_REF).read_text(encoding="utf-8"), self.root)
        assert metadata is not None
        self.assertEqual((shutdown.AUTHORITY_TEXT, "same item", "same item"), metadata.pending_task_items)

    def test_shared_external_source_transfers_without_mutating_survivor(self) -> None:
        source_text = task_text("agent_managers:5", ("move me",))
        survivor_text = task_text("agent_managers:5", (), managerat="hwl:3")
        (self.root / "source.md").write_text(source_text, encoding="utf-8")
        survivor = self.root / "survivor.md"
        survivor.write_text(survivor_text, encoding="utf-8")
        destination_text = self.destination()
        self.write_todo(
            (
                ("source.md", "agent_managers:5"),
                ("survivor.md", "agent_managers:5"),
                (shutdown.DESTINATION_REF, "cedit:15"),
            )
        )
        rows = {
            "28": row("28", "source.md", source_text),
            "29": row("29", "survivor.md", survivor_text),
        }
        with (
            patch.object(shutdown, "DESTINATION_INITIAL_SHA256", digest(destination_text)),
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
        ):
            shutdown.transfer_rows(self.args, rows, ("28",), digest(destination_text))

        self.assertEqual(survivor_text, survivor.read_text(encoding="utf-8"))

    def test_completed_external_survivor_remains_protected_while_source_closes(self) -> None:
        source_text = task_text("agent_managers:5", ("move me",))
        survivor_text = task_text("agent_managers:5", (), status="done", managerat="hwl:3", blocked_on="")
        source = self.root / "source.md"
        survivor = self.root / "survivor.md"
        source.write_text(source_text, encoding="utf-8")
        survivor.write_text(survivor_text, encoding="utf-8")
        destination_text = self.destination()
        self.write_todo(
            (
                ("source.md", "agent_managers:5"),
                ("survivor.md", "agent_managers:5"),
                (shutdown.DESTINATION_REF, "cedit:15"),
            )
        )
        rows = {
            "28": row("28", "source.md", source_text),
            "29": row("29", "survivor.md", survivor_text),
        }
        with (
            patch.object(shutdown, "DESTINATION_INITIAL_SHA256", digest(destination_text)),
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
        ):
            shutdown.transfer_rows(self.args, rows, ("28",), digest(destination_text))

        with (
            patch.object(shutdown, "DESTINATION_INITIAL_SHA256", digest(destination_text)),
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "exact_pane_id", return_value=""),
            patch.object(shutdown, "authoritative_active_target_task_paths", return_value=(source.resolve(),)),
        ):
            receipt = shutdown.close_row(self.args, rows, "28")

        self.assertEqual("protected-shared-missing-target", receipt["mode"])
        self.assertEqual(survivor_text, survivor.read_text(encoding="utf-8"))
        survivor_metadata = parse_task_metadata(survivor.read_text(encoding="utf-8"), self.root)
        assert survivor_metadata is not None
        self.assertEqual("done", survivor_metadata.status)

    def test_missing_target_close_recovers_after_todo_write(self) -> None:
        source_text = task_text("agent_managers:9")
        source = self.root / "source.md"
        source.write_text(source_text, encoding="utf-8")
        self.write_todo((("source.md", "agent_managers:9"),))
        rows = {"01": row("01", "source.md", source_text, transfer="-")}
        real_replace = shutdown.replace_if_unchanged_locked
        calls = 0

        def interrupt_task(path: Path, text: str, before: object) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise KeyboardInterrupt
            real_replace(path, text, before)  # type: ignore[arg-type]

        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "exact_pane_id", return_value=""),
            patch.object(shutdown, "authoritative_active_target_task_paths", return_value=(source.resolve(),)),
            patch.object(shutdown, "replace_if_unchanged_locked", side_effect=interrupt_task),
            self.assertRaises(KeyboardInterrupt),
        ):
            shutdown.close_row(self.args, rows, "01")

        journal = shutdown.close_journal_path(self.receipts, ("01",))
        self.assertTrue(journal.is_file())
        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "exact_pane_id", return_value=""),
        ):
            shutdown.close_row(self.args, rows, "01")

        metadata = parse_task_metadata(source.read_text(encoding="utf-8"), self.root)
        assert metadata is not None
        self.assertEqual("done", metadata.status)
        self.assertEqual(("previous",), shutdown.task_row_sections(self.root, source.resolve()))
        self.assertFalse(journal.exists())

    def test_missing_target_close_preserves_absent_todo_custody(self) -> None:
        source_text = task_text("agent_managers:9")
        source = self.root / "source.md"
        source.write_text(source_text, encoding="utf-8")
        self.write_todo(())
        todo_before = (self.root / "TODO.md").read_bytes()
        rows = {"01": row("01", "source.md", source_text, transfer="-")}

        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "exact_pane_id", return_value=""),
            patch.object(shutdown, "authoritative_active_target_task_paths", return_value=(source.resolve(),)),
        ):
            receipt = shutdown.close_row(self.args, rows, "01")

        metadata = parse_task_metadata(source.read_text(encoding="utf-8"), self.root)
        assert metadata is not None
        self.assertEqual("done", metadata.status)
        self.assertEqual([], receipt["todo_before_sections"])
        self.assertEqual([], receipt["todo_after_sections"])
        self.assertEqual(todo_before, (self.root / "TODO.md").read_bytes())

    def test_missing_shared_target_close_preserves_mixed_todo_custody(self) -> None:
        first_text = task_text("amh:11")
        second_text = task_text("amh:11", managerat="wl:2")
        first = self.root / "first.md"
        second = self.root / "second.md"
        first.write_text(first_text, encoding="utf-8")
        second.write_text(second_text, encoding="utf-8")
        self.write_todo((("first.md", "amh:11"),))
        rows = {
            "71": row("71", "first.md", first_text, transfer="-"),
            "72": row("72", "second.md", second_text, transfer="-"),
        }

        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "exact_pane_id", return_value=""),
            patch.object(
                shutdown,
                "authoritative_active_target_task_paths",
                return_value=(first.resolve(), second.resolve()),
            ),
        ):
            receipt = shutdown.close_internal_shared_pair(self.args, rows)

        self.assertEqual("coordinated-shared-missing-target", receipt["mode"])
        self.assertEqual({"71": ["current"], "72": []}, receipt["todo_before_sections"])
        self.assertEqual({"71": ["previous"], "72": []}, receipt["todo_after_sections"])
        self.assertEqual(("previous",), shutdown.task_row_sections(self.root, first.resolve()))
        self.assertEqual((), shutdown.task_row_sections(self.root, second.resolve()))
        for path in (first, second):
            metadata = parse_task_metadata(path.read_text(encoding="utf-8"), self.root)
            assert metadata is not None
            self.assertEqual("done", metadata.status)

    def test_live_close_records_intent_then_uses_bound_stop(self) -> None:
        source_text = task_text("cfg:1")
        source = self.root / "source.md"
        source.write_text(source_text, encoding="utf-8")
        self.write_todo((("source.md", "cfg:1"),))
        rows = {"01": row("01", "source.md", source_text, transfer="-")}
        live = True

        def pane(target: str) -> str:
            return "%42" if live and target in {"cfg:1", "%42"} else ""

        def stopped(*_args: object, **_kwargs: object) -> str:
            nonlocal live
            live = False
            return "11111111-2222-3333-4444-555555555555"

        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "exact_pane_id", side_effect=pane),
            patch.object(shutdown, "authoritative_active_target_task_paths", return_value=(source.resolve(),)),
            patch.object(shutdown, "stop_bound_target", side_effect=stopped) as stop_target,
        ):
            receipt = shutdown.close_row(self.args, rows, "01")

        stop_target.assert_called_once()
        self.assertEqual("live", receipt["mode"])
        metadata = parse_task_metadata(source.read_text(encoding="utf-8"), self.root)
        assert metadata is not None
        self.assertEqual("done", metadata.status)

    def test_coordinated_shared_close_stops_one_pane_after_both_intents(self) -> None:
        first_text = task_text("amh:11")
        second_text = task_text("amh:11", managerat="wl:2")
        first = self.root / "first.md"
        second = self.root / "second.md"
        first.write_text(first_text, encoding="utf-8")
        second.write_text(second_text, encoding="utf-8")
        self.write_todo((("first.md", "amh:11"), ("second.md", "amh:11")))
        rows = {
            "71": row("71", "first.md", first_text, transfer="-"),
            "72": row("72", "second.md", second_text, transfer="-"),
        }
        live = True

        def pane(target: str) -> str:
            return "%42" if live and target in {"amh:11", "%42"} else ""

        def stopped(*_args: object, **_kwargs: object) -> str:
            nonlocal live
            for path in (first, second):
                metadata = parse_task_metadata(path.read_text(encoding="utf-8"), self.root)
                assert metadata is not None
                self.assertEqual(shutdown.DONE_CLOSE_IN_PROGRESS, metadata.blocked_on)
            live = False
            return "11111111-2222-3333-4444-555555555555"

        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "exact_pane_id", side_effect=pane),
            patch.object(shutdown, "authoritative_active_target_task_paths", return_value=(first.resolve(), second.resolve())),
            patch.object(shutdown, "stop_bound_target", side_effect=stopped) as stop_target,
        ):
            receipt = shutdown.close_internal_shared_pair(self.args, rows)

        stop_target.assert_called_once()
        self.assertEqual(["71", "72"], receipt["rows"])
        for path in (first, second):
            metadata = parse_task_metadata(path.read_text(encoding="utf-8"), self.root)
            assert metadata is not None
            self.assertEqual("done", metadata.status)

    def test_authority_drift_prevents_task_write_and_pane_stop(self) -> None:
        source_text = task_text("cfg:1")
        source = self.root / "source.md"
        source.write_text(source_text, encoding="utf-8")
        self.write_todo((("source.md", "cfg:1"),))
        rows = {"01": row("01", "source.md", source_text, transfer="-")}

        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", side_effect=shutdown.TaskFrontmatterError("authority drift")),
            patch.object(shutdown, "stop_bound_target") as stop_target,
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "authority drift"),
        ):
            shutdown.close_row(self.args, rows, "01")

        self.assertEqual(source_text, source.read_text(encoding="utf-8"))
        self.assertFalse(shutdown.close_journal_path(self.receipts, ("01",)).exists())
        stop_target.assert_not_called()

    def test_escrow_destination_drift_prevents_task_write_and_pane_stop(self) -> None:
        self.escrow_guard.stop()
        source_text = task_text("cfg:1")
        source = self.root / "source.md"
        source.write_text(source_text, encoding="utf-8")
        destination_text = self.destination()
        destination = self.root / shutdown.DESTINATION_REF
        destination.write_text(destination_text + "unreviewed escrow edit\n", encoding="utf-8")
        self.write_todo((("source.md", "cfg:1"), (shutdown.DESTINATION_REF, "cedit:15")))
        rows = {"01": row("01", "source.md", source_text, transfer="-")}

        with (
            patch.object(shutdown, "DESTINATION_INITIAL_SHA256", digest(destination_text)),
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "exact_pane_id", return_value="%42"),
            patch.object(shutdown, "authoritative_active_target_task_paths", return_value=(source.resolve(),)),
            patch.object(shutdown, "stop_bound_target") as stop_target,
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "escrow owner drifted"),
        ):
            shutdown.close_row(self.args, rows, "01")

        self.assertEqual(source_text, source.read_text(encoding="utf-8"))
        self.assertFalse(shutdown.close_journal_path(self.receipts, ("01",)).exists())
        stop_target.assert_not_called()

    def test_row17_rejects_a_different_pane_before_durable_intent(self) -> None:
        source_text = task_text("agent_managers:39")
        source = self.root / "source.md"
        source.write_text(source_text, encoding="utf-8")
        self.write_todo((("source.md", "agent_managers:39"),))
        rows = {shutdown.COMPLETED_SHELL_ROW: row(shutdown.COMPLETED_SHELL_ROW, "source.md", source_text, transfer="-")}

        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "exact_pane_id", return_value="%1856"),
            patch.object(shutdown, "authoritative_active_target_task_paths", return_value=(source.resolve(),)),
            patch.object(shutdown, "stop_bound_target") as stop_target,
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "reviewed exact pane"),
        ):
            shutdown.close_row(self.args, rows, shutdown.COMPLETED_SHELL_ROW)

        self.assertEqual(source_text, source.read_text(encoding="utf-8"))
        self.assertFalse(shutdown.close_journal_path(self.receipts, (shutdown.COMPLETED_SHELL_ROW,)).exists())
        stop_target.assert_not_called()

    def test_row17_absent_after_intent_does_not_terminalize(self) -> None:
        source_text = task_text("agent_managers:39")
        source = self.root / "source.md"
        source.write_text(source_text, encoding="utf-8")
        self.write_todo((("source.md", "agent_managers:39"),))
        rows = {shutdown.COMPLETED_SHELL_ROW: row(shutdown.COMPLETED_SHELL_ROW, "source.md", source_text, transfer="-")}

        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "exact_pane_id", return_value=shutdown.COMPLETED_SHELL_PANE),
            patch.object(shutdown, "authoritative_active_target_task_paths", return_value=(source.resolve(),)),
            patch.object(shutdown, "resume_pane_close", return_value={}),
        ):
            shutdown.close_row(self.args, rows, shutdown.COMPLETED_SHELL_ROW)

        journal = shutdown.close_journal_path(self.receipts, (shutdown.COMPLETED_SHELL_ROW,))
        self.assertTrue(journal.is_file())
        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "exact_pane_id", return_value=""),
            patch.object(shutdown, "close_exited_codex_shell_with_task_receipt") as close_shell,
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "reviewed exited shell is absent"),
        ):
            shutdown.close_row(self.args, rows, shutdown.COMPLETED_SHELL_ROW)

        metadata = parse_task_metadata(source.read_text(encoding="utf-8"), self.root)
        assert metadata is not None
        self.assertEqual("blocked", metadata.status)
        self.assertEqual(shutdown.DONE_CLOSE_IN_PROGRESS, metadata.blocked_on)
        self.assertFalse(shutdown.close_receipt_path(self.receipts, (shutdown.COMPLETED_SHELL_ROW,)).exists())
        self.assertTrue(journal.exists())
        close_shell.assert_not_called()

    def test_packet_builder_holds_complete_custody_locks(self) -> None:
        rows = {"01": row("01", "source.md", task_text("cfg:1"), transfer="-")}
        custody_paths = (self.root / "one.md", self.root / "two.md")
        active_files: set[Path] = set()
        active_targets: set[str] = set()
        membership = False

        @contextmanager
        def membership_lock(_root: Path):
            nonlocal membership
            membership = True
            try:
                yield
            finally:
                membership = False

        @contextmanager
        def target_lock(_root: Path, target: str):
            active_targets.add(target)
            try:
                yield
            finally:
                active_targets.remove(target)

        @contextmanager
        def file_lock(path: Path):
            active_files.add(path)
            try:
                yield
            finally:
                active_files.remove(path)

        def assert_complete_snapshot(*_args: object) -> None:
            self.assertTrue(membership)
            self.assertEqual({"cedit:15", "cfg:1"}, active_targets)
            self.assertTrue({*custody_paths, self.packet}.issubset(active_files))

        with (
            patch.object(shutdown, "root_membership_lock", side_effect=membership_lock),
            patch.object(shutdown, "task_target_lock", side_effect=target_lock),
            patch.object(shutdown, "task_file_lock", side_effect=file_lock),
            patch.object(shutdown, "closure_custody_paths", return_value=custody_paths),
            patch.object(shutdown, "validate_operation_bindings_locked", side_effect=assert_complete_snapshot),
            patch.object(shutdown, "validate_escrow_custody_locked", side_effect=assert_complete_snapshot),
            patch.object(shutdown, "build_packet_locked", side_effect=assert_complete_snapshot) as locked_builder,
        ):
            shutdown.build_packet(self.args, rows, "a" * 64)

        locked_builder.assert_called_once_with(self.args, rows, "a" * 64)
        self.assertFalse(membership)
        self.assertEqual(set(), active_targets)
        self.assertEqual(set(), active_files)

    def test_tampered_pane_journal_prevents_stop(self) -> None:
        source_text = task_text("cfg:1")
        source = self.root / "source.md"
        source.write_text(source_text, encoding="utf-8")
        self.write_todo((("source.md", "cfg:1"),))
        rows = {"01": row("01", "source.md", source_text, transfer="-")}

        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "exact_pane_id", return_value="%42"),
            patch.object(shutdown, "authoritative_active_target_task_paths", return_value=(source.resolve(),)),
            patch.object(shutdown, "resume_pane_close", return_value={}),
        ):
            shutdown.close_row(self.args, rows, "01")

        journal_path = shutdown.close_journal_path(self.receipts, ("01",))
        loaded = shutdown.read_private_json(journal_path, required=True)
        assert loaded is not None
        tampered = dict(loaded[0])
        originals = dict(tampered["tasks_original"])  # type: ignore[arg-type]
        originals["source.md"] = originals["source.md"] + "tampered\n"
        tampered["tasks_original"] = originals
        shutdown.replace_private_json(journal_path, loaded[1], tampered, final=False)

        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            patch.object(shutdown, "exact_pane_id", return_value="%42"),
            patch.object(shutdown, "stop_bound_target") as stop_target,
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "does not rederive"),
        ):
            shutdown.close_row(self.args, rows, "01")
        stop_target.assert_not_called()

    def test_prepopulated_foreign_transfer_receipt_does_not_bypass_preflight(self) -> None:
        source_text = task_text("agent_managers:1", ("item",))
        source = self.root / "source.md"
        source.write_text(source_text, encoding="utf-8")
        self.destination()
        self.write_todo((("source.md", "agent_managers:1"), (shutdown.DESTINATION_REF, "cedit:15")))
        rows = {"01": row("01", "source.md", source_text)}
        shutdown.write_private_json(
            self.receipts / "transfer-01.json",
            {
                "schema": "omo-source1376-transfer/v1",
                "rows": ["01"],
                "destination_before_sha256": shutdown.DESTINATION_INITIAL_SHA256,
                "destination_after_sha256": "a" * 64,
            },
            final=True,
        )

        with (
            patch.object(shutdown, "load_execution_rows", return_value=rows),
            patch.object(shutdown, "validate_authority", return_value=f"{shutdown.AUTHORITY_REF}:3-3"),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "not bound"),
        ):
            shutdown.validate_initial_state(self.args, rows)

        self.assertEqual(source_text, source.read_text(encoding="utf-8"))

    def test_transfer_receipts_follow_digest_chain_not_filename_order(self) -> None:
        second_before = "b" * 64
        second_after = "c" * 64
        shutdown.write_private_json(
            self.receipts / "transfer-99.json",
            {
                "schema": "omo-source1376-transfer/v1",
                "destination_before_sha256": shutdown.DESTINATION_INITIAL_SHA256,
                "destination_after_sha256": second_before,
            },
            final=True,
        )
        shutdown.write_private_json(
            self.receipts / "transfer-01.json",
            {
                "schema": "omo-source1376-transfer/v1",
                "destination_before_sha256": second_before,
                "destination_after_sha256": second_after,
            },
            final=True,
        )

        receipts = shutdown.transfer_receipts(self.receipts)

        self.assertEqual(shutdown.DESTINATION_INITIAL_SHA256, receipts[0]["destination_before_sha256"])
        self.assertEqual(second_after, receipts[1]["destination_after_sha256"])


if __name__ == "__main__":
    unittest.main()
