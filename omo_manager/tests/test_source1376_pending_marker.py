from __future__ import annotations

import hashlib
import signal
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from omo_manager import omo_source1376_pending_marker_prepare as marker
from omo_manager import omo_source1376_row06_prepare as row06
from omo_manager import omo_source1376_shared_stage_prepare as shared
from omo_manager import omo_source1376_shutdown as shutdown
from omo_manager.omo_agent_status import TaskFrontmatterError


def task_text(spec: marker.MarkerRow) -> str:
    items = tuple(f"queue item {index}" for index in range(1, 7 if spec.row_id == "09" else 3))
    lines = [
        "---",
        "version: v1.0.0",
        "status: blocked",
        "blocked_on: exact historical blocker",
        f"runat: agent_managers:{18 if spec.row_id == '09' else 45}",
        "tool: codex",
        "managerat: amh:2",
        "is_manager: true",
        "pending_task_items:",
        *(f"  - {item}" for item in items),
        "---",
    ]
    while len(lines) < spec.markers[0].line - 1:
        lines.append(f"retained evidence line {len(lines) + 1}")
    for index, disposition in enumerate(spec.markers):
        while len(lines) < disposition.line - 1:
            lines.append("")
        lines.extend(("(pending)", disposition.pointer))
        if index + 1 < len(spec.markers):
            while len(lines) < spec.markers[index + 1].line - 1:
                lines.append("")
    lines.extend(("", "terminal retained evidence"))
    return "\n".join(lines) + "\n"


def plan_row(row_id: str, task_ref: str, text: str) -> shutdown.PlanRow:
    metadata = shutdown.require_v1_metadata(text)
    return shutdown.PlanRow(
        row_id,
        task_ref,
        metadata.status,
        metadata.is_manager,
        metadata.runat,
        metadata.managerat,
        len(metadata.pending_task_items),
        hashlib.sha256(text.encode()).hexdigest(),
        shutdown.queue_sha256(metadata.pending_task_items),
        "HOLD-PFX",
        (),
    )


def inventory_continuation() -> marker.InventoryContinuation:
    return marker.InventoryContinuation(
        [{"task": marker.INVENTORY_CONTINUATION_TASK, "sha256": "1" * 64, "mode": "0644", "size": 100}],
        [
            {"task": "mem1290_prepacket.md", "sha256": "2" * 64, "mode": "0644", "size": 150},
            {"task": marker.INVENTORY_CONTINUATION_TASK, "sha256": "3" * 64, "mode": "0644", "size": 200},
        ],
    )


class Source1376PendingMarkerTests(unittest.TestCase):
    def test_inventory_continuation_requires_canonical_superset(self) -> None:
        continuation = inventory_continuation()
        marker.validate_inventory_continuation(continuation)
        invalid = (
            marker.InventoryContinuation(continuation.historical, continuation.current[:1]),
            marker.InventoryContinuation(continuation.historical, list(reversed(continuation.current))),
            marker.InventoryContinuation(continuation.historical, [continuation.current[0], continuation.current[0], continuation.current[1]]),
            marker.InventoryContinuation(
                continuation.historical,
                [continuation.current[0], {**continuation.current[1], "mode": "0640"}],
            ),
            marker.InventoryContinuation(
                continuation.historical,
                [continuation.current[0], {**continuation.current[1], "task": "../mem1290_prereq.md"}],
            ),
        )
        for candidate in invalid:
            with self.subTest(candidate=candidate), self.assertRaises(TaskFrontmatterError):
                marker.validate_inventory_continuation(candidate)

    def test_inventory_custody_records_preserve_full_queue_blocker_and_ownership(self) -> None:
        texts = (
            "---\nversion: v1.0.0\nstatus: blocked\nblocked_on: exact packet blocker\nrunat: vldr:10\ntool: codex\nmanagerat: vldr:0\nis_manager: false\npending_task_items:\n  - packet item\n---\npacket evidence\n",
            "---\nversion: v1.0.0\nstatus: long_running\nblocked_on: exact prerequisite blocker\nrunat: vldr:9\ntool: codex\nmanagerat: vldr:0\nis_manager: false\npending_task_items:\n  - first prerequisite\n  - second prerequisite\n---\nprerequisite evidence\n",
        )
        manifests = [
            {"task": task, "sha256": hashlib.sha256(text.encode()).hexdigest(), "mode": "0644", "size": len(text.encode())}
            for task, text in zip(("mem1290_prepacket.md", marker.INVENTORY_CONTINUATION_TASK), texts, strict=True)
        ]
        continuation = marker.InventoryContinuation(
            [{"task": marker.INVENTORY_CONTINUATION_TASK, "sha256": "1" * 64, "mode": "0644", "size": 100}],
            manifests,
        )
        records = [marker.inventory_custody_record(manifest, text.encode()) for manifest, text in zip(manifests, texts, strict=True)]

        marker.validate_inventory_continuation(continuation)
        marker.validate_inventory_custody_records(records, continuation)
        self.assertEqual(list(texts), [record["full_text"] for record in records])
        self.assertEqual([["packet item"], ["first prerequisite", "second prerequisite"]], [record["pending_items"] for record in records])
        self.assertEqual(["exact packet blocker", "exact prerequisite blocker"], [record["blocked_on"] for record in records])
        self.assertEqual(["vldr:10", "vldr:9"], [record["target"] for record in records])

    def test_inventory_continuation_preserves_historical_binding_and_rechecks_current(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        execution = shutdown.Args(root, root / "plan", root / "binding", root / "authority", root / "receipts", root / "packet")
        shared_args = shared.Args(execution, root / "r6", "b" * 64, root / "r6a", root / "shared", "c" * 64, root / "shared-a", False, True)
        args = marker.Args(shared_args, root / "marker", "d" * 64, root / "marker-a", False, root / "envelope")
        continuation = inventory_continuation()
        base = {"schema": "base"}

        def current(candidate: shutdown.Args, expected: list[dict[str, object]] | None = None):
            self.assertIs(candidate, execution)
            self.assertIsNone(expected)
            return base, continuation.current

        with patch.object(row06, "base_prepared_binding_value", current):
            original = row06.base_prepared_binding_value
            with marker.inventory_continuation_scope(args, continuation):
                self.assertEqual((base, continuation.current), row06.base_prepared_binding_value(execution))
                self.assertEqual(
                    (base, continuation.historical),
                    row06.base_prepared_binding_value(execution, continuation.historical),
                )
                with self.assertRaisesRegex(TaskFrontmatterError, "historical inventory continuation changed"):
                    row06.base_prepared_binding_value(execution, continuation.current)
            self.assertIs(row06.base_prepared_binding_value, original)

    def test_inventory_continuation_rejects_later_current_drift(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        execution = shutdown.Args(root, root / "plan", root / "binding", root / "authority", root / "receipts", root / "packet")
        shared_args = shared.Args(execution, root / "r6", "b" * 64, root / "r6a", root / "shared", "c" * 64, root / "shared-a", False, True)
        args = marker.Args(shared_args, root / "marker", "d" * 64, root / "marker-a", False, root / "envelope")
        continuation = inventory_continuation()
        changed = marker.InventoryContinuation(
            continuation.historical,
            [continuation.current[0], {**continuation.current[1], "sha256": "4" * 64, "size": 300}],
        )

        with patch.object(row06, "base_prepared_binding_value", return_value=({}, changed.current)):
            with marker.inventory_continuation_scope(args, continuation):
                with self.assertRaisesRegex(TaskFrontmatterError, "current inventory continuation changed"):
                    row06.base_prepared_binding_value(execution, continuation.historical)

    def test_report_only_postimage_preserves_queue_pointers_and_evidence(self) -> None:
        spec = marker.SPEC_BY_ROW["09"]
        text = task_text(spec)
        before = shutdown.require_v1_metadata(text)

        after, records = marker.marker_postimage(text, spec)

        metadata = shutdown.require_v1_metadata(after)
        self.assertFalse(shutdown.has_pending_marker(after))
        self.assertEqual(before, metadata)
        self.assertEqual([value.line for value in spec.markers], [int(record["line"]) for record in records])
        for value in spec.markers:
            self.assertIn(value.pointer, after)
            self.assertIn(value.report_sha256, after)
            self.assertIn(value.retained_summary, after)
        self.assertIn("terminal retained evidence", after)

    def test_postimage_rejects_human_or_shifted_marker(self) -> None:
        spec = marker.SPEC_BY_ROW["24"]
        text = task_text(spec).replace(spec.markers[0].pointer, "human request without agent provenance")
        with self.assertRaisesRegex(TaskFrontmatterError, "marker line"):
            marker.marker_postimage(text, spec)

    def test_overlay_delegates_and_restores_in_both_nesting_orders(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        execution = shutdown.Args(
            root,
            root / "plan",
            root / "binding",
            root / "authority",
            root / "receipts",
            root / "packet",
            root / "prepared",
            "a" * 64,
            False,
            False,
            root / "approval",
        )
        shared_args = shared.Args(execution, root / "r6", "b" * 64, root / "r6a", root / "shared", "c" * 64, root / "shared-a", False, True)
        args = marker.Args(shared_args, root / "marker", "d" * 64, root / "marker-a", False, root / "envelope")
        base = {"rows": []}
        overlaid = {"rows": ["overlaid"]}
        binding = {"implementation": {"sha256": "e" * 64}}
        approval = b"approval"
        original = shutdown.prepared_binding_value

        def outer(candidate: shutdown.Args) -> dict[str, object]:
            self.assertIs(candidate, execution)
            return base

        shutdown.prepared_binding_value = outer
        self.addCleanup(setattr, shutdown, "prepared_binding_value", original)
        with (
            patch.object(marker, "load_binding", return_value=(binding, "d" * 64, approval, [])),
            patch.object(marker, "marker_artifact_rows", return_value=frozenset({"09"})),
            patch.object(marker, "overlay_prepared_binding", return_value=overlaid) as overlay,
            patch.object(marker, "validate_marker_chain"),
            patch.object(shutdown, "load_execution_rows", return_value={}),
            patch.object(shutdown, "prepared_binding_rows", return_value={}),
        ):
            with marker.prepared_binding_overlay_scope(args, binding, "d" * 64, approval, inventory_continuation()):
                self.assertIs(shutdown.prepared_binding_value(execution), overlaid)

                @contextmanager
                def nested_row06():
                    active = shutdown.prepared_binding_value

                    def row06_provider(candidate: shutdown.Args) -> dict[str, object] | None:
                        return active(candidate)

                    shutdown.prepared_binding_value = row06_provider
                    try:
                        yield
                    finally:
                        shutdown.prepared_binding_value = active

                with nested_row06():
                    self.assertIs(shutdown.prepared_binding_value(execution), overlaid)
            self.assertIs(shutdown.prepared_binding_value, outer)
            self.assertGreaterEqual(overlay.call_count, 2)

            @contextmanager
            def outer_row06():
                prior = shutdown.prepared_binding_value

                def row06_provider(candidate: shutdown.Args) -> dict[str, object] | None:
                    return prior(candidate)

                shutdown.prepared_binding_value = row06_provider
                try:
                    yield
                finally:
                    shutdown.prepared_binding_value = prior

            with outer_row06():
                row06_provider = shutdown.prepared_binding_value
                with marker.prepared_binding_overlay_scope(args, binding, "d" * 64, approval, inventory_continuation()):
                    self.assertIs(shutdown.prepared_binding_value(execution), overlaid)
                self.assertIs(shutdown.prepared_binding_value, row06_provider)
            self.assertIs(shutdown.prepared_binding_value, outer)

    def test_marker_journal_survives_failure_and_resumes_to_receipt(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        receipts = root / "receipts"
        receipts.mkdir(mode=0o700)
        source = root / "row09.md"
        before = task_text(marker.SPEC_BY_ROW["09"])
        after, _records = marker.marker_postimage(before, marker.SPEC_BY_ROW["09"])
        source.write_text(before, encoding="utf-8")
        execution = shutdown.Args(root, root / "plan", root / "binding", root / "authority", receipts, root / "packet", root / "prepared", "a" * 64, False, False, root / "approval")
        shared_args = shared.Args(execution, root / "r6", "b" * 64, root / "r6a", root / "shared", "c" * 64, root / "shared-a", False, True)
        args = marker.Args(shared_args, root / "marker", "d" * 64, root / "marker-a", False, root / "envelope")
        row_before = plan_row("09", source.name, before)
        row_after = replace(row_before, task_sha256=hashlib.sha256(after.encode()).hexdigest())
        rows = {"09": row_before}
        disposition = {
            "task": source.name,
            "before_sha256": row_before.task_sha256,
            "before_text": before,
            "marker_after_sha256": row_after.task_sha256,
            "marker_after_text": after,
        }
        journal_value = {
            "schema": marker.JOURNAL_SCHEMA,
            "row": "09",
            "expected_destination_sha256": "f" * 64,
        }
        held = Mock()

        with (
            patch.object(marker, "disposition_map", return_value={"09": disposition}),
            patch.object(marker, "completed_transfer_groups", return_value=()),
            patch.object(marker, "transfer_prefix_before", return_value=()),
            patch.object(marker, "marker_journal_value", return_value=journal_value),
            patch.object(marker, "validate_marker_journal"),
            patch.object(marker, "root_transfer_journal_for_row", return_value=None),
            patch.object(shutdown, "effective_execution_rows", return_value={"09": row_after}),
            patch.object(marker, "marker_receipt_value", return_value={"schema": "test-marker-receipt"}),
            patch.object(marker, "validate_marker_receipt"),
        ):
            failing = Mock(side_effect=RuntimeError("crash after marker write"))
            with self.assertRaisesRegex(RuntimeError, "crash after marker write"):
                marker.commit_marker_locked(args, {}, "d" * 64, b"approval", rows, "09", "f" * 64, (source,), held, failing)
            self.assertEqual(after, source.read_text(encoding="utf-8"))
            self.assertTrue(marker.marker_journal_path(execution, "09").is_file())
            self.assertFalse(marker.marker_receipt_path(execution, "09").exists())

            succeeding = Mock(return_value={"rows": ["09"]})
            result = marker.commit_marker_locked(args, {}, "d" * 64, b"approval", rows, "09", "f" * 64, (source,), held, succeeding)
            self.assertEqual({"rows": ["09"]}, result)
            self.assertFalse(marker.marker_journal_path(execution, "09").exists())
            self.assertTrue(marker.marker_receipt_path(execution, "09").is_file())
            succeeding.assert_called_once()

    def test_standard_transfer_without_marker_chain_is_rejected(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        receipts = root / "receipts"
        receipts.mkdir(mode=0o700)
        execution = shutdown.Args(root, root / "plan", root / "binding", root / "authority", receipts, root / "packet", root / "prepared", "a" * 64, False, False, root / "approval")
        shared_args = shared.Args(execution, root / "r6", "b" * 64, root / "r6a", root / "shared", "c" * 64, root / "shared-a", False, True)
        args = marker.Args(shared_args, root / "marker", "d" * 64, root / "marker-a", False, root / "envelope")
        shutdown.write_private_json(marker.marker_standard_receipt_path(execution, "09"), {"rows": ["09"]}, final=True)
        with self.assertRaisesRegex(TaskFrontmatterError, "lacks its signed marker disposition chain"):
            marker.marker_artifact_rows(args, "d" * 64, b"approval")

    def test_recovery_rejects_unknown_source_postimage(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        receipts = root / "receipts"
        receipts.mkdir(mode=0o700)
        source = root / "row09.md"
        before = task_text(marker.SPEC_BY_ROW["09"])
        after, _records = marker.marker_postimage(before, marker.SPEC_BY_ROW["09"])
        source.write_text("unknown postimage\n", encoding="utf-8")
        execution = shutdown.Args(root, root / "plan", root / "binding", root / "authority", receipts, root / "packet", root / "prepared", "a" * 64, False, False, root / "approval")
        shared_args = shared.Args(execution, root / "r6", "b" * 64, root / "r6a", root / "shared", "c" * 64, root / "shared-a", False, True)
        args = marker.Args(shared_args, root / "marker", "d" * 64, root / "marker-a", False, root / "envelope")
        row_before = plan_row("09", source.name, before)
        rows = {"09": replace(row_before, task_sha256=hashlib.sha256(after.encode()).hexdigest())}
        disposition = {
            "task": source.name,
            "before_sha256": row_before.task_sha256,
            "before_text": before,
            "marker_after_sha256": rows["09"].task_sha256,
            "marker_after_text": after,
        }
        journal_path = marker.marker_journal_path(execution, "09")
        shutdown.write_private_json(journal_path, {"schema": marker.JOURNAL_SCHEMA, "row": "09", "expected_destination_sha256": "f" * 64}, final=False)
        with (
            patch.object(marker, "disposition_map", return_value={"09": disposition}),
            patch.object(marker, "validate_marker_journal"),
            patch.object(marker, "root_transfer_journal_for_row", return_value=None),
            self.assertRaisesRegex(TaskFrontmatterError, "unknown postimage"),
        ):
            marker.commit_marker_locked(args, {}, "d" * 64, b"approval", rows, "09", "f" * 64, (source,), Mock(), Mock())
        self.assertEqual("unknown postimage\n", source.read_text(encoding="utf-8"))
        self.assertTrue(journal_path.is_file())

    def test_runtime_restores_every_hook_after_failure(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        execution = shutdown.Args(root, root / "plan", root / "binding", root / "authority", root / "receipts", root / "packet")
        shared_args = shared.Args(execution, root / "r6", "b" * 64, root / "r6a", root / "shared", "c" * 64, root / "shared-a", False, True)
        args = marker.Args(shared_args, root / "marker", "d" * 64, root / "marker-a", False, root / "envelope")
        original_scope = row06.prepared_binding_extension_scope
        original_transfer = shutdown.transfer_rows
        original_run_main = shared.run_main_until_second_stage
        with self.assertRaisesRegex(RuntimeError, "stop"):
            with marker.runtime_scope(args, {}, "d" * 64, b"approval", {}, inventory_continuation()):
                raise RuntimeError("stop")
        self.assertIs(row06.prepared_binding_extension_scope, original_scope)
        self.assertIs(shutdown.transfer_rows, original_transfer)
        self.assertIs(shared.run_main_until_second_stage, original_run_main)

    def test_fresh_initial_state_scan_runs_under_root_and_file_locks(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        execution = shutdown.Args(root, root / "plan", root / "binding", root / "authority", root / "receipts", root / "packet")
        shared_args = shared.Args(execution, root / "r6", "b" * 64, root / "r6a", root / "shared", "c" * 64, root / "shared-a", False, True)
        args = marker.Args(shared_args, root / "marker", "d" * 64, root / "marker-a", True, root / "envelope")
        text = task_text(marker.SPEC_BY_ROW["09"])
        rows = {"09": plan_row("09", "row09.md", text)}
        continuation = inventory_continuation()
        state = {"root": False, "file_locks": 0}

        @contextmanager
        def root_lock(*_args: object, **_kwargs: object):
            self.assertFalse(state["root"])
            state["root"] = True
            try:
                yield
            finally:
                state["root"] = False

        @contextmanager
        def target_lock(*_args: object, **_kwargs: object):
            self.assertTrue(state["root"])
            yield

        @contextmanager
        def file_lock(*_args: object, **_kwargs: object):
            self.assertTrue(state["root"])
            state["file_locks"] += 1
            try:
                yield
            finally:
                state["file_locks"] -= 1

        def locked_initial_scan(*_args: object, **_kwargs: object) -> None:
            self.assertTrue(state["root"])
            self.assertGreater(state["file_locks"], 0)
            raise TaskFrontmatterError("locked initial checkpoint")

        @contextmanager
        def unlocked(*_args: object, **_kwargs: object):
            yield

        with (
            patch.object(shutdown, "path_entry_exists", return_value=False),
            patch.object(row06, "prepared_binding_extension_scope", unlocked),
            patch.object(shutdown, "root_membership_lock", root_lock),
            patch.object(shutdown, "task_target_lock", target_lock),
            patch.object(shutdown, "task_file_lock", file_lock),
            patch.object(shutdown, "markdown_paths", return_value=(root / "row09.md",)),
            patch.object(marker, "marker_lock_paths", return_value=(root / "row09.md",)),
            patch.object(marker, "validate_initial_state_locked", side_effect=locked_initial_scan),
            patch.object(marker, "build_binding") as build_binding,
            self.assertRaisesRegex(TaskFrontmatterError, "locked initial checkpoint"),
        ):
            marker.publish_and_transfer_first(args, rows, continuation)
        self.assertEqual({"root": False, "file_locks": 0}, state)
        build_binding.assert_not_called()

    def test_locked_initial_state_does_not_reacquire_real_flocks(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        task = root / "task.md"
        task.touch(mode=0o600)
        receipts = root / "receipts"
        receipts.mkdir(mode=0o700)
        execution = shutdown.Args(root, root / "plan", root / "binding", root / "authority", receipts, root / "packet")
        locked_paths = tuple(
            sorted(
                {
                    task,
                    execution.plan,
                    execution.binding,
                    execution.authority,
                    Path(shutdown.__file__).resolve(),
                    root / "TODO.md",
                    root / shutdown.TRANSFER_JOURNAL,
                    root / shutdown.LEGACY_TRANSFER_JOURNAL,
                }
            )
        )

        def timeout_handler(_signum: int, _frame: object) -> None:
            raise TimeoutError("nested flock acquisition hung")

        prior_handler = signal.signal(signal.SIGALRM, timeout_handler)
        signal.setitimer(signal.ITIMER_REAL, 2.0)
        try:
            with shutdown.root_membership_lock(root):
                with ExitStack() as locks:
                    for locked_path in locked_paths:
                        locks.enter_context(shutdown.task_file_lock(locked_path))
                    held = shutdown._HeldPreparedLocks(shutdown._HELD_PREPARED_LOCKS_KEY, root, (task,), locked_paths)
                    with (
                        patch.object(
                            shutdown,
                            "validate_operation_bindings_locked",
                            side_effect=TaskFrontmatterError("locked validation reached"),
                        ) as validate_bindings,
                        self.assertRaisesRegex(TaskFrontmatterError, "locked validation reached"),
                    ):
                        marker.validate_initial_state_locked(execution, {}, held)
                    held.invalidate()
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0.0)
            _ = signal.signal(signal.SIGALRM, prior_handler)
        validate_bindings.assert_called_once_with(execution, {})

    def test_tampered_shared_stage_stops_before_binding_or_first_transfer(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        execution = shutdown.Args(root, root / "plan", root / "binding", root / "authority", root / "receipts", root / "packet")
        shared_args = shared.Args(execution, root / "r6", "b" * 64, root / "r6a", root / "shared", "c" * 64, root / "shared-a", False, True)
        args = marker.Args(shared_args, root / "marker", "d" * 64, root / "marker-a", True, root / "envelope")
        text = task_text(marker.SPEC_BY_ROW["09"])
        rows = {"09": plan_row("09", "row09.md", text)}
        continuation = inventory_continuation()

        @contextmanager
        def unlocked(*_args: object, **_kwargs: object):
            yield

        with (
            patch.object(shutdown, "path_entry_exists", return_value=False),
            patch.object(row06, "prepared_binding_extension_scope", unlocked),
            patch.object(marker, "validate_initial_state_locked"),
            patch.object(shutdown, "root_membership_lock", unlocked),
            patch.object(shutdown, "task_target_lock", unlocked),
            patch.object(shutdown, "task_file_lock", unlocked),
            patch.object(shutdown, "markdown_paths", return_value=()),
            patch.object(marker, "marker_lock_paths", return_value=()),
            patch.object(shutdown, "validate_operation_bindings_locked"),
            patch.object(shutdown, "validate_escrow_custody_locked"),
            patch.object(marker, "initial_receipt_manifest"),
            patch.object(
                shared,
                "load_binding",
                return_value=({}, "e" * 64, b"approval", {}, continuation.historical),
            ),
            patch.object(
                shared,
                "validate_live_stage_authority",
                side_effect=TaskFrontmatterError("tampered row 39"),
            ),
            patch.object(marker, "build_binding") as build_binding,
            patch.object(marker, "write_immutable") as write_immutable,
            patch.object(marker, "commit_marker_locked") as commit_marker,
            patch.object(shutdown, "replace_if_unchanged_locked") as replace_task,
            self.assertRaisesRegex(TaskFrontmatterError, "tampered row 39"),
        ):
            marker.publish_and_transfer_first(args, rows, continuation)
        build_binding.assert_not_called()
        write_immutable.assert_not_called()
        commit_marker.assert_not_called()
        replace_task.assert_not_called()

    def test_final_main_custody_drift_stops_before_envelope(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        execution = shutdown.Args(root, root / "plan", root / "binding", root / "authority", root / "receipts", root / "packet")
        shared_args = shared.Args(execution, root / "r6", "b" * 64, root / "r6a", root / "shared", "c" * 64, root / "shared-a", False, True)
        args = marker.Args(shared_args, root / "marker", "d" * 64, root / "marker-a", False, root / "envelope")
        text = task_text(marker.SPEC_BY_ROW["09"])
        rows = {"09": plan_row("09", "row09.md", text)}

        @contextmanager
        def unlocked(*_args: object, **_kwargs: object):
            yield

        with (
            patch.object(row06, "prepared_binding_extension_scope", unlocked),
            patch.object(marker, "prepared_binding_overlay_scope", unlocked),
            patch.object(shutdown, "effective_execution_rows", return_value=rows),
            patch.object(shutdown, "root_membership_lock", unlocked),
            patch.object(shutdown, "task_target_lock", unlocked),
            patch.object(shutdown, "task_file_lock", unlocked),
            patch.object(shutdown, "markdown_paths", return_value=()),
            patch.object(marker, "marker_lock_paths", return_value=()),
            patch.object(shutdown, "validate_operation_bindings_locked"),
            patch.object(marker, "validate_marker_chain"),
            patch.object(shutdown, "path_entry_exists", return_value=False),
            patch.object(
                marker,
                "validate_final_main_custody_locked",
                side_effect=TaskFrontmatterError("destination receipt drift"),
            ),
            patch.object(marker, "immutable_anchor") as immutable_anchor,
            patch.object(marker, "write_immutable") as write_immutable,
            self.assertRaisesRegex(TaskFrontmatterError, "destination receipt drift"),
        ):
            marker.build_envelope(args, {}, "d" * 64, b"approval", inventory_continuation())
        immutable_anchor.assert_not_called()
        write_immutable.assert_not_called()

    def test_row09_recovery_rejects_invalid_row37_stage_before_mutation(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        receipts = root / "receipts"
        receipts.mkdir(mode=0o700)
        source = root / "row09.md"
        before = task_text(marker.SPEC_BY_ROW["09"])
        source.write_text(before, encoding="utf-8")
        execution = shutdown.Args(root, root / "plan", root / "binding", root / "authority", receipts, root / "packet")
        shared_args = shared.Args(execution, root / "r6", "b" * 64, root / "r6a", root / "shared", "c" * 64, root / "shared-a", False, True)
        args = marker.Args(shared_args, root / "marker", "d" * 64, root / "marker-a", False, root / "envelope")
        rows = {"09": plan_row("09", source.name, before)}
        continuation = inventory_continuation()
        journal_path = marker.marker_journal_path(execution, "09")
        journal_payload = shutdown.write_private_json(journal_path, {"schema": marker.JOURNAL_SCHEMA, "row": "09"}, final=False)

        @contextmanager
        def unlocked(*_args: object, **_kwargs: object):
            yield

        with (
            patch.object(shutdown, "root_membership_lock", unlocked),
            patch.object(shutdown, "task_target_lock", unlocked),
            patch.object(shutdown, "task_file_lock", unlocked),
            patch.object(shutdown, "markdown_paths", return_value=(source,)),
            patch.object(marker, "marker_lock_paths", return_value=()),
            patch.object(shutdown, "validate_operation_bindings_locked"),
            patch.object(marker, "validate_marker_chain"),
            patch.object(marker, "load_binding", return_value=({}, "d" * 64, b"approval", continuation.historical)),
            patch.object(
                shared,
                "load_binding",
                return_value=({}, "c" * 64, b"shared approval", {}, continuation.historical),
            ),
            patch.object(
                shared,
                "validate_live_stage_authority",
                side_effect=TaskFrontmatterError("invalid row 37 stage"),
            ),
            patch.object(marker, "commit_marker_locked") as commit_marker,
            self.assertRaisesRegex(TaskFrontmatterError, "invalid row 37 stage"),
        ):
            marker.commit_marker_with_locks(args, {}, "d" * 64, b"approval", rows, rows, continuation, "09", "f" * 64, Mock())
        self.assertEqual(before, source.read_text(encoding="utf-8"))
        self.assertEqual(journal_payload, journal_path.read_bytes())
        self.assertFalse(marker.marker_standard_receipt_path(execution, "09").exists())
        self.assertFalse(marker.marker_receipt_path(execution, "09").exists())
        commit_marker.assert_not_called()

    def test_row24_recovery_rejects_incomplete_transfer_prefix_before_mutation(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        receipts = root / "receipts"
        receipts.mkdir(mode=0o700)
        source = root / "row24.md"
        before = task_text(marker.SPEC_BY_ROW["24"])
        source.write_text(before, encoding="utf-8")
        execution = shutdown.Args(root, root / "plan", root / "binding", root / "authority", receipts, root / "packet")
        shared_args = shared.Args(execution, root / "r6", "b" * 64, root / "r6a", root / "shared", "c" * 64, root / "shared-a", False, True)
        args = marker.Args(shared_args, root / "marker", "d" * 64, root / "marker-a", False, root / "envelope")
        rows = {"24": plan_row("24", source.name, before)}
        continuation = inventory_continuation()
        journal_path = marker.marker_journal_path(execution, "24")
        journal_payload = shutdown.write_private_json(journal_path, {"schema": marker.JOURNAL_SCHEMA, "row": "24"}, final=False)

        @contextmanager
        def unlocked(*_args: object, **_kwargs: object):
            yield

        with (
            patch.object(shutdown, "root_membership_lock", unlocked),
            patch.object(shutdown, "task_target_lock", unlocked),
            patch.object(shutdown, "task_file_lock", unlocked),
            patch.object(shutdown, "markdown_paths", return_value=(source,)),
            patch.object(marker, "marker_lock_paths", return_value=()),
            patch.object(shutdown, "validate_operation_bindings_locked"),
            patch.object(marker, "validate_marker_chain"),
            patch.object(marker, "load_binding", return_value=({}, "d" * 64, b"approval", continuation.historical)),
            patch.object(
                shared,
                "load_binding",
                return_value=({}, "c" * 64, b"shared approval", {}, continuation.historical),
            ),
            patch.object(shared, "validate_live_stage_authority"),
            patch.object(marker, "completed_transfer_groups", return_value=(("01",),)),
            patch.object(marker, "transfer_prefix_before", return_value=(("01",), ("17",))),
            patch.object(shutdown, "validate_escrow_custody_locked") as validate_escrow,
            patch.object(marker, "commit_marker_locked") as commit_marker,
            self.assertRaisesRegex(TaskFrontmatterError, "row 24 transfer prefix changed"),
        ):
            marker.commit_marker_with_locks(args, {}, "d" * 64, b"approval", rows, rows, continuation, "24", "f" * 64, Mock())
        self.assertEqual(before, source.read_text(encoding="utf-8"))
        self.assertEqual(journal_payload, journal_path.read_bytes())
        self.assertFalse(marker.marker_standard_receipt_path(execution, "24").exists())
        self.assertFalse(marker.marker_receipt_path(execution, "24").exists())
        validate_escrow.assert_not_called()
        commit_marker.assert_not_called()


if __name__ == "__main__":
    unittest.main()
