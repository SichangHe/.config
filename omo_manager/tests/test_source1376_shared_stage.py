from __future__ import annotations

import hashlib
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from omo_manager import omo_source1376_shared_stage_prepare as shared
from omo_manager import omo_source1376_shutdown as shutdown
from omo_manager.omo_agent_status import parse_task_metadata


def task_text(
    runat: str,
    items: tuple[str, ...] = (),
    *,
    is_manager: bool = False,
    managerat: str = "mgr:1",
) -> str:
    lines = [
        "---",
        "version: v1.0.0",
        "status: blocked",
        "blocked_on: historical shutdown",
        f"runat: {runat}",
        "tool: codex",
        f"managerat: {managerat}",
        f"is_manager: {str(is_manager).lower()}",
    ]
    if items:
        lines.extend(("pending_task_items:", *(f"  - {item}" for item in items)))
    else:
        lines.append("pending_task_items: []")
    lines.extend(("---", "retained evidence"))
    return "\n".join(lines) + "\n"


def plan_row(row_id: str, task_ref: str, text: str) -> shutdown.PlanRow:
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
        task_sha256=hashlib.sha256(text.encode()).hexdigest(),
        queue_sha256=shutdown.queue_sha256(metadata.pending_task_items),
        transfer="HOLD-PFX" if metadata.pending_task_items else "-",
        flags=(),
    )


class Source1376SharedStageTests(unittest.TestCase):
    temp: tempfile.TemporaryDirectory[str]
    root: Path
    receipts: Path
    packet: Path
    prepared: Path
    approval: Path
    row06_binding: Path
    row06_approval: Path
    execution: shutdown.Args
    args: shared.Args

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.receipts = self.root / "receipts"
        self.receipts.mkdir(mode=0o700)
        self.packet = self.root.parent / f"{self.root.name}-packet.json"
        self.addCleanup(self.packet.unlink, missing_ok=True)
        self.prepared = self.root.parent / f"{self.root.name}-prepared.json"
        self.approval = self.root.parent / f"{self.root.name}-approval.json"
        self.row06_binding = self.root.parent / f"{self.root.name}-row06.json"
        self.row06_approval = self.root.parent / f"{self.root.name}-row06-approval.json"
        for path in (self.prepared, self.approval, self.row06_binding, self.row06_approval):
            self.addCleanup(path.unlink, missing_ok=True)
        self.execution = shutdown.Args(
            self.root,
            self.root / "plan.md",
            self.root / "binding.json",
            self.root / "authority.txt",
            self.receipts,
            self.packet,
            self.root / "base-prepared.json",
            "a" * 64,
            False,
            False,
            self.root / "base-approval.json",
        )
        self.args = shared.Args(
            self.execution,
            self.row06_binding,
            "b" * 64,
            self.row06_approval,
            self.prepared,
            "c" * 64,
            self.approval,
            False,
            True,
        )

    def stage_binding(self) -> dict[str, object]:
        return {
            "implementation": {"sha256": "d" * 64},
            "stages": [
                {
                    "row": "39",
                    "task": "row39.md",
                    "sha256": "3" * 64,
                    "queue_sha256": shutdown.queue_sha256(()),
                    "pending_items": [],
                },
                {
                    "row": "40",
                    "task": "row40.md",
                    "sha256": "4" * 64,
                    "queue_sha256": shutdown.queue_sha256(("move exactly once",)),
                    "pending_items": ["move exactly once"],
                },
                {
                    "row": "37",
                    "task": "row37.md",
                    "sha256": "7" * 64,
                    "queue_sha256": shutdown.queue_sha256(()),
                    "pending_items": [],
                },
                {
                    "row": "36",
                    "task": "row36.md",
                    "sha256": "6" * 64,
                    "queue_sha256": shutdown.queue_sha256(("deferred queue",)),
                    "pending_items": ["deferred queue"],
                },
            ],
        }

    def write_todo(self, task: Path, survivor: Path) -> None:
        self.root.joinpath("TODO.md").write_text(
            f"current:\n{task.name} agent_managers:59\n{survivor.name} agent_managers:59\n\nhuman pending:\n\nlow priority:\n\nprevious:\n",
            encoding="utf-8",
        )

    def test_commit_first_stage_preserves_exact_survivor_and_signed_provenance(self) -> None:
        source_text = task_text("agent_managers:59")
        survivor_text = task_text("agent_managers:59", ("move exactly once",), managerat="agent_managers:57")
        source = self.root / "row39.md"
        survivor = self.root / "row40.md"
        source.write_text(source_text, encoding="utf-8")
        survivor.write_text(survivor_text, encoding="utf-8")
        self.write_todo(source, survivor)
        rows = {
            "39": plan_row("39", source.name, source_text),
            "40": plan_row("40", survivor.name, survivor_text),
        }
        binding = self.stage_binding()
        approval_payload = b"reviewed approval\n"

        with (
            patch.object(shutdown, "validate_operation_bindings_locked"),
            patch.object(shutdown, "validate_escrow_custody_locked"),
            patch.object(
                shutdown,
                "authoritative_active_target_task_paths",
                side_effect=((source, survivor), (source, survivor), (survivor,)),
            ),
            patch.object(shutdown, "exact_pane_id", return_value=""),
            patch.object(shutdown, "ensure_manager_has_no_active_children"),
        ):
            receipt = shared.commit_stage_locked(
                self.args,
                rows,
                binding,
                self.args.prepared_binding_sha256,
                approval_payload,
                shared.FIRST_STAGE,
            )

        source_metadata = shutdown.require_v1_metadata(source.read_text(encoding="utf-8"))
        self.assertEqual("done", source_metadata.status)
        self.assertFalse(source_metadata.pending_task_items)
        self.assertEqual(survivor_text, survivor.read_text(encoding="utf-8"))
        self.assertEqual("missing-target", receipt["mode"])
        disposition = receipt["supplemental_disposition"]
        self.assertIsInstance(disposition, dict)
        assert isinstance(disposition, dict)
        self.assertEqual("39", disposition["closed_row"])
        self.assertEqual("40", disposition["surviving_row"])
        self.assertEqual(hashlib.sha256(approval_payload).hexdigest(), disposition["review_approval_sha256"])
        self.assertTrue((self.receipts / "close-39.json").is_file())
        self.assertFalse((self.receipts / ".close-39.journal.json").exists())

    def test_commit_first_stage_rejects_shared_owner_drift_without_mutation(self) -> None:
        source_text = task_text("agent_managers:59")
        survivor_text = task_text("agent_managers:59", ("preserve",))
        source = self.root / "row39.md"
        survivor = self.root / "row40.md"
        source.write_text(source_text, encoding="utf-8")
        survivor.write_text(survivor_text, encoding="utf-8")
        self.write_todo(source, survivor)
        todo_text = (self.root / "TODO.md").read_text(encoding="utf-8")
        rows = {
            "39": plan_row("39", source.name, source_text),
            "40": plan_row("40", survivor.name, survivor_text),
        }

        with (
            patch.object(shutdown, "authoritative_active_target_task_paths", return_value=(source,)),
            patch.object(shutdown, "exact_pane_id", return_value=""),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "shared-stage ownership changed"),
        ):
            shared.commit_stage_locked(
                self.args,
                rows,
                self.stage_binding(),
                self.args.prepared_binding_sha256,
                b"approval\n",
                shared.FIRST_STAGE,
            )

        self.assertEqual(source_text, source.read_text(encoding="utf-8"))
        self.assertEqual(survivor_text, survivor.read_text(encoding="utf-8"))
        self.assertEqual(todo_text, (self.root / "TODO.md").read_text(encoding="utf-8"))
        self.assertFalse((self.receipts / "close-39.json").exists())
        self.assertFalse((self.receipts / ".close-39.journal.json").exists())

    def test_recovery_rejects_newly_live_target_before_finisher(self) -> None:
        source_text = task_text("agent_managers:59")
        survivor_text = task_text("agent_managers:59", ("move exactly once",), managerat="agent_managers:57")
        source = self.root / "row39.md"
        survivor = self.root / "row40.md"
        source.write_text(source_text, encoding="utf-8")
        survivor.write_text(survivor_text, encoding="utf-8")
        self.write_todo(source, survivor)
        rows = {
            "39": plan_row("39", source.name, source_text),
            "40": plan_row("40", survivor.name, survivor_text),
        }
        binding = self.stage_binding()

        with (
            patch.object(shutdown, "authoritative_active_target_task_paths", return_value=(source, survivor)),
            patch.object(shutdown, "exact_pane_id", return_value=""),
            patch.object(
                shutdown,
                "finish_close_bookkeeping_locked",
                side_effect=RuntimeError("simulated crash after journal"),
            ),
            self.assertRaisesRegex(RuntimeError, "simulated crash after journal"),
        ):
            shared.commit_stage_locked(
                self.args,
                rows,
                binding,
                self.args.prepared_binding_sha256,
                b"approval\n",
                shared.FIRST_STAGE,
            )

        self.assertTrue((self.receipts / ".close-39.journal.json").is_file())
        with (
            patch.object(shutdown, "validate_escrow_custody_locked"),
            patch.object(shutdown, "authoritative_active_target_task_paths", return_value=(source, survivor)),
            patch.object(shutdown, "exact_pane_id", return_value="%999"),
            patch.object(shutdown, "finish_close_bookkeeping_locked") as finish,
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "became live before bookkeeping"),
        ):
            shared.commit_stage_locked(
                self.args,
                rows,
                binding,
                self.args.prepared_binding_sha256,
                b"approval\n",
                shared.FIRST_STAGE,
            )

        finish.assert_not_called()
        self.assertEqual(source_text, source.read_text(encoding="utf-8"))
        self.assertEqual(survivor_text, survivor.read_text(encoding="utf-8"))
        self.assertFalse((self.receipts / "close-39.json").exists())

    def test_unchanged_executor_may_stop_only_at_exact_row37_guard(self) -> None:
        source_text = task_text("agent_managers:57", is_manager=True, managerat="amh:2")
        survivor_text = task_text("agent_managers:57", ("deferred queue",), managerat="agent_managers:60")
        rows = {
            "37": plan_row("37", "row37.md", source_text),
            "36": plan_row("36", "row36.md", survivor_text),
        }
        expected = shared.expected_row37_error(self.execution, rows)
        authority = (self.stage_binding(), self.args.prepared_binding_sha256, b"approval", [], rows)

        with (
            patch.object(shared, "validate_live_stage_authority"),
            patch.object(shared.row06, "prepared_binding_extension_scope", return_value=nullcontext()),
            patch.object(shutdown, "apply", side_effect=shutdown.TaskFrontmatterError(expected)),
        ):
            self.assertFalse(
                shared.run_main_until_second_stage(
                    self.args,
                    rows,
                    authority[0],
                    authority[1],
                    authority[2],
                    authority[3],
                )
            )

        with (
            patch.object(shared, "validate_live_stage_authority"),
            patch.object(shared.row06, "prepared_binding_extension_scope", return_value=nullcontext()),
            patch.object(shutdown, "apply", side_effect=shutdown.TaskFrontmatterError("different failure")),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "different failure"),
        ):
            shared.run_main_until_second_stage(
                self.args,
                rows,
                authority[0],
                authority[1],
                authority[2],
                authority[3],
            )

    def test_stage_disposition_binds_both_owner_order_and_survivor_bytes(self) -> None:
        survivor = self.root / "row36.md"
        survivor_payload = b"exact deferred survivor\n"
        survivor.write_bytes(survivor_payload)
        value = shared.stage_disposition(
            self.args,
            self.stage_binding(),
            self.args.prepared_binding_sha256,
            b"approval\n",
            shared.SECOND_STAGE,
        )

        self.assertEqual(["row36.md", "row37.md"], value["required_active_owners_before"])
        self.assertEqual("row36.md", value["required_active_owner_after"])
        self.assertEqual("6" * 64, value["surviving_sha256"])
        self.assertEqual(["deferred queue"], value["surviving_pending_items"])
        self.assertEqual(["38", "40"], value["prerequisite_closed_rows"])

    def test_fresh_handoff_live_validation_uses_returned_binding_digest(self) -> None:
        binding = self.stage_binding()
        expected_digest = "e" * 64
        fresh = shared.Args(
            self.execution,
            self.row06_binding,
            "b" * 64,
            self.row06_approval,
            self.prepared,
            "",
            self.approval,
            True,
            True,
        )
        with patch.object(
            shared,
            "load_binding",
            return_value=(binding, expected_digest, b"approval", {}, []),
        ) as load:
            shared.validate_live_stage_authority(
                fresh,
                {},
                binding,
                expected_digest,
                b"approval",
                [],
            )

        load.assert_called_once_with(fresh, {}, expected_digest)

    def test_second_stage_rejects_tampered_row39_supplemental_provenance(self) -> None:
        for row_id in ("06", "38", "39", "40"):
            (self.receipts / f"close-{row_id}.json").write_text("placeholder\n", encoding="utf-8")

        def receipt(path: Path, *, required: bool = False):
            _ = required
            value: dict[str, object] = {}
            if path.name == "close-39.json":
                value["supplemental_disposition"] = {"tampered": True}
            return value, b"receipt\n"

        with (
            patch.object(shutdown, "validated_transfer_receipts", return_value=[{"rows": ["01"]}]),
            patch.object(shutdown, "transfer_schedule", return_value=(("01",),)),
            patch.object(shutdown, "read_private_json", side_effect=receipt),
            patch.object(shutdown, "validate_close_receipt"),
            self.assertRaisesRegex(shutdown.TaskFrontmatterError, "does not rederive from its reviewed binding"),
        ):
            shared.require_second_stage_receipts(
                self.args,
                {},
                self.stage_binding(),
                self.args.prepared_binding_sha256,
                b"approval\n",
                row37_present=False,
            )

    def test_parser_rejects_shared_artifact_aliasing_packet_output(self) -> None:
        with (
            patch.object(shutdown, "parse_args", return_value=self.execution),
            self.assertRaises(SystemExit),
        ):
            shared.parse_args(
                [
                    "--shared-row06-binding",
                    str(self.row06_binding),
                    "--shared-row06-binding-sha256",
                    "b" * 64,
                    "--shared-row06-review-approval",
                    str(self.row06_approval),
                    "--shared-prepared-binding",
                    str(self.packet),
                    "--shared-review-approval-output",
                    str(self.approval),
                    "--shared-reviewed-handoff",
                ]
            )

    def test_completed_resume_rejects_tampered_row39_signed_provenance(self) -> None:
        binding = self.stage_binding()
        rows: dict[str, shutdown.PlanRow] = {}
        prepared = (binding, self.args.prepared_binding_sha256, b"approval", [], rows)

        def receipt(path: Path, *, required: bool = False):
            _ = required
            if path.name == "close-39.json":
                return {"supplemental_disposition": {"tampered": True}}, b"row39\n"
            return None

        with (
            patch.object(shared, "prepare_and_close_first", return_value=prepared),
            patch.object(shared, "run_main_until_second_stage", return_value=True),
            patch.object(
                shared,
                "load_binding",
                return_value=(binding, self.args.prepared_binding_sha256, b"approval", {}, []),
            ),
            patch.object(shutdown, "read_private_json", side_effect=receipt),
            patch.object(shutdown, "validate_close_receipt"),
            patch.object(shared, "validate_completed_second_stage") as completed,
        ):
            self.assertEqual(2, shared.run(self.args))

        completed.assert_not_called()


if __name__ == "__main__":
    unittest.main()
