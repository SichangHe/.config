#!/usr/bin/env python3
"""Commit one exact private-VL branch subtransaction under Source-1383."""

from __future__ import annotations

import argparse
import base64
import binascii
import ctypes
import errno
import json
import os
import secrets
import stat
import subprocess
import sys
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import cast

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from omo_manager import omo_source1376_pending_marker_prepare as marker
from omo_manager import omo_source1376_shutdown as shutdown
from omo_manager.omo_agent_status import TaskFrontmatterError
from omo_manager.omo_task_status import frontmatter_managerat_aliases


BINDING_SCHEMA = "omo-source1383-vl-prepared-binding/v1"
APPROVAL_SCHEMA = "omo-source1383-vl-review-approval/v1"
TRANSFER_JOURNAL_SCHEMA = "omo-source1383-vl-transfer-journal/v1"
TRANSFER_RECEIPT_SCHEMA = "omo-source1383-vl-transfer/v1"
CLOSE_JOURNAL_SCHEMA = "omo-source1383-vl-close-journal/v1"
CLOSE_RECEIPT_SCHEMA = "omo-source1383-vl-close/v1"
PACKET_SCHEMA = "omo-source1383-vl-custody/v1"
STAGE_ONE_SCHEMA = "omo-source1383-vl-stage-one/v1"
BRANCH_PACKET_SCHEMA = "omo-source1383-vl-branch-custody/v1"
ARTIFACT_APPROVAL_SCHEMA = "omo-source1383-vl-artifact-review/v1"
PLAN_DISPOSAL_JOURNAL_SCHEMA = "omo-source1383-vl-plan-disposal-journal/v1"
PLAN_DISPOSAL_RECEIPT_SCHEMA = "omo-source1383-vl-plan-disposal/v1"
REVIEW_SCOPE = (
    "one exact Source-1383 private-VL branch subtransaction, not an all-VL completion claim: preserve the reviewed Source-1376 chain, "
    "atomically transfer the two ordered Source-1347 items "
    "from vl_tla_resume_1347.md to the singular amh1376_close.md escrow owner, close that worker before vl_private_research.md, then "
    "preserve amh_manager.md because its active hamh:1 child lacks exact Human closure authority, while also preserving every h*/hamh:* "
    "target, vlcontext_recovery:0, the disabled timer, Source-1352, mail, production, PCODX, and all other VL records"
)

# 🧑 “Subject: Close all vl and amh agents ... Move out their tasks pending”
AUTHORITY_REF = "manager_mail/85c5dff58359-1383.txt"
AUTHORITY_SHA256 = "d8f2e915d54ff044de828d57a85021c41c6186b91cca6ddc1751db2b9fa6bcb8"
AUTHORITY_BYTES = b"Subject: Close all vl and amh agents\n\nMove out their tasks pending\r\n"
SOURCE_REF = "vl_tla_resume_1347.md"
SOURCE_TARGET = "vl-engr596-report-private:1"
MANAGER_REF = "vl_private_research.md"
MANAGER_TARGET = "vl-engr596-report-private:0"
DESTINATION_REF = shutdown.DESTINATION_REF
DESTINATION_TARGET = "cedit:15"
AMH_ROOT_REF = "amh_manager.md"
AMH_ROOT_TARGET = "amh:1"
HUMAN_TARGET = "hamh:1"
VL_ROOT_TARGET = "vlcontext_recovery:0"
SOURCE_ITEMS = (
    "For EWD840 and EWD998, save the partial results, tell resumption agents that the partial implementations do not match the original completely, and resume the experiments to see if they can improve.",
    "For the other four Source-1195 arms that left no Rust artifact, determine why and retry them.",
)
SOURCE_QUEUE_SHA256 = "7e8350b13f5f1c6fdae3cc699e875f6dd5084af580990393c1ebff63fd5d6041"
SOURCE_TASK_SHA256 = "bba851b84be1054f7b92937e92b695e415e91324b3eb9c56043b7064346689b3"
QUEUE_OUTPUT_SHA256 = "17cba7de2118e0a141ade2f42308138c56fe9b9cc8e216e137b1afe448c4875a"
TRANSFER_BLOCKER = "Source-1383 queue transfer committed; exact reviewed lifecycle closure pending"
PRIVATE_REPOSITORY = Path("/ssd1/sichangheagent/vl-engr596-report-private")
PRIVATE_HANDOFF = PRIVATE_REPOSITORY / "handoffs/source1383-source1347-20260903"
PRIVATE_HANDOFF_MANIFEST_SHA256 = "103337bf1546b76c99b551a901a3d813ee98606be7be818ec52773098bc013aa"
SOURCE1347_EVIDENCE_COMMIT = "80a58bcabc7b395a6fa451ac8ad5f339e72dd60f"
SOURCE1383_HANDOFF_COMMIT = "c67e25cb4a64797b3eaf6fee55fcb9b0533887c4"
PRIVATE_HANDOFF_FILES = (
    "CANDIDATE_SYMLINKS.tsv",
    "CUSTODY.md",
    "HANDOFF.md",
    "HOST_STATE.md",
    "MANIFEST.sha256",
    "QUEUE.txt",
    "REPOSITORY.md",
    "REVIEW.md",
    "SOURCE1347_NODES.tsv",
    "SOURCE1347_OWNED.sha256",
)
TEMPORARY_PLAN = PRIVATE_REPOSITORY / "PLAN-vl-source1383-closure.md"
TEMPORARY_PLAN_SHA256 = "67f8c590de8feefe7d97c32b54f9b60d485b70b1bc50c4d092a3467860b2be45"
STAGE_ONE_REVIEW_SCOPE = "the exact Source-1383 private-VL stage-one packet after singular two-item transfer and supported child closure, before temporary-plan disposal or private-manager closure"
BRANCH_REVIEW_SCOPE = (
    "the exact Source-1383 private-VL final branch packet after reviewed stage one, exact temporary-plan disposal, and supported child-then-manager "
    "closure, with vlcontext_recovery:0 and every h*/hamh:* target preserved"
)
TIMER_UNIT = "source1347-resume-20260906.timer"
TIMER_FILES = (
    Path("/home/sichangheagent/.config/systemd/user/source1347-resume-20260906.timer"),
    Path("/home/sichangheagent/.config/systemd/user/source1347-resume-20260906.service"),
    Path("/home/sichangheagent/.local/state/omo-manager/source1347-resume-20260906/message.sha256"),
    Path("/home/sichangheagent/.local/state/omo-manager/source1347-resume-20260906/message.txt"),
)
RECEIPT_DIRECTORY_MODE_CONTRACT = (
    "A pre-existing receipt directory must already be owner-private mode 0700. A directory created by this helper must be 0700 at its "
    "first descriptor-bound check. An inherited setgid bit is rejected without chmod because mkdir does not atomically return a directory "
    "descriptor and therefore cannot prove the opened inode is the one this process created."
)
SOURCE1376_ROOT_BLOCKER = "amh_manager.md remains open because hamh:1 lacks exact Human authority naming that action and session."


@dataclass(frozen=True)
class Args:
    root: Path
    authority: Path
    private_handoff: Path
    private_handoff_manifest_sha256: str
    marker_binding: Path
    marker_binding_sha256: str
    marker_approval: Path
    marker_approval_sha256: str
    source1376_packet: Path
    source1376_packet_sha256: str
    source1376_envelope: Path
    source1376_envelope_sha256: str
    prepared_binding: Path
    prepared_binding_sha256: str
    review_approval: Path
    reviewed_handoff: bool
    receipt_dir: Path
    packet_output: Path


@dataclass(frozen=True)
class Role:
    name: str
    task_ref: str
    target: str
    is_manager: bool


ROLES = (
    Role("source_worker", SOURCE_REF, SOURCE_TARGET, False),
    Role("private_manager", MANAGER_REF, MANAGER_TARGET, True),
    Role("amh_root", AMH_ROOT_REF, AMH_ROOT_TARGET, True),
)
ROLE_BY_NAME = {role.name: role for role in ROLES}
CLOSE_ROLES = ROLES[:2]


def sha256(payload: bytes) -> str:
    return shutdown.sha256(payload)


def source_path(args: Args, task_ref: str) -> Path:
    candidate = (args.root / task_ref).resolve()
    if candidate == args.root or args.root not in candidate.parents:
        raise TaskFrontmatterError("Source-1383 task path escapes the authoritative root.")
    return candidate


def transfer_journal_path(args: Args) -> Path:
    return args.receipt_dir / ".transfer.journal.json"


def transfer_receipt_path(args: Args) -> Path:
    return args.receipt_dir / "transfer-vl_tla_resume_1347.json"


def close_journal_path(args: Args, role: Role) -> Path:
    return args.receipt_dir / f".close-{role.name}.journal.json"


def close_receipt_path(args: Args, role: Role) -> Path:
    return args.receipt_dir / f"close-{role.name}.json"


def stage_one_path(args: Args) -> Path:
    return args.receipt_dir / "stage-one.json"


def stage_one_approval_path(args: Args) -> Path:
    return args.receipt_dir / "stage-one-review.json"


def branch_packet_path(args: Args) -> Path:
    return args.receipt_dir / "branch-final.json"


def branch_approval_path(args: Args) -> Path:
    return args.receipt_dir / "branch-final-review.json"


def plan_disposal_journal_path(args: Args) -> Path:
    return args.receipt_dir / ".plan-disposal.journal.json"


def plan_disposal_receipt_path(args: Args) -> Path:
    return args.receipt_dir / "plan-disposal.json"


def disposed_plan_path(args: Args) -> Path:
    return args.receipt_dir / "disposed-PLAN-vl-source1383-closure.md"


def ensure_private_dir(path: Path) -> tuple[Path, bool]:
    """Create exact private custody and reject every inherited permission bit."""

    path = path.resolve()
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    parent_fd = os.open(path.parent, directory_flags)
    created_fd = -1
    normalized = False
    try:
        try:
            os.mkdir(path.name, mode=0o700, dir_fd=parent_fd)
        except FileExistsError:
            pass
        else:
            created_fd = os.open(path.name, directory_flags, dir_fd=parent_fd)
            created = os.fstat(created_fd)
            named = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
            mode = stat.S_IMODE(created.st_mode)
            if not stat.S_ISDIR(created.st_mode) or created.st_uid != os.getuid() or not shutdown.same_file_state(created, named) or os.listdir(created_fd) or mode != 0o700:
                raise TaskFrontmatterError("new Source-1383 receipt directory lacks exact empty owner custody.")
            verified = os.fstat(created_fd)
            named_after = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
            if not shutdown.same_file_state(created, verified) or not shutdown.same_file_state(verified, named_after) or stat.S_IMODE(verified.st_mode) != 0o700 or os.listdir(created_fd):
                raise TaskFrontmatterError("new Source-1383 receipt directory changed during custody verification.")
            return path, normalized
    finally:
        if created_fd >= 0:
            os.close(created_fd)
        os.close(parent_fd)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise TaskFrontmatterError("Source-1383 receipt directory must be pre-existing owner-private mode 0700.")
    return path, False


def receipt_directory_anchor(args: Args, normalized: bool) -> dict[str, object]:
    before = args.receipt_dir.lstat()
    entries = sorted(candidate.name for candidate in args.receipt_dir.iterdir())
    after = args.receipt_dir.lstat()
    if not shutdown.same_file_state(before, after) or not stat.S_ISDIR(before.st_mode) or before.st_uid != os.getuid() or stat.S_IMODE(before.st_mode) != 0o700:
        raise TaskFrontmatterError("Source-1383 receipt directory custody changed.")
    return {
        "path": str(args.receipt_dir),
        "mode": "0700",
        "uid": before.st_uid,
        "device": before.st_dev,
        "inode": before.st_ino,
        "initial_entries": entries,
        "new_inherited_setgid_normalized": normalized,
        "normalization_contract": RECEIPT_DIRECTORY_MODE_CONTRACT,
    }


def file_anchor(path: Path, modes: frozenset[int], label: str, *, include_payload: bool = False) -> dict[str, object]:
    payload, state = shutdown.stable_owned_read(path, modes=modes, label=label)
    result: dict[str, object] = {
        "path": str(path),
        "mode": f"{stat.S_IMODE(state.st_mode):04o}",
        "size": len(payload),
        "sha256": sha256(payload),
        "device": state.st_dev,
        "inode": state.st_ino,
    }
    if include_payload:
        result["payload"] = payload.decode("utf-8")
    return result


def exact_anchor(path: Path, digest: str, mode: int, label: str) -> tuple[dict[str, object], bytes]:
    payload, _state = shutdown.stable_owned_read(path, modes=frozenset({mode}), label=label)
    if sha256(payload) != digest:
        raise TaskFrontmatterError(f"{label} digest changed.")
    value = json.loads(payload)
    if not isinstance(value, dict) or shutdown.canonical_json(value) != payload:
        raise TaskFrontmatterError(f"{label} is not canonical JSON.")
    return value, payload


def git_output(repository: Path, arguments: tuple[str, ...], *, remote: bool = False) -> str:
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    if remote:
        environment["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o ConnectTimeout=10"
    completed = subprocess.run(
        ["/usr/bin/git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
        env=environment,
    )
    return completed.stdout


def private_repository_identity() -> dict[str, object]:
    refs = git_output(PRIVATE_REPOSITORY, ("rev-parse", "HEAD", "refs/remotes/origin/main")).splitlines()
    parents = git_output(PRIVATE_REPOSITORY, ("show", "-s", "--format=%P", SOURCE1383_HANDOFF_COMMIT)).strip().split()
    remote = git_output(PRIVATE_REPOSITORY, ("ls-remote", "--exit-code", "origin", "refs/heads/main"), remote=True)
    packet_relative = PRIVATE_HANDOFF.relative_to(PRIVATE_REPOSITORY)
    packet_status = git_output(
        PRIVATE_REPOSITORY,
        ("status", "--porcelain=v1", "--untracked-files=all", "--", str(packet_relative)),
    )
    if refs != [SOURCE1383_HANDOFF_COMMIT, SOURCE1383_HANDOFF_COMMIT] or parents != [SOURCE1347_EVIDENCE_COMMIT] or remote != f"{SOURCE1383_HANDOFF_COMMIT}\trefs/heads/main\n" or packet_status:
        raise TaskFrontmatterError("Source-1383 private repository handoff identity changed.")
    return {
        "repository": str(PRIVATE_REPOSITORY),
        "head": refs[0],
        "origin_main": refs[1],
        "remote_main": SOURCE1383_HANDOFF_COMMIT,
        "source1347_evidence_commit": SOURCE1347_EVIDENCE_COMMIT,
        "handoff_commit": SOURCE1383_HANDOFF_COMMIT,
        "packet_worktree_status": packet_status,
    }


def private_handoff_custody(args: Args) -> dict[str, object]:
    directory_before = args.private_handoff.lstat()
    paths = tuple(sorted(args.private_handoff.iterdir()))
    directory_after_listing = args.private_handoff.lstat()
    if (
        not shutdown.same_file_state(directory_before, directory_after_listing)
        or not stat.S_ISDIR(directory_before.st_mode)
        or directory_before.st_uid != os.getuid()
        or stat.S_IMODE(directory_before.st_mode) & 0o222
        or tuple(path.name for path in paths) != PRIVATE_HANDOFF_FILES
    ):
        raise TaskFrontmatterError("Source-1383 private handoff is not the exact non-writable ten-file packet.")
    payloads: dict[str, bytes] = {}
    anchors: list[dict[str, object]] = []
    for path in paths:
        payload, state = shutdown.stable_owned_read(path, modes=frozenset({0o444}), label=f"Source-1383 handoff {path.name}")
        payloads[path.name] = payload
        anchors.append(
            {
                "name": path.name,
                "sha256": sha256(payload),
                "mode": "0444",
                "size": len(payload),
                "device": state.st_dev,
                "inode": state.st_ino,
            }
        )
    expected_manifest = "".join(f"{sha256(payloads[name])}  {name}\n" for name in PRIVATE_HANDOFF_FILES if name != "MANIFEST.sha256").encode()
    manifest = payloads["MANIFEST.sha256"]
    queue = payloads["QUEUE.txt"]
    expected_queue = ("\n".join(SOURCE_ITEMS) + "\n").encode()
    if (
        manifest != expected_manifest
        or sha256(manifest) != args.private_handoff_manifest_sha256
        or queue != expected_queue
        or sha256(queue) != QUEUE_OUTPUT_SHA256
        or shutdown.queue_sha256(SOURCE_ITEMS) != SOURCE_QUEUE_SHA256
    ):
        raise TaskFrontmatterError("Source-1383 private handoff manifest or ordered queue changed.")
    directory_after = args.private_handoff.lstat()
    if not shutdown.same_file_state(directory_before, directory_after):
        raise TaskFrontmatterError("Source-1383 private handoff directory changed during verification.")
    return {
        "path": str(args.private_handoff),
        "manifest_sha256": sha256(manifest),
        "files": anchors,
        "file_count": len(paths),
        "directory_mode": f"{stat.S_IMODE(directory_before.st_mode):04o}",
        "directory_device": directory_before.st_dev,
        "directory_inode": directory_before.st_ino,
        "writable_nodes": 0,
        "queue_output_sha256": QUEUE_OUTPUT_SHA256,
        "canonical_queue_sha256": SOURCE_QUEUE_SHA256,
        "repository": private_repository_identity(),
    }


def temporary_plan_custody() -> dict[str, object]:
    payload, state = shutdown.stable_owned_read(
        TEMPORARY_PLAN,
        modes=frozenset({0o644}),
        label="Source-1383 private-manager temporary plan",
    )
    status_output = git_output(
        PRIVATE_REPOSITORY,
        ("status", "--porcelain=v1", "--untracked-files=all", "--", TEMPORARY_PLAN.name),
    )
    if sha256(payload) != TEMPORARY_PLAN_SHA256 or status_output != f"?? {TEMPORARY_PLAN.name}\n":
        raise TaskFrontmatterError("Source-1383 temporary plan is not the exact manager-owned untracked file.")
    return {
        "path": str(TEMPORARY_PLAN),
        "sha256": TEMPORARY_PLAN_SHA256,
        "mode": "0644",
        "size": len(payload),
        "device": state.st_dev,
        "inode": state.st_ino,
        "git_status": status_output.rstrip("\n"),
        "full_text": payload.decode("utf-8"),
    }


def retained_plan_custody(args: Args, anchor: dict[str, object]) -> dict[str, object]:
    retained = disposed_plan_path(args)
    if shutdown.path_entry_exists(TEMPORARY_PLAN):
        raise TaskFrontmatterError("Source-1383 temporary plan exists beside retained receipt custody.")
    payload, state = shutdown.stable_owned_read(
        retained,
        modes=frozenset({0o644}),
        label="Source-1383 retained private-manager temporary plan",
    )
    status_output = git_output(
        PRIVATE_REPOSITORY,
        ("status", "--porcelain=v1", "--untracked-files=all", "--", TEMPORARY_PLAN.name),
    )
    value: dict[str, object] = {
        "path": str(retained),
        "original_path": str(TEMPORARY_PLAN),
        "sha256": sha256(payload),
        "mode": f"{stat.S_IMODE(state.st_mode):04o}",
        "size": len(payload),
        "device": state.st_dev,
        "inode": state.st_ino,
        "source_git_status_after": status_output.rstrip("\n"),
        "full_text": payload.decode("utf-8"),
    }
    expected = {
        "path": str(retained),
        "original_path": str(TEMPORARY_PLAN),
        "sha256": anchor.get("sha256"),
        "mode": anchor.get("mode"),
        "size": anchor.get("size"),
        "device": anchor.get("device"),
        "inode": anchor.get("inode"),
        "source_git_status_after": "",
        "full_text": anchor.get("full_text"),
    }
    if value != expected:
        raise TaskFrontmatterError("Source-1383 retained temporary-plan custody differs from its signed original.")
    return value


def validate_plan_transition(args: Args, anchor: dict[str, object], *, fresh: bool) -> dict[str, object]:
    source_exists = shutdown.path_entry_exists(TEMPORARY_PLAN)
    retained_exists = shutdown.path_entry_exists(disposed_plan_path(args))
    if source_exists and not retained_exists:
        current = temporary_plan_custody()
        if current != anchor:
            raise TaskFrontmatterError("Source-1383 temporary manager plan changed after initial review.")
        return current
    if not source_exists and retained_exists and not fresh:
        return retained_plan_custody(args, anchor)
    raise TaskFrontmatterError("Source-1383 temporary-plan custody is not in one exact allowed state.")


def rename_no_replace(source: Path, destination: Path) -> None:
    """Atomically move one name without replacing an existing destination."""

    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    source_parent_fd = os.open(source.parent, directory_flags)
    destination_parent_fd = os.open(destination.parent, directory_flags)
    try:
        renameat2 = ctypes.CDLL(None, use_errno=True).renameat2
        renameat2.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        renameat2.restype = ctypes.c_int
        result = renameat2(
            source_parent_fd,
            os.fsencode(source.name),
            destination_parent_fd,
            os.fsencode(destination.name),
            1,
        )
        if result != 0:
            error_number = ctypes.get_errno()
            if error_number == errno.EEXIST:
                raise TaskFrontmatterError("Source-1383 retained temporary-plan custody already exists.")
            raise OSError(error_number, os.strerror(error_number), str(source), str(destination))
        os.fsync(source_parent_fd)
        if source_parent_fd != destination_parent_fd:
            os.fsync(destination_parent_fd)
    finally:
        os.close(destination_parent_fd)
        os.close(source_parent_fd)


@contextmanager
def git_index_exclusion(token: str) -> Iterator[None]:
    """Hold Git's native index lock across the final untracked check and move."""

    if shutdown.SHA256_RE.fullmatch(token) is None:
        raise TaskFrontmatterError("Source-1383 Git-index exclusion token is invalid.")
    git_directory = PRIVATE_REPOSITORY / ".git"
    lock_path = git_directory / "index.lock"
    payload = f"omo-source1383-plan-move:{token}\n".encode()
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    directory_fd = os.open(git_directory, directory_flags)
    lock_fd = -1
    try:
        directory_state = os.fstat(directory_fd)
        if not stat.S_ISDIR(directory_state.st_mode) or directory_state.st_uid != os.getuid():
            raise TaskFrontmatterError("Source-1383 private repository Git directory lacks owner custody.")
        lock_flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            lock_fd = os.open(lock_path.name, lock_flags, 0o600, dir_fd=directory_fd)
            if os.write(lock_fd, payload) != len(payload):
                raise TaskFrontmatterError("Source-1383 Git-index exclusion token write was incomplete.")
            os.fsync(lock_fd)
            os.fsync(directory_fd)
        except FileExistsError:
            lock_fd = os.open(lock_path.name, os.O_RDWR | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory_fd)
        opened = os.fstat(lock_fd)
        named = os.stat(lock_path.name, dir_fd=directory_fd, follow_symlinks=False)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_uid != os.getuid()
            or stat.S_IMODE(opened.st_mode) != 0o600
            or not shutdown.same_file_state(opened, named)
            or os.pread(lock_fd, len(payload) + 1, 0) != payload
        ):
            raise TaskFrontmatterError("Source-1383 encountered a foreign or changed Git index lock.")
        try:
            yield
        finally:
            opened_after = os.fstat(lock_fd)
            named_after = os.stat(lock_path.name, dir_fd=directory_fd, follow_symlinks=False)
            if not shutdown.same_file_state(opened, opened_after) or not shutdown.same_file_state(opened_after, named_after) or os.pread(lock_fd, len(payload) + 1, 0) != payload:
                raise TaskFrontmatterError("Source-1383 Git-index exclusion lock changed before release.")
            os.unlink(lock_path.name, dir_fd=directory_fd)
            os.fsync(directory_fd)
            os.close(lock_fd)
            lock_fd = -1
    finally:
        if lock_fd >= 0:
            os.close(lock_fd)
        os.close(directory_fd)


def validate_authority(args: Args) -> dict[str, object]:
    payload, state = shutdown.stable_owned_read(args.authority, modes=frozenset({0o600}), label="Source-1383 Human authority")
    if payload != AUTHORITY_BYTES or sha256(payload) != AUTHORITY_SHA256:
        raise TaskFrontmatterError("Source-1383 Human authority bytes changed.")
    return {
        "path": str(args.authority),
        "source": f"{AUTHORITY_REF}:1-3",
        "sha256": AUTHORITY_SHA256,
        "mode": "0600",
        "size": len(payload),
        "device": state.st_dev,
        "inode": state.st_ino,
        "text": payload.decode("utf-8"),
    }


def validate_marker_approval(args: Args) -> tuple[dict[str, object], bytes, dict[str, object], bytes]:
    binding, binding_payload = exact_anchor(args.marker_binding, args.marker_binding_sha256, 0o444, "Source-1376 marker binding")
    approval, approval_payload = exact_anchor(args.marker_approval, args.marker_approval_sha256, 0o400, "Source-1376 marker approval")
    gate = binding.get("review_gate")
    implementation = binding.get("implementation")
    if binding.get("schema") != marker.BINDING_SCHEMA or binding.get("root") != str(args.root) or not isinstance(gate, dict) or not isinstance(implementation, dict):
        raise TaskFrontmatterError("Source-1376 marker binding identity is invalid.")
    unsigned = {
        "schema": marker.APPROVAL_SCHEMA,
        "prepared_binding": str(args.marker_binding),
        "prepared_binding_sha256": args.marker_binding_sha256,
        "implementation_sha256": str(implementation.get("sha256", "")),
        "challenge": str(gate.get("challenge", "")),
        "reviewer": shutdown.REVIEWER_IDENTITY,
        "verdict": "PASS",
        "signature_algorithm": "Ed25519",
        "public_key_sha256": shutdown.REVIEWER_PUBLIC_KEY_SHA256,
        "scope": marker.REVIEW_SCOPE,
    }
    signature_value = approval.get("signature")
    if set(approval) != {*unsigned, "signature"} or any(approval.get(key) != value for key, value in unsigned.items()) or not isinstance(signature_value, str):
        raise TaskFrontmatterError("Source-1376 marker approval does not match its binding.")
    try:
        signature = base64.b64decode(signature_value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise TaskFrontmatterError("Source-1376 marker approval signature is malformed.") from exc
    shutdown.verify_review_signature(shutdown.canonical_json(unsigned), signature)
    return binding, binding_payload, approval, approval_payload


def validate_source1376_chain(args: Args) -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
    marker_binding, _binding_payload, marker_approval, _approval_payload = validate_marker_approval(args)
    packet, _packet_payload = exact_anchor(args.source1376_packet, args.source1376_packet_sha256, 0o444, "Source-1376 execution packet")
    envelope, _envelope_payload = exact_anchor(args.source1376_envelope, args.source1376_envelope_sha256, 0o444, "Source-1376 supplemental packet")
    protected = packet.get("protected")
    execution_anchor = envelope.get("execution_packet")
    binding_anchor = envelope.get("supplemental_binding")
    approval_anchor = envelope.get("supplemental_review_approval")
    if (
        packet.get("schema") != "omo-source1376-execution-packet/v1"
        or envelope.get("schema") != marker.ENVELOPE_SCHEMA
        or not isinstance(execution_anchor, dict)
        or execution_anchor.get("path") != str(args.source1376_packet)
        or execution_anchor.get("sha256") != args.source1376_packet_sha256
        or not isinstance(binding_anchor, dict)
        or binding_anchor.get("path") != str(args.marker_binding)
        or binding_anchor.get("sha256") != args.marker_binding_sha256
        or not isinstance(approval_anchor, dict)
        or approval_anchor.get("path") != str(args.marker_approval)
        or approval_anchor.get("sha256") != args.marker_approval_sha256
        or not isinstance(protected, dict)
        or protected.get("root_blocker") != SOURCE1376_ROOT_BLOCKER
    ):
        raise TaskFrontmatterError("Source-1376 packet chain is not the reviewed supplemental result.")
    if packet.get("source1352_live_sender_pids") != [] or packet.get("pcodx") != "unused" or packet.get("production") != "untouched":
        raise TaskFrontmatterError("Source-1376 preserved boundary evidence changed.")
    return marker_binding, marker_approval, packet


def validate_bound_source1376_chain(args: Args, binding: dict[str, object]) -> None:
    marker_binding, _marker_approval, packet = validate_source1376_chain(args)
    chain = binding.get("source1376_chain")
    if not isinstance(chain, dict):
        raise TaskFrontmatterError("Source-1383 binding omits the Source-1376 custody chain.")
    anchors = {
        "marker_binding": file_anchor(args.marker_binding, frozenset({0o444}), "Source-1376 marker binding"),
        "marker_approval": file_anchor(args.marker_approval, frozenset({0o400}), "Source-1376 marker approval"),
        "execution_packet": file_anchor(args.source1376_packet, frozenset({0o444}), "Source-1376 execution packet"),
        "supplemental_packet": file_anchor(args.source1376_envelope, frozenset({0o444}), "Source-1376 supplemental packet"),
    }
    if any(chain.get(name) != anchor for name, anchor in anchors.items()):
        raise TaskFrontmatterError("Source-1376 signed artifact custody changed after Source-1383 review.")
    historical = {task_ref: marker_inventory_entry(marker_binding, task_ref) for task_ref in (SOURCE_REF, MANAGER_REF)}
    packet_destination = packet.get("destination")
    if (
        chain.get("source_and_manager_pre_handoff") != historical
        or chain.get("packet_schema") != packet.get("schema")
        or not isinstance(packet_destination, dict)
        or chain.get("completed_destination_sha256") != packet_destination.get("sha256")
    ):
        raise TaskFrontmatterError("Source-1376 signed chain semantics changed after Source-1383 review.")


def marker_inventory_entry(binding: dict[str, object], task_ref: str) -> dict[str, object]:
    values = binding.get("initial_markdown_inventory")
    if not isinstance(values, list) or any(not isinstance(value, dict) for value in values):
        raise TaskFrontmatterError("Source-1376 marker inventory is malformed.")
    matches = [cast(dict[str, object], value) for value in values if value.get("task") == task_ref]
    if len(matches) != 1:
        raise TaskFrontmatterError(f"Source-1376 marker inventory does not uniquely bind {task_ref}.")
    return matches[0]


def task_record(args: Args, task_ref: str) -> dict[str, object]:
    path = source_path(args, task_ref)
    state, payload = shutdown.task_snapshot(path)
    text = payload.decode("utf-8")
    metadata = shutdown.require_v1_metadata(text)
    return {
        "task": task_ref,
        "path": str(path),
        "sha256": sha256(payload),
        "mode": f"{stat.S_IMODE(state.st_mode):04o}",
        "size": len(payload),
        "full_text": text,
        "status": metadata.status,
        "blocked_on": metadata.blocked_on,
        "target": metadata.runat,
        "manager_target": metadata.managerat,
        "is_manager": metadata.is_manager,
        "pending_items": list(metadata.pending_task_items),
        "queue_sha256": shutdown.queue_sha256(metadata.pending_task_items),
        "todo_sections": list(shutdown.task_row_sections(args.root, path)),
    }


def validate_initial_roles(args: Args, marker_binding: dict[str, object], packet: dict[str, object]) -> dict[str, dict[str, object]]:
    records = {task_ref: task_record(args, task_ref) for task_ref in (SOURCE_REF, MANAGER_REF, DESTINATION_REF, AMH_ROOT_REF)}
    source = records[SOURCE_REF]
    manager_record = records[MANAGER_REF]
    destination = records[DESTINATION_REF]
    root_record = records[AMH_ROOT_REF]
    if (
        source["status"] != "running"
        or source["target"] != SOURCE_TARGET
        or source["manager_target"] != MANAGER_TARGET
        or source["is_manager"] is not False
        or tuple(cast(list[str], source["pending_items"])) != SOURCE_ITEMS
        or source["queue_sha256"] != SOURCE_QUEUE_SHA256
        or source["sha256"] != SOURCE_TASK_SHA256
        or source["todo_sections"] != ["current"]
    ):
        raise TaskFrontmatterError("Source-1383 exact VL worker scope changed.")
    if (
        manager_record["status"] != "long_running"
        or manager_record["target"] != MANAGER_TARGET
        or manager_record["manager_target"] != VL_ROOT_TARGET
        or manager_record["is_manager"] is not True
        or manager_record["pending_items"] != []
        or manager_record["todo_sections"] != ["current"]
    ):
        raise TaskFrontmatterError("Source-1383 exact VL manager scope changed.")
    if (
        destination["status"] != "long_running"
        or destination["target"] != DESTINATION_TARGET
        or destination["manager_target"] != "wl:4"
        or destination["is_manager"] is not True
        or destination["todo_sections"] != ["current"]
    ):
        raise TaskFrontmatterError("Source-1383 escrow owner identity changed.")
    packet_destination = packet.get("destination")
    if (
        not isinstance(packet_destination, dict)
        or packet_destination.get("task") != DESTINATION_REF
        or packet_destination.get("target") != DESTINATION_TARGET
        or packet_destination.get("sha256") != destination["sha256"]
        or packet_destination.get("items") != len(cast(list[str], destination["pending_items"]))
    ):
        raise TaskFrontmatterError("Source-1383 escrow preimage is not the completed Source-1376 destination.")
    if (
        root_record["status"] != "long_running"
        or root_record["target"] != AMH_ROOT_TARGET
        or root_record["manager_target"] != "wl:4"
        or root_record["is_manager"] is not True
        or root_record["pending_items"] != []
        or root_record["todo_sections"] != ["current"]
    ):
        raise TaskFrontmatterError("Source-1383 AMH root closure preimage changed.")
    for task_ref in (SOURCE_REF, MANAGER_REF):
        historical = marker_inventory_entry(marker_binding, task_ref)
        current = records[task_ref]
        if any(historical.get(field) != current[field] for field in ("sha256", "mode", "size")):
            raise TaskFrontmatterError(f"{task_ref} changed after the reviewed Source-1376 root-wide handoff.")
    return records


def source1376_external_survivors(args: Args, packet: dict[str, object]) -> list[dict[str, object]]:
    protected = packet.get("protected")
    values = protected.get("external_survivors") if isinstance(protected, dict) else None
    if not isinstance(values, list) or any(not isinstance(value, dict) for value in values):
        raise TaskFrontmatterError("Source-1376 external-survivor custody is malformed.")
    task_refs = [str(cast(dict[str, object], value).get("task_ref", "")) for value in values]
    if len(task_refs) != len(set(task_refs)) or any(not task_ref for task_ref in task_refs):
        raise TaskFrontmatterError("Source-1376 external-survivor task identity is invalid.")
    return [task_record(args, task_ref) for task_ref in task_refs]


def active_inventory(args: Args, markdown: tuple[Path, ...]) -> tuple[dict[Path, shutdown.TaskMetadata], dict[Path, str]]:
    return shutdown.active_metadata(args.root, markdown)


def unique_target_record(args: Args, markdown: tuple[Path, ...], target: str) -> dict[str, object]:
    parsed, malformed = active_inventory(args, markdown)
    if any(shutdown.raw_target_claims(text, target) for text in malformed.values()):
        raise TaskFrontmatterError(f"a malformed record claims protected target {target}.")
    matches = [(path, metadata) for path, metadata in parsed.items() if metadata.runat == target]
    if len(matches) != 1:
        raise TaskFrontmatterError(f"protected target {target} does not have exactly one active task owner.")
    path, _metadata = matches[0]
    record = task_record(args, shutdown.relative_task_ref(args.root, path))
    pane_id = shutdown.exact_pane_id(target)
    if not pane_id:
        raise TaskFrontmatterError(f"protected target {target} is not present in its exact pane.")
    record["pane_id"] = pane_id
    return record


def active_vl_manifest(args: Args, markdown: tuple[Path, ...]) -> dict[str, object]:
    parsed, malformed = active_inventory(args, markdown)
    if any(shutdown.raw_target_claims(text, SOURCE_TARGET) or shutdown.raw_target_claims(text, MANAGER_TARGET) for text in malformed.values()):
        raise TaskFrontmatterError("a malformed record claims an exact Source-1383 VL target.")
    records: list[dict[str, object]] = []
    targets: list[str] = []
    for path, metadata in sorted(parsed.items()):
        if not metadata.runat.partition(":")[0].startswith("vl"):
            continue
        state, payload = shutdown.task_snapshot(path)
        records.append(
            {
                "task": shutdown.relative_task_ref(args.root, path),
                "target": metadata.runat,
                "manager_target": metadata.managerat,
                "status": metadata.status,
                "queue_sha256": shutdown.queue_sha256(metadata.pending_task_items),
                "pending_items_count": len(metadata.pending_task_items),
                "sha256": sha256(payload),
                "mode": f"{stat.S_IMODE(state.st_mode):04o}",
                "size": len(payload),
                "pane_id": shutdown.exact_pane_id(metadata.runat),
            }
        )
        targets.append(metadata.runat)
    if len(targets) != len(set(targets)):
        raise TaskFrontmatterError("active VL inventory has a duplicate run target.")
    payload = shutdown.canonical_json(records)
    return {"count": len(records), "sha256": sha256(payload), "records": records}


def protected_human_manifest(args: Args, markdown: tuple[Path, ...]) -> list[dict[str, object]]:
    parsed, _malformed = active_inventory(args, markdown)
    result: list[dict[str, object]] = []
    for path, metadata in sorted(parsed.items()):
        if not metadata.runat.partition(":")[0].startswith("h"):
            continue
        state, payload = shutdown.task_snapshot(path)
        result.append(
            {
                "task": shutdown.relative_task_ref(args.root, path),
                "target": metadata.runat,
                "sha256": sha256(payload),
                "mode": f"{stat.S_IMODE(state.st_mode):04o}",
                "size": len(payload),
                "pane_id": shutdown.exact_pane_id(metadata.runat),
            }
        )
    if len({str(value["target"]) for value in result}) != len(result):
        raise TaskFrontmatterError("protected human-owned task inventory has a duplicate run target.")
    return result


def timer_state() -> dict[str, str]:
    completed = subprocess.run(
        [
            "/usr/bin/systemctl",
            "--user",
            "show",
            TIMER_UNIT,
            "--property=LoadState,ActiveState,SubState,UnitFileState,NextElapseUSecRealtime",
            "--no-pager",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    values: dict[str, str] = {}
    for line in completed.stdout.splitlines():
        key, separator, value = line.partition("=")
        if not separator or key in values:
            raise TaskFrontmatterError("Source-1347 timer state output is malformed.")
        values[key] = value
    expected = {
        "LoadState": "loaded",
        "ActiveState": "inactive",
        "SubState": "dead",
        "UnitFileState": "disabled",
        "NextElapseUSecRealtime": "",
    }
    if values != expected:
        raise TaskFrontmatterError("obsolete Source-1347 quota timer is no longer disabled and inactive.")
    return values


def timer_custody() -> dict[str, object]:
    anchors = [file_anchor(path, frozenset({0o400, 0o600, 0o644}), f"Source-1347 timer file {path.name}") for path in TIMER_FILES]
    message_digest = sha256(TIMER_FILES[-1].read_bytes())
    digest_text = TIMER_FILES[-2].read_text(encoding="utf-8")
    if digest_text != f"{message_digest}  {TIMER_FILES[-1]}\n":
        raise TaskFrontmatterError("Source-1347 timer payload digest record changed.")
    return {"unit": TIMER_UNIT, "state": timer_state(), "files": anchors}


def helper_identity() -> dict[str, object]:
    return file_anchor(Path(__file__).resolve(), frozenset({0o755}), "Source-1383 VL helper")


def review_gate(args: Args, challenge: str) -> dict[str, object]:
    if shutdown.SHA256_RE.fullmatch(challenge) is None:
        raise TaskFrontmatterError("Source-1383 review challenge is invalid.")
    return {
        "schema": APPROVAL_SCHEMA,
        "reviewer": shutdown.REVIEWER_IDENTITY,
        "signature_algorithm": "Ed25519",
        "public_key_sha256": shutdown.REVIEWER_PUBLIC_KEY_SHA256,
        "challenge": challenge,
        "approval_output": str(args.review_approval),
        "scope": REVIEW_SCOPE,
    }


def binding_record(args: Args, binding: dict[str, object], binding_digest: str) -> dict[str, object]:
    implementation = binding.get("implementation")
    gate = binding.get("review_gate")
    if (
        shutdown.SHA256_RE.fullmatch(binding_digest) is None
        or not isinstance(implementation, dict)
        or shutdown.SHA256_RE.fullmatch(str(implementation.get("sha256", ""))) is None
        or not isinstance(gate, dict)
        or gate != review_gate(args, str(gate.get("challenge", "")))
    ):
        raise TaskFrontmatterError("Source-1383 review gate is malformed.")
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
    approval, payload = loaded
    unsigned = binding_record(args, binding, binding_digest)
    signature_value = approval.get("signature")
    if set(approval) != {*unsigned, "signature"} or any(approval.get(key) != value for key, value in unsigned.items()) or not isinstance(signature_value, str):
        raise TaskFrontmatterError("Source-1383 review approval does not match its binding.")
    try:
        signature = base64.b64decode(signature_value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise TaskFrontmatterError("Source-1383 review signature is malformed.") from exc
    shutdown.verify_review_signature(shutdown.canonical_json(unsigned), signature)
    return approval, payload


def wait_for_review_approval(args: Args, binding: dict[str, object], binding_digest: str) -> tuple[dict[str, object], bytes]:
    unsigned = binding_record(args, binding, binding_digest)
    signed_payload = shutdown.canonical_json(unsigned)
    print(f"Source-1383 VL prepared binding ready under locks: {args.prepared_binding}", flush=True)
    print(f"Source-1383 VL prepared binding sha256: {binding_digest}", flush=True)
    print(f"Source-1383 VL review approval unsigned payload base64: {base64.b64encode(signed_payload).decode('ascii')}", flush=True)
    print("awaiting reviewer Ed25519 signature on stdin: SIGNATURE <base64>", flush=True)
    line = sys.stdin.readline()
    if not line.startswith("SIGNATURE ") or not line.endswith("\n"):
        raise TaskFrontmatterError("Source-1383 locked handoff did not receive a reviewer signature.")
    signature_value = line[len("SIGNATURE ") : -1]
    try:
        signature = base64.b64decode(signature_value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise TaskFrontmatterError("Source-1383 reviewer signature encoding is invalid.") from exc
    shutdown.verify_review_signature(signed_payload, signature)
    expected = {**unsigned, "signature": signature_value}
    payload = shutdown.write_private_json(args.review_approval, expected, final=True)
    checked, checked_payload = validate_review_approval(args, binding, binding_digest)
    if checked != expected or checked_payload != payload:
        raise TaskFrontmatterError("Source-1383 approval changed after publication.")
    return checked, payload


def write_immutable(path: Path, value: dict[str, object], label: str) -> bytes:
    payload = shutdown.write_private_json(path, value, final=True)
    os.chmod(path, 0o444)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    checked, checked_payload = shutdown.read_immutable_json(path)
    if checked != value or checked_payload != payload:
        raise TaskFrontmatterError(f"{label} changed after publication.")
    return payload


def artifact_review_gate(approval_path: Path, scope: str, challenge: str) -> dict[str, object]:
    if shutdown.SHA256_RE.fullmatch(challenge) is None:
        raise TaskFrontmatterError("Source-1383 artifact review challenge is invalid.")
    return {
        "schema": ARTIFACT_APPROVAL_SCHEMA,
        "reviewer": shutdown.REVIEWER_IDENTITY,
        "signature_algorithm": "Ed25519",
        "public_key_sha256": shutdown.REVIEWER_PUBLIC_KEY_SHA256,
        "challenge": challenge,
        "approval_output": str(approval_path),
        "scope": scope,
    }


def artifact_review_record(
    binding: dict[str, object],
    binding_digest: str,
    artifact: dict[str, object],
    artifact_path: Path,
    artifact_digest: str,
    approval_path: Path,
    scope: str,
) -> dict[str, object]:
    implementation = binding.get("implementation")
    gate = artifact.get("review_gate")
    if (
        not isinstance(implementation, dict)
        or not isinstance(gate, dict)
        or gate != artifact_review_gate(approval_path, scope, str(gate.get("challenge", "")))
        or shutdown.SHA256_RE.fullmatch(binding_digest) is None
        or shutdown.SHA256_RE.fullmatch(artifact_digest) is None
    ):
        raise TaskFrontmatterError("Source-1383 artifact review gate is malformed.")
    return {
        "schema": ARTIFACT_APPROVAL_SCHEMA,
        "artifact": str(artifact_path),
        "artifact_schema": artifact.get("schema"),
        "artifact_sha256": artifact_digest,
        "prepared_binding_sha256": binding_digest,
        "implementation_sha256": implementation.get("sha256"),
        "challenge": gate["challenge"],
        "reviewer": shutdown.REVIEWER_IDENTITY,
        "verdict": "PASS",
        "signature_algorithm": "Ed25519",
        "public_key_sha256": shutdown.REVIEWER_PUBLIC_KEY_SHA256,
        "scope": scope,
    }


def validate_artifact_approval(
    binding: dict[str, object],
    binding_digest: str,
    artifact: dict[str, object],
    artifact_path: Path,
    artifact_digest: str,
    approval_path: Path,
    scope: str,
) -> tuple[dict[str, object], bytes]:
    loaded = shutdown.read_private_json(approval_path, required=True)
    assert loaded is not None
    approval, payload = loaded
    unsigned = artifact_review_record(
        binding,
        binding_digest,
        artifact,
        artifact_path,
        artifact_digest,
        approval_path,
        scope,
    )
    signature_value = approval.get("signature")
    if set(approval) != {*unsigned, "signature"} or any(approval.get(key) != value for key, value in unsigned.items()) or not isinstance(signature_value, str):
        raise TaskFrontmatterError("Source-1383 artifact review approval does not match its packet.")
    try:
        signature = base64.b64decode(signature_value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise TaskFrontmatterError("Source-1383 artifact review signature is malformed.") from exc
    shutdown.verify_review_signature(shutdown.canonical_json(unsigned), signature)
    return approval, payload


def reviewed_artifact(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    path: Path,
    approval_path: Path,
    schema: str,
    scope: str,
    body: dict[str, object],
) -> tuple[dict[str, object], str, bytes]:
    if shutdown.path_entry_exists(path):
        artifact, payload = shutdown.read_immutable_json(path)
        candidate = dict(artifact)
        created_at = candidate.pop("created_at", None)
        gate = candidate.pop("review_gate", None)
        if (
            not isinstance(created_at, str)
            or not isinstance(gate, dict)
            or candidate != body
            or artifact.get("schema") != schema
            or gate != artifact_review_gate(approval_path, scope, str(gate.get("challenge", "")))
        ):
            raise TaskFrontmatterError("existing Source-1383 reviewed artifact differs from current evidence.")
    else:
        artifact = {
            **body,
            "created_at": datetime.now().astimezone().isoformat(),
            "review_gate": artifact_review_gate(approval_path, scope, secrets.token_hex(32)),
        }
        payload = write_immutable(path, artifact, "Source-1383 reviewed artifact")
    artifact_digest = sha256(payload)
    approval_loaded = shutdown.read_private_json(approval_path)
    if approval_loaded is not None:
        _approval, approval_payload = validate_artifact_approval(
            binding,
            binding_digest,
            artifact,
            path,
            artifact_digest,
            approval_path,
            scope,
        )
        return artifact, artifact_digest, approval_payload
    unsigned = artifact_review_record(
        binding,
        binding_digest,
        artifact,
        path,
        artifact_digest,
        approval_path,
        scope,
    )
    signed_payload = shutdown.canonical_json(unsigned)
    print(f"Source-1383 reviewed artifact ready under locks: {path}", flush=True)
    print(f"Source-1383 reviewed artifact sha256: {artifact_digest}", flush=True)
    print(f"Source-1383 artifact review unsigned payload base64: {base64.b64encode(signed_payload).decode('ascii')}", flush=True)
    print("awaiting reviewer Ed25519 signature on stdin: SIGNATURE <base64>", flush=True)
    line = sys.stdin.readline()
    if not line.startswith("SIGNATURE ") or not line.endswith("\n"):
        raise TaskFrontmatterError("Source-1383 locked artifact review did not receive a reviewer signature.")
    signature_value = line[len("SIGNATURE ") : -1]
    try:
        signature = base64.b64decode(signature_value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise TaskFrontmatterError("Source-1383 artifact reviewer signature encoding is invalid.") from exc
    shutdown.verify_review_signature(signed_payload, signature)
    expected = {**unsigned, "signature": signature_value}
    approval_payload = shutdown.write_private_json(approval_path, expected, final=True)
    checked, checked_payload = validate_artifact_approval(
        binding,
        binding_digest,
        artifact,
        path,
        artifact_digest,
        approval_path,
        scope,
    )
    if checked != expected or checked_payload != approval_payload:
        raise TaskFrontmatterError("Source-1383 artifact approval changed after publication.")
    return artifact, artifact_digest, approval_payload


def load_reviewed_artifact(
    binding: dict[str, object],
    binding_digest: str,
    path: Path,
    approval_path: Path,
    schema: str,
    scope: str,
) -> tuple[dict[str, object], str, bytes]:
    artifact, payload = shutdown.read_immutable_json(path)
    if artifact.get("schema") != schema or artifact.get("prepared_binding_sha256") != binding_digest:
        raise TaskFrontmatterError("Source-1383 reviewed artifact identity changed.")
    artifact_digest = sha256(payload)
    _approval, approval_payload = validate_artifact_approval(
        binding,
        binding_digest,
        artifact,
        path,
        artifact_digest,
        approval_path,
        scope,
    )
    return artifact, artifact_digest, approval_payload


def build_binding(
    args: Args,
    markdown: tuple[Path, ...],
    marker_binding: dict[str, object],
    packet: dict[str, object],
    records: dict[str, dict[str, object]],
    normalized: bool,
) -> dict[str, object]:
    snapshots = {path: shutdown.task_snapshot(path) for path in markdown}
    return {
        "schema": BINDING_SCHEMA,
        "created_at": datetime.now().astimezone().isoformat(),
        "purpose": REVIEW_SCOPE,
        "root": str(args.root),
        "authority": validate_authority(args),
        "implementation": helper_identity(),
        "review_gate": review_gate(args, secrets.token_hex(32)),
        "source1376_chain": {
            "marker_binding": file_anchor(args.marker_binding, frozenset({0o444}), "Source-1376 marker binding"),
            "marker_approval": file_anchor(args.marker_approval, frozenset({0o400}), "Source-1376 marker approval"),
            "execution_packet": file_anchor(args.source1376_packet, frozenset({0o444}), "Source-1376 execution packet"),
            "supplemental_packet": file_anchor(args.source1376_envelope, frozenset({0o444}), "Source-1376 supplemental packet"),
            "source_and_manager_pre_handoff": {task_ref: marker_inventory_entry(marker_binding, task_ref) for task_ref in (SOURCE_REF, MANAGER_REF)},
            "completed_destination_sha256": records[DESTINATION_REF]["sha256"],
            "packet_schema": packet.get("schema"),
        },
        "roles": records,
        "source_items": list(SOURCE_ITEMS),
        "source_queue_sha256": SOURCE_QUEUE_SHA256,
        "private_branch_handoff": private_handoff_custody(args),
        "temporary_manager_plan": temporary_plan_custody(),
        "initial_markdown_inventory": [shutdown.snapshot_manifest_entry(args.root, path, *snapshots[path]) for path in markdown],
        "active_vl_inventory": active_vl_manifest(args, markdown),
        "protected_human_inventory": protected_human_manifest(args, markdown),
        "protected_hamh": unique_target_record(args, markdown, HUMAN_TARGET),
        "protected_vl_root": unique_target_record(args, markdown, VL_ROOT_TARGET),
        "protected_source1376_external_survivors": source1376_external_survivors(args, packet),
        "timer": timer_custody(),
        "receipt_directory": receipt_directory_anchor(args, normalized),
        "artifact_outputs": {
            "stage_one": str(stage_one_path(args)),
            "stage_one_review": str(stage_one_approval_path(args)),
            "plan_disposal_receipt": str(plan_disposal_receipt_path(args)),
            "retained_temporary_plan": str(disposed_plan_path(args)),
            "branch_final": str(branch_packet_path(args)),
            "branch_final_review": str(branch_approval_path(args)),
            "overall_packet": str(args.packet_output),
        },
        "execution_order": [
            "transfer_source_queue",
            "close_source_worker",
            "publish_and_review_stage_one",
            "move_exact_temporary_plan_to_receipt_custody_and_record_parent_consumption",
            "close_private_manager",
            "publish_and_review_branch_final",
            "preserve_amh_root_pending_authorized_hamh_resolution",
            "publish_packet",
        ],
        "mutation_allowlist": [SOURCE_REF, MANAGER_REF, DESTINATION_REF, "TODO.md"],
        "boundaries": {
            "completion_claim": "this packet covers only the named private-VL branch; it does not claim AMH-root or all-VL completion",
            "amh_root": "preserve amh:1 until protected hamh:1 is resolved by its authorized owner under exact Human authority",
            "human_contact": "forbidden",
            "human_owned_sessions": "all h*/hamh:* excluded from mutation",
            "mailbox": "no access or mutation",
            "pcodx": "unused",
            "production": "no access or mutation",
            "source1352": "preserve accepted receipt and do not resend",
            "vl_root": "preserve vlcontext_recovery:0; never wait, replace, kill, or relaunch it",
            "legacy_targets": "never relaunch",
        },
    }


def load_binding(args: Args) -> tuple[dict[str, object], str, bytes]:
    binding, payload = shutdown.read_immutable_json(args.prepared_binding)
    digest = sha256(payload)
    if digest != args.prepared_binding_sha256 or binding.get("schema") != BINDING_SCHEMA or binding.get("root") != str(args.root):
        raise TaskFrontmatterError("Source-1383 prepared binding identity changed.")
    _approval, approval_payload = validate_review_approval(args, binding, digest)
    return binding, digest, approval_payload


def record_line(binding_digest: str, approval_digest: str, operation: str, **values: object) -> str:
    record = {
        "operation": operation,
        "authority": f"{AUTHORITY_REF}:1-3",
        "authority_sha256": AUTHORITY_SHA256,
        "prepared_binding_sha256": binding_digest,
        "review_approval_sha256": approval_digest,
        **values,
    }
    return f"Source-1383 {json.dumps(record, ensure_ascii=True, separators=(',', ':'), sort_keys=True)}"


def transfer_postimages(
    args: Args,
    binding_digest: str,
    approval_payload: bytes,
    source_text: str,
    destination_text: str,
) -> tuple[str, str, str, str]:
    source_metadata = shutdown.require_v1_metadata(source_text)
    destination_metadata = shutdown.require_v1_metadata(destination_text)
    approval_digest = sha256(approval_payload)
    sent = record_line(
        binding_digest,
        approval_digest,
        "pending-closure-transfer-sent",
        source=SOURCE_REF,
        source_target=SOURCE_TARGET,
        destination=DESTINATION_REF,
        destination_target=DESTINATION_TARGET,
        source_sha256=sha256(source_text.encode()),
        source_status=source_metadata.status,
        source_blocked_on=source_metadata.blocked_on,
        queue_sha256=SOURCE_QUEUE_SHA256,
        count=len(SOURCE_ITEMS),
    )
    received = record_line(
        binding_digest,
        approval_digest,
        "pending-closure-transfer-received",
        source=SOURCE_REF,
        source_target=SOURCE_TARGET,
        destination=DESTINATION_REF,
        destination_target=DESTINATION_TARGET,
        source_sha256=sha256(source_text.encode()),
        source_status=source_metadata.status,
        source_blocked_on=source_metadata.blocked_on,
        queue_sha256=SOURCE_QUEUE_SHA256,
        count=len(SOURCE_ITEMS),
    )
    prepared_source = shutdown.update_frontmatter_status(source_text, "blocked", TRANSFER_BLOCKER, args.root)
    source_after = shutdown.append_comment(shutdown.render_pending_items(prepared_source, ()), sent)
    destination_after = shutdown.append_comment(
        shutdown.render_pending_items(destination_text, (*destination_metadata.pending_task_items, *SOURCE_ITEMS)),
        received,
    )
    return source_after, destination_after, sent, received


def transfer_receipt_value(
    args: Args,
    binding_digest: str,
    approval_payload: bytes,
    source_before: str,
    source_after: str,
    destination_before: str,
    destination_after: str,
    sent: str,
    received: str,
) -> dict[str, object]:
    source_metadata = shutdown.require_v1_metadata(source_before)
    return {
        "schema": TRANSFER_RECEIPT_SCHEMA,
        "authority": f"{AUTHORITY_REF}:1-3",
        "authority_sha256": AUTHORITY_SHA256,
        "prepared_binding": str(args.prepared_binding),
        "prepared_binding_sha256": binding_digest,
        "review_approval": str(args.review_approval),
        "review_approval_sha256": sha256(approval_payload),
        "source1376_packet_sha256": args.source1376_packet_sha256,
        "source": SOURCE_REF,
        "source_target": SOURCE_TARGET,
        "source_before_sha256": sha256(source_before.encode()),
        "source_after_sha256": sha256(source_after.encode()),
        "source_status": source_metadata.status,
        "source_blocked_on": source_metadata.blocked_on,
        "items": list(SOURCE_ITEMS),
        "count": len(SOURCE_ITEMS),
        "queue_sha256": SOURCE_QUEUE_SHA256,
        "destination": DESTINATION_REF,
        "destination_target": DESTINATION_TARGET,
        "destination_before_sha256": sha256(destination_before.encode()),
        "destination_after_sha256": sha256(destination_after.encode()),
        "sent_record": sent,
        "received_record": received,
        "mail": "suppressed",
        "recovery_record": str(transfer_journal_path(args)),
    }


def validate_transfer_receipt(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    value: dict[str, object],
) -> tuple[str, str]:
    roles = binding.get("roles")
    if not isinstance(roles, dict):
        raise TaskFrontmatterError("Source-1383 binding roles are malformed.")
    source_record = roles.get(SOURCE_REF)
    destination_record = roles.get(DESTINATION_REF)
    if not isinstance(source_record, dict) or not isinstance(destination_record, dict):
        raise TaskFrontmatterError("Source-1383 binding omits transfer roles.")
    source_before = str(source_record.get("full_text", ""))
    destination_before = str(destination_record.get("full_text", ""))
    source_after, destination_after, sent, received = transfer_postimages(
        args,
        binding_digest,
        approval_payload,
        source_before,
        destination_before,
    )
    expected = transfer_receipt_value(
        args,
        binding_digest,
        approval_payload,
        source_before,
        source_after,
        destination_before,
        destination_after,
        sent,
        received,
    )
    if value != expected:
        raise TaskFrontmatterError("Source-1383 transfer receipt does not rederive from the reviewed binding.")
    return source_after, destination_after


def finish_transfer_locked(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    markdown: tuple[Path, ...],
    journal_value: dict[str, object],
    journal_payload: bytes,
) -> dict[str, object]:
    receipt = journal_value.get("receipt")
    if journal_value.get("schema") != TRANSFER_JOURNAL_SCHEMA or not isinstance(receipt, dict):
        raise TaskFrontmatterError("Source-1383 transfer journal is malformed.")
    source_after, destination_after = validate_transfer_receipt(args, binding, binding_digest, approval_payload, receipt)
    roles = binding.get("roles")
    assert isinstance(roles, dict)
    source_record = cast(dict[str, object], roles[SOURCE_REF])
    destination_record = cast(dict[str, object], roles[DESTINATION_REF])
    source_before = str(source_record["full_text"])
    destination_before = str(destination_record["full_text"])
    if (
        journal_value.get("source_before") != source_before
        or journal_value.get("source_after") != source_after
        or journal_value.get("destination_before") != destination_before
        or journal_value.get("destination_after") != destination_after
        or journal_value.get("receipt_path") != str(transfer_receipt_path(args))
        or journal_value.get("markdown_paths") != [str(path) for path in markdown]
    ):
        raise TaskFrontmatterError("Source-1383 transfer journal states changed.")
    unchanged = journal_value.get("unchanged_sha256")
    if not isinstance(unchanged, dict) or any(not isinstance(key, str) or not isinstance(value, str) for key, value in unchanged.items()):
        raise TaskFrontmatterError("Source-1383 transfer journal unchanged map is malformed.")
    affected = {source_path(args, SOURCE_REF), source_path(args, DESTINATION_REF)}
    expected_unchanged = {shutdown.relative_task_ref(args.root, path): sha256(shutdown.task_bytes(path)) for path in markdown if path not in affected}
    if unchanged != expected_unchanged:
        raise TaskFrontmatterError("an unrelated task changed while the Source-1383 transfer awaited recovery.")
    for path, before_text, after_text in (
        (source_path(args, SOURCE_REF), source_before, source_after),
        (source_path(args, DESTINATION_REF), destination_before, destination_after),
    ):
        state, current = shutdown.task_snapshot(path)
        if current == before_text.encode():
            shutdown.replace_if_unchanged_locked(path, after_text, state)
        elif current != after_text.encode():
            raise TaskFrontmatterError(f"{path.name} conflicts with Source-1383 transfer recovery.")
    shutdown.fsync_task_directories(source_path(args, SOURCE_REF), source_path(args, DESTINATION_REF))
    parsed, malformed = active_inventory(args, markdown)
    if any(shutdown.raw_target_claims(text, DESTINATION_TARGET) for text in malformed.values()):
        raise TaskFrontmatterError("a malformed record claims the Source-1383 escrow target.")
    destination = source_path(args, DESTINATION_REF)
    if tuple(path for path, metadata in parsed.items() if metadata.runat == DESTINATION_TARGET) != (destination,):
        raise TaskFrontmatterError("Source-1383 escrow target lacks singular active ownership.")
    for item in SOURCE_ITEMS:
        owners = Counter(path for path, metadata in parsed.items() for candidate in metadata.pending_task_items if candidate == item)
        if owners != Counter({destination: 1}):
            raise TaskFrontmatterError(f"Source-1383 transferred item lacks exactly one active owner: {item}")
    existing = shutdown.read_private_json(transfer_receipt_path(args))
    if existing is None:
        shutdown.write_private_json(transfer_receipt_path(args), receipt, final=True)
    elif existing[0] != receipt:
        raise TaskFrontmatterError("Source-1383 transfer receipt conflicts with its recovery record.")
    shutdown.remove_private_json(transfer_journal_path(args), journal_payload)
    return receipt


def commit_transfer_locked(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    markdown: tuple[Path, ...],
) -> dict[str, object]:
    existing_receipt = shutdown.read_private_json(transfer_receipt_path(args))
    existing_journal = shutdown.read_private_json(transfer_journal_path(args))
    if existing_receipt is not None and existing_journal is None:
        _source_after, _destination_after = validate_transfer_receipt(args, binding, binding_digest, approval_payload, existing_receipt[0])
        return existing_receipt[0]
    if existing_journal is not None:
        return finish_transfer_locked(args, binding, binding_digest, approval_payload, markdown, existing_journal[0], existing_journal[1])
    if existing_receipt is not None:
        raise TaskFrontmatterError("Source-1383 transfer receipt appeared beside a new recovery journal.")
    roles = binding.get("roles")
    assert isinstance(roles, dict)
    source_before = str(cast(dict[str, object], roles[SOURCE_REF])["full_text"])
    destination_before = str(cast(dict[str, object], roles[DESTINATION_REF])["full_text"])
    source = source_path(args, SOURCE_REF)
    destination = source_path(args, DESTINATION_REF)
    if shutdown.task_bytes(source) != source_before.encode() or shutdown.task_bytes(destination) != destination_before.encode():
        raise TaskFrontmatterError("Source-1383 transfer preimage changed after review.")
    parsed, malformed = active_inventory(args, markdown)
    for target, expected_path in ((SOURCE_TARGET, source), (DESTINATION_TARGET, destination)):
        if any(shutdown.raw_target_claims(text, target) for text in malformed.values()):
            raise TaskFrontmatterError(f"a malformed record claims exact transfer target {target}.")
        if tuple(path for path, metadata in parsed.items() if metadata.runat == target) != (expected_path,):
            raise TaskFrontmatterError(f"exact transfer target {target} lacks singular active ownership.")
    for item in SOURCE_ITEMS:
        owners = Counter(path for path, metadata in parsed.items() for candidate in metadata.pending_task_items if candidate == item)
        if owners != Counter({source: 1}):
            raise TaskFrontmatterError(f"Source-1383 item pre-transfer ownership changed: {item}")
    source_after, destination_after, sent, received = transfer_postimages(
        args,
        binding_digest,
        approval_payload,
        source_before,
        destination_before,
    )
    receipt = transfer_receipt_value(
        args,
        binding_digest,
        approval_payload,
        source_before,
        source_after,
        destination_before,
        destination_after,
        sent,
        received,
    )
    affected = {source, destination}
    journal: dict[str, object] = {
        "schema": TRANSFER_JOURNAL_SCHEMA,
        "source_before": source_before,
        "source_after": source_after,
        "destination_before": destination_before,
        "destination_after": destination_after,
        "markdown_paths": [str(path) for path in markdown],
        "unchanged_sha256": {shutdown.relative_task_ref(args.root, path): sha256(shutdown.task_bytes(path)) for path in markdown if path not in affected},
        "receipt_path": str(transfer_receipt_path(args)),
        "receipt": receipt,
    }
    journal_payload = shutdown.write_private_json(transfer_journal_path(args), journal, final=False)
    return finish_transfer_locked(args, binding, binding_digest, approval_payload, markdown, journal, journal_payload)


def stage_one_body(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    markdown: tuple[Path, ...],
) -> dict[str, object]:
    transfer_loaded = shutdown.read_private_json(transfer_receipt_path(args), required=True)
    child_loaded = shutdown.read_private_json(close_receipt_path(args, ROLE_BY_NAME["source_worker"]), required=True)
    assert transfer_loaded is not None and child_loaded is not None
    _source_after, destination_after = validate_transfer_receipt(
        args,
        binding,
        binding_digest,
        approval_payload,
        transfer_loaded[0],
    )
    child_after, _todo_after = validate_close_receipt(
        args,
        binding,
        binding_digest,
        approval_payload,
        ROLE_BY_NAME["source_worker"],
        child_loaded[0],
    )
    source = source_path(args, SOURCE_REF)
    manager_task = source_path(args, MANAGER_REF)
    destination = source_path(args, DESTINATION_REF)
    manager_before = str(role_record(binding, ROLE_BY_NAME["private_manager"])["full_text"])
    if (
        shutdown.task_bytes(source) != child_after.encode()
        or shutdown.task_row_sections(args.root, source) != ("previous",)
        or shutdown.task_bytes(manager_task) != manager_before.encode()
        or shutdown.task_row_sections(args.root, manager_task) != ("current",)
        or shutdown.task_bytes(destination) != destination_after.encode()
        or temporary_plan_custody() != binding.get("temporary_manager_plan")
        or private_handoff_custody(args) != binding.get("private_branch_handoff")
    ):
        raise TaskFrontmatterError("Source-1383 stage-one evidence changed before review.")
    manager_metadata = shutdown.require_v1_metadata(manager_before)
    if manager_metadata.pending_task_items or manager_metadata.status != "long_running":
        raise TaskFrontmatterError("Source-1383 private manager is not queue-empty and open at stage one.")
    return {
        "schema": STAGE_ONE_SCHEMA,
        "prepared_binding_sha256": binding_digest,
        "initial_review_approval_sha256": sha256(approval_payload),
        "authority": binding["authority"],
        "private_branch_handoff": binding["private_branch_handoff"],
        "transfer_receipt": transfer_loaded[0],
        "child_close_receipt": child_loaded[0],
        "child_final": task_record(args, SOURCE_REF),
        "destination": task_record(args, DESTINATION_REF),
        "private_manager_preclose": task_record(args, MANAGER_REF),
        "temporary_manager_plan": binding["temporary_manager_plan"],
        "protected_hamh": unique_target_record(args, markdown, HUMAN_TARGET),
        "protected_vl_root": unique_target_record(args, markdown, VL_ROOT_TARGET),
        "next_sequence": ["record_parent_consumption", "dispose_exact_temporary_plan", "close_private_manager"],
    }


def validate_plan_disposal_receipt(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    stage_digest: str,
    stage_approval_payload: bytes,
    value: dict[str, object],
) -> tuple[str, str]:
    manager_before = str(role_record(binding, ROLE_BY_NAME["private_manager"])["full_text"])
    record = record_line(
        binding_digest,
        sha256(approval_payload),
        "private-manager-consumed-reviewed-stage-one",
        manager=MANAGER_REF,
        manager_target=MANAGER_TARGET,
        stage_one=str(stage_one_path(args)),
        stage_one_sha256=stage_digest,
        stage_one_review_sha256=sha256(stage_approval_payload),
        child_close_receipt=str(close_receipt_path(args, ROLE_BY_NAME["source_worker"])),
        temporary_plan_sha256=TEMPORARY_PLAN_SHA256,
    )
    manager_after = shutdown.append_comment(manager_before, record)
    plan_anchor = cast(dict[str, object], binding["temporary_manager_plan"])
    expected = {
        "schema": PLAN_DISPOSAL_RECEIPT_SCHEMA,
        "authority": f"{AUTHORITY_REF}:1-3",
        "authority_sha256": AUTHORITY_SHA256,
        "prepared_binding_sha256": binding_digest,
        "initial_review_approval_sha256": sha256(approval_payload),
        "stage_one": str(stage_one_path(args)),
        "stage_one_sha256": stage_digest,
        "stage_one_review": str(stage_one_approval_path(args)),
        "stage_one_review_sha256": sha256(stage_approval_payload),
        "manager": MANAGER_REF,
        "manager_before": manager_before,
        "manager_after": manager_after,
        "manager_consumption_record": record,
        "temporary_plan": plan_anchor,
        "retained_plan": {
            "path": str(disposed_plan_path(args)),
            "original_path": str(TEMPORARY_PLAN),
            "sha256": plan_anchor.get("sha256"),
            "mode": plan_anchor.get("mode"),
            "size": plan_anchor.get("size"),
            "device": plan_anchor.get("device"),
            "inode": plan_anchor.get("inode"),
            "source_git_status_after": "",
            "full_text": plan_anchor.get("full_text"),
        },
        "temporary_plan_disposition": "atomically moved without replacement into private receipt custody after exact byte, inode, ownership, mode, and untracked-path verification",
        "recovery_record": str(plan_disposal_journal_path(args)),
    }
    if value != expected:
        raise TaskFrontmatterError("Source-1383 plan-disposal receipt does not rederive from reviewed stage one.")
    return manager_before, manager_after


def finish_plan_disposal_locked(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    stage_digest: str,
    stage_approval_payload: bytes,
    journal_value: dict[str, object],
    journal_payload: bytes,
    markdown: tuple[Path, ...],
) -> dict[str, object]:
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    receipt = journal_value.get("receipt")
    if journal_value.get("schema") != PLAN_DISPOSAL_JOURNAL_SCHEMA or not isinstance(receipt, dict):
        raise TaskFrontmatterError("Source-1383 plan-disposal recovery record is malformed.")
    index_lock_token = journal_value.get("git_index_lock_token")
    if not isinstance(index_lock_token, str) or shutdown.SHA256_RE.fullmatch(index_lock_token) is None:
        raise TaskFrontmatterError("Source-1383 plan-disposal recovery lacks its Git-index exclusion token.")
    manager_before, manager_after = validate_plan_disposal_receipt(
        args,
        binding,
        binding_digest,
        approval_payload,
        stage_digest,
        stage_approval_payload,
        receipt,
    )
    if journal_value.get("receipt_path") != str(plan_disposal_receipt_path(args)):
        raise TaskFrontmatterError("Source-1383 plan-disposal recovery identity changed.")
    plan_anchor = cast(dict[str, object], binding["temporary_manager_plan"])
    with git_index_exclusion(index_lock_token):
        if shutdown.path_entry_exists(TEMPORARY_PLAN):
            if shutdown.path_entry_exists(disposed_plan_path(args)):
                raise TaskFrontmatterError("Source-1383 temporary plan exists beside retained receipt custody.")
            if temporary_plan_custody() != plan_anchor:
                raise TaskFrontmatterError("Source-1383 temporary manager plan changed before exact custody move.")
            rename_no_replace(TEMPORARY_PLAN, disposed_plan_path(args))
        retained = retained_plan_custody(args, plan_anchor)
        if retained != receipt.get("retained_plan"):
            raise TaskFrontmatterError("Source-1383 retained plan differs from its recovery receipt.")
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    manager_task = source_path(args, MANAGER_REF)
    manager_state, manager_current = shutdown.task_snapshot(manager_task)
    if manager_current == manager_before.encode():
        shutdown.replace_if_unchanged_locked(manager_task, manager_after, manager_state)
        shutdown.fsync_task_directories(manager_task)
    elif manager_current != manager_after.encode():
        raise TaskFrontmatterError("Source-1383 private manager conflicts with stage-one consumption recovery.")
    existing = shutdown.read_private_json(plan_disposal_receipt_path(args))
    if existing is None:
        shutdown.write_private_json(plan_disposal_receipt_path(args), receipt, final=True)
    elif existing[0] != receipt:
        raise TaskFrontmatterError("Source-1383 plan-disposal receipt conflicts with recovery.")
    shutdown.remove_private_json(plan_disposal_journal_path(args), journal_payload)
    return receipt


def dispose_plan_and_record_parent_locked(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    stage_digest: str,
    stage_approval_payload: bytes,
    markdown: tuple[Path, ...],
) -> dict[str, object]:
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    receipt_loaded = shutdown.read_private_json(plan_disposal_receipt_path(args))
    journal_loaded = shutdown.read_private_json(plan_disposal_journal_path(args))
    if receipt_loaded is not None and journal_loaded is None:
        _manager_before, _manager_after = validate_plan_disposal_receipt(
            args,
            binding,
            binding_digest,
            approval_payload,
            stage_digest,
            stage_approval_payload,
            receipt_loaded[0],
        )
        retained = retained_plan_custody(args, cast(dict[str, object], binding["temporary_manager_plan"]))
        if retained != receipt_loaded[0].get("retained_plan"):
            raise TaskFrontmatterError("Source-1383 retained plan differs from its final receipt.")
        return receipt_loaded[0]
    if journal_loaded is not None:
        return finish_plan_disposal_locked(
            args,
            binding,
            binding_digest,
            approval_payload,
            stage_digest,
            stage_approval_payload,
            journal_loaded[0],
            journal_loaded[1],
            markdown,
        )
    if receipt_loaded is not None:
        raise TaskFrontmatterError("Source-1383 plan-disposal receipt appeared beside a new journal.")
    temporary_plan = temporary_plan_custody()
    if temporary_plan != binding.get("temporary_manager_plan"):
        raise TaskFrontmatterError("Source-1383 temporary manager plan changed after initial review.")
    skeleton: dict[str, object] = {
        "schema": PLAN_DISPOSAL_RECEIPT_SCHEMA,
        "authority": f"{AUTHORITY_REF}:1-3",
        "authority_sha256": AUTHORITY_SHA256,
        "prepared_binding_sha256": binding_digest,
        "initial_review_approval_sha256": sha256(approval_payload),
        "stage_one": str(stage_one_path(args)),
        "stage_one_sha256": stage_digest,
        "stage_one_review": str(stage_one_approval_path(args)),
        "stage_one_review_sha256": sha256(stage_approval_payload),
        "manager": MANAGER_REF,
        "manager_before": "",
        "manager_after": "",
        "manager_consumption_record": "",
        "temporary_plan": temporary_plan,
        "retained_plan": {
            "path": str(disposed_plan_path(args)),
            "original_path": str(TEMPORARY_PLAN),
            "sha256": temporary_plan["sha256"],
            "mode": temporary_plan["mode"],
            "size": temporary_plan["size"],
            "device": temporary_plan["device"],
            "inode": temporary_plan["inode"],
            "source_git_status_after": "",
            "full_text": temporary_plan["full_text"],
        },
        "temporary_plan_disposition": "atomically moved without replacement into private receipt custody after exact byte, inode, ownership, mode, and untracked-path verification",
        "recovery_record": str(plan_disposal_journal_path(args)),
    }
    manager_before = str(role_record(binding, ROLE_BY_NAME["private_manager"])["full_text"])
    record = record_line(
        binding_digest,
        sha256(approval_payload),
        "private-manager-consumed-reviewed-stage-one",
        manager=MANAGER_REF,
        manager_target=MANAGER_TARGET,
        stage_one=str(stage_one_path(args)),
        stage_one_sha256=stage_digest,
        stage_one_review_sha256=sha256(stage_approval_payload),
        child_close_receipt=str(close_receipt_path(args, ROLE_BY_NAME["source_worker"])),
        temporary_plan_sha256=TEMPORARY_PLAN_SHA256,
    )
    receipt = {
        **skeleton,
        "manager_before": manager_before,
        "manager_after": shutdown.append_comment(manager_before, record),
        "manager_consumption_record": record,
    }
    journal: dict[str, object] = {
        "schema": PLAN_DISPOSAL_JOURNAL_SCHEMA,
        "git_index_lock_token": secrets.token_hex(32),
        "receipt_path": str(plan_disposal_receipt_path(args)),
        "receipt": receipt,
    }
    journal_payload = shutdown.write_private_json(plan_disposal_journal_path(args), journal, final=False)
    return finish_plan_disposal_locked(
        args,
        binding,
        binding_digest,
        approval_payload,
        stage_digest,
        stage_approval_payload,
        journal,
        journal_payload,
        markdown,
    )


def role_record(binding: dict[str, object], role: Role) -> dict[str, object]:
    roles = binding.get("roles")
    if not isinstance(roles, dict) or not isinstance(roles.get(role.task_ref), dict):
        raise TaskFrontmatterError(f"Source-1383 binding omits {role.name}.")
    return cast(dict[str, object], roles[role.task_ref])


def expected_role_preimage(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    role: Role,
) -> str:
    record = role_record(binding, role)
    if role.name == "amh_root":
        return str(record["full_text"])
    if role.name == "private_manager":
        loaded = shutdown.read_private_json(plan_disposal_receipt_path(args), required=True)
        assert loaded is not None
        stage, stage_payload = shutdown.read_immutable_json(stage_one_path(args))
        stage_digest = sha256(stage_payload)
        _stage_approval, stage_approval_payload = validate_artifact_approval(
            binding,
            binding_digest,
            stage,
            stage_one_path(args),
            stage_digest,
            stage_one_approval_path(args),
            STAGE_ONE_REVIEW_SCOPE,
        )
        _manager_before, manager_after = validate_plan_disposal_receipt(
            args,
            binding,
            binding_digest,
            approval_payload,
            stage_digest,
            stage_approval_payload,
            loaded[0],
        )
        return manager_after
    loaded = shutdown.read_private_json(transfer_receipt_path(args), required=True)
    assert loaded is not None
    source_after, _destination_after = validate_transfer_receipt(
        args,
        binding,
        binding_digest,
        approval_payload,
        loaded[0],
    )
    return source_after


def close_note_line(
    binding_digest: str,
    approval_payload: bytes,
    role: Role,
    pane_id: str,
    task_before: str,
) -> str:
    return record_line(
        binding_digest,
        sha256(approval_payload),
        "lifecycle-close",
        role=role.name,
        task=role.task_ref,
        target=role.target,
        pane_id=pane_id,
        task_before_sha256=sha256(task_before.encode()),
        mail="suppressed",
    )


def stop_bound_target(args: Args, role: Role, pane_id: str) -> str:
    stop_args = shutdown.StopArgs(
        target=role.target,
        wait_s=10.0,
        lines=2000,
        dry_run=False,
        allow_self=False,
        root=args.root,
        task_file=role.task_ref,
        no_feedback=True,
        feedback_wait_s=0.0,
        bound_symbolic_target=role.target,
        bound_pane_id=pane_id,
    )
    return shutdown.stop(stop_args)


def validate_close_receipt(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    role: Role,
    value: dict[str, object],
) -> tuple[str, str]:
    before = expected_role_preimage(args, binding, binding_digest, approval_payload, role)
    pane_id = str(role_record(binding, role).get("pane_id", ""))
    note = close_note_line(binding_digest, approval_payload, role, pane_id, before)
    in_progress = shutdown.update_frontmatter_status(
        shutdown.append_comment(before, note),
        "blocked",
        f"Source-1383 exact {role.name} lifecycle closure in progress",
        args.root,
    )
    session_id = value.get("session_id")
    closed_at = value.get("closed_at")
    if not isinstance(session_id, str) or not isinstance(closed_at, str):
        raise TaskFrontmatterError(f"Source-1383 {role.name} close receipt timestamp or session is malformed.")
    try:
        close_time = datetime.fromisoformat(closed_at)
    except ValueError as exc:
        raise TaskFrontmatterError(f"Source-1383 {role.name} close timestamp is invalid.") from exc
    after = shutdown.update_frontmatter_status(
        in_progress.rstrip("\n") + shutdown.close_note(role.target, session_id, close_time),
        "done",
        "",
        args.root,
    )
    expected = {
        "schema": CLOSE_RECEIPT_SCHEMA,
        "authority": f"{AUTHORITY_REF}:1-3",
        "authority_sha256": AUTHORITY_SHA256,
        "prepared_binding_sha256": binding_digest,
        "review_approval_sha256": sha256(approval_payload),
        "role": role.name,
        "task": role.task_ref,
        "target": role.target,
        "pane_before": pane_id,
        "pane_after": "",
        "session_id": session_id,
        "closed_at": closed_at,
        "mail": "suppressed",
        "note": note,
        "task_before": before,
        "task_in_progress": in_progress,
        "task_after": after,
        "task_before_sha256": sha256(before.encode()),
        "task_after_sha256": sha256(after.encode()),
        "todo_before": value.get("todo_before"),
        "todo_after": value.get("todo_after"),
        "todo_before_sections": value.get("todo_before_sections"),
        "todo_after_sections": value.get("todo_after_sections"),
        "recovery_record": str(close_journal_path(args, role)),
    }
    if value != expected:
        raise TaskFrontmatterError(f"Source-1383 {role.name} close receipt does not rederive from reviewed custody.")
    todo_before = value.get("todo_before")
    todo_after = value.get("todo_after")
    before_sections = value.get("todo_before_sections")
    after_sections = value.get("todo_after_sections")
    if not isinstance(todo_before, str) or not isinstance(todo_after, str) or before_sections != ["current"] or after_sections != ["previous"]:
        raise TaskFrontmatterError(f"Source-1383 {role.name} TODO evidence is malformed.")
    derived_todo, derived_before, derived_after = shutdown.prepare_todo_close(
        args.root,
        source_path(args, role.task_ref),
        todo_before,
        role.target,
    )
    if derived_todo != todo_after or list(derived_before) != before_sections or list(derived_after) != after_sections:
        raise TaskFrontmatterError(f"Source-1383 {role.name} TODO evidence does not rederive.")
    return after, todo_after


def finish_close_bookkeeping_locked(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    role: Role,
    journal_value: dict[str, object],
    journal_payload: bytes,
    markdown: tuple[Path, ...],
) -> dict[str, object]:
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    receipt = journal_value.get("receipt")
    if journal_value.get("schema") != CLOSE_JOURNAL_SCHEMA or journal_value.get("phase") != "bookkeeping" or not isinstance(receipt, dict):
        raise TaskFrontmatterError(f"Source-1383 {role.name} close bookkeeping journal is malformed.")
    task_after, todo_after = validate_close_receipt(args, binding, binding_digest, approval_payload, role, receipt)
    if journal_value.get("role") != role.name or journal_value.get("receipt_path") != str(close_receipt_path(args, role)):
        raise TaskFrontmatterError(f"Source-1383 {role.name} close journal identity changed.")
    task = source_path(args, role.task_ref)
    todo = args.root / "TODO.md"
    task_before = str(receipt["task_in_progress"])
    todo_before = str(receipt["todo_before"])
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    for path, before_text, after_text in ((todo, todo_before, todo_after), (task, task_before, task_after)):
        state, current = shutdown.task_snapshot(path)
        if current == before_text.encode():
            shutdown.replace_if_unchanged_locked(path, after_text, state)
        elif current != after_text.encode():
            raise TaskFrontmatterError(f"{path.name} conflicts with Source-1383 {role.name} close recovery.")
    shutdown.fsync_task_directories(task, todo)
    if shutdown.exact_pane_id(role.target) or shutdown.exact_pane_id(str(receipt["pane_before"])):
        raise TaskFrontmatterError(f"Source-1383 {role.name} target remains live after close.")
    existing = shutdown.read_private_json(close_receipt_path(args, role))
    if existing is None:
        shutdown.write_private_json(close_receipt_path(args, role), receipt, final=True)
    elif existing[0] != receipt:
        raise TaskFrontmatterError(f"Source-1383 {role.name} close receipt conflicts with recovery.")
    shutdown.remove_private_json(close_journal_path(args, role), journal_payload)
    return receipt


def finish_close_pane_locked(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    role: Role,
    journal_value: dict[str, object],
    journal_payload: bytes,
    markdown: tuple[Path, ...],
) -> dict[str, object]:
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    if journal_value.get("schema") != CLOSE_JOURNAL_SCHEMA or journal_value.get("phase") != "pane" or journal_value.get("role") != role.name:
        raise TaskFrontmatterError(f"Source-1383 {role.name} pane-close journal is malformed.")
    before = expected_role_preimage(args, binding, binding_digest, approval_payload, role)
    pane_id = str(role_record(binding, role).get("pane_id", ""))
    note = close_note_line(binding_digest, approval_payload, role, pane_id, before)
    in_progress = shutdown.update_frontmatter_status(
        shutdown.append_comment(before, note),
        "blocked",
        f"Source-1383 exact {role.name} lifecycle closure in progress",
        args.root,
    )
    if (
        journal_value.get("task_before") != before
        or journal_value.get("task_in_progress") != in_progress
        or journal_value.get("target") != role.target
        or journal_value.get("pane_before") != pane_id
        or journal_value.get("receipt_path") != str(close_receipt_path(args, role))
        or journal_value.get("note") != note
    ):
        raise TaskFrontmatterError(f"Source-1383 {role.name} pane-close journal changed.")
    task = source_path(args, role.task_ref)
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    state, current = shutdown.task_snapshot(task)
    if current == before.encode():
        shutdown.replace_if_unchanged_locked(task, in_progress, state)
        shutdown.fsync_task_directories(task)
    elif current != in_progress.encode():
        raise TaskFrontmatterError(f"Source-1383 {role.name} task conflicts with close intent.")
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    symbolic = shutdown.exact_pane_id(role.target)
    numeric = shutdown.exact_pane_id(pane_id)
    if symbolic not in {"", pane_id} or numeric not in {"", pane_id} or bool(symbolic) != bool(numeric):
        raise TaskFrontmatterError(f"Source-1383 {role.name} pane identity changed before supported close.")
    session_id = ""
    if symbolic:
        validate_binding_unmutated(args, binding, markdown, fresh=False)
        session_id = stop_bound_target(args, role, pane_id)
    if shutdown.exact_pane_id(role.target) or shutdown.exact_pane_id(pane_id):
        raise TaskFrontmatterError(f"Source-1383 {role.name} target remained live after supported close.")
    closed_at = str(journal_value.get("closed_at", ""))
    try:
        close_time = datetime.fromisoformat(closed_at)
    except ValueError as exc:
        raise TaskFrontmatterError(f"Source-1383 {role.name} close timestamp is invalid.") from exc
    after = shutdown.update_frontmatter_status(
        in_progress.rstrip("\n") + shutdown.close_note(role.target, session_id, close_time),
        "done",
        "",
        args.root,
    )
    todo = args.root / "TODO.md"
    todo_before = todo.read_text(encoding="utf-8")
    todo_after, before_sections, after_sections = shutdown.prepare_todo_close(args.root, task, todo_before, role.target)
    receipt: dict[str, object] = {
        "schema": CLOSE_RECEIPT_SCHEMA,
        "authority": f"{AUTHORITY_REF}:1-3",
        "authority_sha256": AUTHORITY_SHA256,
        "prepared_binding_sha256": binding_digest,
        "review_approval_sha256": sha256(approval_payload),
        "role": role.name,
        "task": role.task_ref,
        "target": role.target,
        "pane_before": pane_id,
        "pane_after": "",
        "session_id": session_id,
        "closed_at": closed_at,
        "mail": "suppressed",
        "note": note,
        "task_before": before,
        "task_in_progress": in_progress,
        "task_after": after,
        "task_before_sha256": sha256(before.encode()),
        "task_after_sha256": sha256(after.encode()),
        "todo_before": todo_before,
        "todo_after": todo_after,
        "todo_before_sections": list(before_sections),
        "todo_after_sections": list(after_sections),
        "recovery_record": str(close_journal_path(args, role)),
    }
    bookkeeping = {**journal_value, "phase": "bookkeeping", "session_id": session_id, "receipt": receipt}
    bookkeeping_payload = shutdown.replace_private_json(close_journal_path(args, role), journal_payload, bookkeeping, final=False)
    return finish_close_bookkeeping_locked(args, binding, binding_digest, approval_payload, role, bookkeeping, bookkeeping_payload, markdown)


def validate_role_close_preconditions(
    args: Args,
    binding: dict[str, object],
    role: Role,
    markdown: tuple[Path, ...],
) -> None:
    task = source_path(args, role.task_ref)
    text = task.read_text(encoding="utf-8")
    metadata = shutdown.require_v1_metadata(text)
    if metadata.runat != role.target or metadata.is_manager != role.is_manager or metadata.pending_task_items or shutdown.has_pending_marker(text):
        raise TaskFrontmatterError(f"Source-1383 {role.name} is not the exact queue-empty closure candidate.")
    parsed, malformed = active_inventory(args, markdown)
    if any(shutdown.raw_target_claims(value, role.target) for value in malformed.values()):
        raise TaskFrontmatterError(f"a malformed record claims Source-1383 close target {role.target}.")
    if any(frontmatter_managerat_aliases(value, role.target) for value in malformed.values()):
        raise TaskFrontmatterError(f"a malformed record claims a child of Source-1383 close target {role.target}.")
    if tuple(path for path, candidate in parsed.items() if candidate.runat == role.target) != (task,):
        raise TaskFrontmatterError(f"Source-1383 {role.name} does not have singular active target ownership.")
    children = [(path, candidate) for path, candidate in parsed.items() if candidate.managerat == role.target]
    if role.name == "private_manager" and children:
        raise TaskFrontmatterError("Source-1383 private VL manager still has active children.")
    if role.name == "amh_root":
        external = binding.get("protected_source1376_external_survivors")
        if not isinstance(external, list) or any(not isinstance(value, dict) for value in external):
            raise TaskFrontmatterError("Source-1383 external-survivor binding is malformed.")
        allowed_tasks = {
            str(cast(dict[str, object], binding["protected_hamh"])["task"]),
            *(
                str(cast(dict[str, object], value)["task"])
                for value in external
                if cast(dict[str, object], value).get("manager_target") == AMH_ROOT_TARGET and cast(dict[str, object], value).get("status") != "done"
            ),
        }
        child_tasks = {shutdown.relative_task_ref(args.root, path) for path, _candidate in children}
        if child_tasks != allowed_tasks:
            raise TaskFrontmatterError("Source-1383 AMH root has an active child outside the protected hamh/external-survivor set.")
        if any(candidate.runat == HUMAN_TARGET for _path, candidate in children):
            raise TaskFrontmatterError("Source-1383 cannot close AMH root while protected hamh:1 lacks exact Human closure authority.")


def close_role_locked(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    role: Role,
    markdown: tuple[Path, ...],
) -> dict[str, object]:
    if role.name == "amh_root":
        raise TaskFrontmatterError("Source-1383 keeps AMH root open pending authorized hamh:1 resolution.")
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    receipt_loaded = shutdown.read_private_json(close_receipt_path(args, role))
    journal_loaded = shutdown.read_private_json(close_journal_path(args, role))
    if receipt_loaded is not None and journal_loaded is None:
        task_after, _todo_after = validate_close_receipt(args, binding, binding_digest, approval_payload, role, receipt_loaded[0])
        if shutdown.task_bytes(source_path(args, role.task_ref)) != task_after.encode() or shutdown.task_row_sections(args.root, source_path(args, role.task_ref)) != ("previous",):
            raise TaskFrontmatterError(f"Source-1383 {role.name} final state drifted from its close receipt.")
        return receipt_loaded[0]
    if journal_loaded is not None:
        phase = journal_loaded[0].get("phase")
        if phase == "pane":
            return finish_close_pane_locked(args, binding, binding_digest, approval_payload, role, journal_loaded[0], journal_loaded[1], markdown)
        if phase == "bookkeeping":
            return finish_close_bookkeeping_locked(args, binding, binding_digest, approval_payload, role, journal_loaded[0], journal_loaded[1], markdown)
        raise TaskFrontmatterError(f"Source-1383 {role.name} close journal has an unknown phase.")
    if receipt_loaded is not None:
        raise TaskFrontmatterError(f"Source-1383 {role.name} close receipt has an unexpected journal.")
    expected = expected_role_preimage(args, binding, binding_digest, approval_payload, role)
    if shutdown.task_bytes(source_path(args, role.task_ref)) != expected.encode():
        raise TaskFrontmatterError(f"Source-1383 {role.name} changed before close intent.")
    validate_role_close_preconditions(args, binding, role, markdown)
    pane_id = str(role_record(binding, role).get("pane_id", ""))
    if not pane_id or shutdown.exact_pane_id(role.target) != pane_id or shutdown.exact_pane_id(pane_id) != pane_id:
        raise TaskFrontmatterError(f"Source-1383 {role.name} reviewed pane identity is no longer exact.")
    note = close_note_line(binding_digest, approval_payload, role, pane_id, expected)
    in_progress = shutdown.update_frontmatter_status(
        shutdown.append_comment(expected, note),
        "blocked",
        f"Source-1383 exact {role.name} lifecycle closure in progress",
        args.root,
    )
    journal: dict[str, object] = {
        "schema": CLOSE_JOURNAL_SCHEMA,
        "phase": "pane",
        "role": role.name,
        "task": role.task_ref,
        "target": role.target,
        "pane_before": pane_id,
        "closed_at": datetime.now().astimezone().isoformat(),
        "receipt_path": str(close_receipt_path(args, role)),
        "task_before": expected,
        "task_in_progress": in_progress,
        "note": note,
        "session_id": "",
    }
    journal_payload = shutdown.write_private_json(close_journal_path(args, role), journal, final=False)
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    state, current = shutdown.task_snapshot(source_path(args, role.task_ref))
    if current != expected.encode():
        raise TaskFrontmatterError(f"Source-1383 {role.name} changed while close intent was published.")
    shutdown.replace_if_unchanged_locked(source_path(args, role.task_ref), in_progress, state)
    shutdown.fsync_task_directories(source_path(args, role.task_ref))
    return finish_close_pane_locked(args, binding, binding_digest, approval_payload, role, journal, journal_payload, markdown)


def validate_binding_unmutated(
    args: Args,
    binding: dict[str, object],
    markdown: tuple[Path, ...],
    *,
    fresh: bool,
) -> None:
    expected_outputs = {
        "stage_one": str(stage_one_path(args)),
        "stage_one_review": str(stage_one_approval_path(args)),
        "plan_disposal_receipt": str(plan_disposal_receipt_path(args)),
        "retained_temporary_plan": str(disposed_plan_path(args)),
        "branch_final": str(branch_packet_path(args)),
        "branch_final_review": str(branch_approval_path(args)),
        "overall_packet": str(args.packet_output),
    }
    if binding.get("artifact_outputs") != expected_outputs:
        raise TaskFrontmatterError("Source-1383 signed artifact output paths changed.")
    inventory = binding.get("initial_markdown_inventory")
    if not isinstance(inventory, list) or any(not isinstance(entry, dict) for entry in inventory):
        raise TaskFrontmatterError("Source-1383 initial Markdown inventory is malformed.")
    by_task = {str(entry.get("task", "")): cast(dict[str, object], entry) for entry in inventory}
    if len(by_task) != len(inventory) or set(by_task) != {shutdown.relative_task_ref(args.root, path) for path in markdown}:
        raise TaskFrontmatterError("Source-1383 Markdown membership changed after review.")
    allowlist = set(cast(list[str], binding.get("mutation_allowlist", [])))
    for path in markdown:
        task_ref = shutdown.relative_task_ref(args.root, path)
        if not fresh and task_ref in allowlist:
            continue
        state, payload = shutdown.task_snapshot(path)
        if shutdown.snapshot_manifest_entry(args.root, path, state, payload) != by_task[task_ref]:
            raise TaskFrontmatterError(f"unreviewed task changed after Source-1383 binding: {task_ref}")
    validate_bound_source1376_chain(args, binding)
    if validate_authority(args) != binding.get("authority") or helper_identity() != binding.get("implementation"):
        raise TaskFrontmatterError("Source-1383 authority or helper identity changed.")
    if private_handoff_custody(args) != binding.get("private_branch_handoff"):
        raise TaskFrontmatterError("Source-1383 private branch handoff changed.")
    plan_anchor = binding.get("temporary_manager_plan")
    if not isinstance(plan_anchor, dict):
        raise TaskFrontmatterError("Source-1383 temporary manager plan binding is malformed.")
    _ = validate_plan_transition(args, plan_anchor, fresh=fresh)
    timer = timer_custody()
    if timer != binding.get("timer"):
        raise TaskFrontmatterError("Source-1347 disabled timer custody changed.")
    hamh = unique_target_record(args, markdown, HUMAN_TARGET)
    vl_root = unique_target_record(args, markdown, VL_ROOT_TARGET)
    if hamh != binding.get("protected_hamh") or vl_root != binding.get("protected_vl_root"):
        raise TaskFrontmatterError("protected hamh:1 or vlcontext_recovery:0 custody changed.")
    if protected_human_manifest(args, markdown) != binding.get("protected_human_inventory"):
        raise TaskFrontmatterError("protected human-owned task inventory changed.")
    external = binding.get("protected_source1376_external_survivors")
    if not isinstance(external, list) or any(not isinstance(value, dict) for value in external):
        raise TaskFrontmatterError("protected Source-1376 external-survivor custody is malformed.")
    if [task_record(args, str(cast(dict[str, object], value)["task"])) for value in external] != external:
        raise TaskFrontmatterError("protected Source-1376 external-survivor custody changed.")


def branch_final_body(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    markdown: tuple[Path, ...],
) -> dict[str, object]:
    stage, stage_digest, stage_approval_payload = load_reviewed_artifact(
        binding,
        binding_digest,
        stage_one_path(args),
        stage_one_approval_path(args),
        STAGE_ONE_SCHEMA,
        STAGE_ONE_REVIEW_SCOPE,
    )
    disposal_loaded = shutdown.read_private_json(plan_disposal_receipt_path(args), required=True)
    source_close = shutdown.read_private_json(close_receipt_path(args, ROLE_BY_NAME["source_worker"]), required=True)
    manager_close = shutdown.read_private_json(close_receipt_path(args, ROLE_BY_NAME["private_manager"]), required=True)
    transfer = shutdown.read_private_json(transfer_receipt_path(args), required=True)
    assert disposal_loaded is not None and source_close is not None and manager_close is not None and transfer is not None
    if stage.get("private_branch_handoff") != binding.get("private_branch_handoff") or stage.get("transfer_receipt") != transfer[0] or stage.get("child_close_receipt") != source_close[0]:
        raise TaskFrontmatterError("Source-1383 reviewed stage-one custody changed.")
    _manager_before, _manager_after = validate_plan_disposal_receipt(
        args,
        binding,
        binding_digest,
        approval_payload,
        stage_digest,
        stage_approval_payload,
        disposal_loaded[0],
    )
    final_roles: dict[str, object] = {}
    for role in ROLES[:2]:
        loaded = source_close if role.name == "source_worker" else manager_close
        task_after, _todo_after = validate_close_receipt(
            args,
            binding,
            binding_digest,
            approval_payload,
            role,
            loaded[0],
        )
        if shutdown.task_bytes(source_path(args, role.task_ref)) != task_after.encode():
            raise TaskFrontmatterError(f"Source-1383 {role.name} changed before final branch review.")
        record = task_record(args, role.task_ref)
        if record["status"] != "done" or record["pending_items"] != [] or record["todo_sections"] != ["previous"]:
            raise TaskFrontmatterError(f"Source-1383 {role.name} is not terminal before final branch review.")
        final_roles[role.name] = record
    retained_plan = retained_plan_custody(args, cast(dict[str, object], binding["temporary_manager_plan"]))
    if retained_plan != disposal_loaded[0].get("retained_plan"):
        raise TaskFrontmatterError("Source-1383 retained temporary-plan custody changed before final branch review.")
    if shutdown.exact_pane_id(SOURCE_TARGET) or shutdown.exact_pane_id(MANAGER_TARGET):
        raise TaskFrontmatterError("Source-1383 private VL child or manager remains live before final branch review.")
    return {
        "schema": BRANCH_PACKET_SCHEMA,
        "prepared_binding_sha256": binding_digest,
        "initial_review_approval_sha256": sha256(approval_payload),
        "authority": binding["authority"],
        "private_branch_handoff": binding["private_branch_handoff"],
        "stage_one": stage,
        "stage_one_sha256": stage_digest,
        "stage_one_review_sha256": sha256(stage_approval_payload),
        "transfer_receipt": transfer[0],
        "source_close_receipt": source_close[0],
        "plan_disposal_receipt": disposal_loaded[0],
        "manager_close_receipt": manager_close[0],
        "final_roles": final_roles,
        "destination": task_record(args, DESTINATION_REF),
        "protected_hamh": unique_target_record(args, markdown, HUMAN_TARGET),
        "protected_vl_root": unique_target_record(args, markdown, VL_ROOT_TARGET),
        "private_vl_targets_absent": [SOURCE_TARGET, MANAGER_TARGET],
        "temporary_plan_disposition": retained_plan,
        "finalizer": {"task": DESTINATION_REF, "target": DESTINATION_TARGET},
    }


def packet_body(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    markdown: tuple[Path, ...],
) -> dict[str, object]:
    transfer_loaded = shutdown.read_private_json(transfer_receipt_path(args), required=True)
    plan_disposal_loaded = shutdown.read_private_json(plan_disposal_receipt_path(args), required=True)
    assert transfer_loaded is not None and plan_disposal_loaded is not None
    _source_transfer_after, destination_after = validate_transfer_receipt(
        args,
        binding,
        binding_digest,
        approval_payload,
        transfer_loaded[0],
    )
    branch, branch_digest, branch_approval_payload = load_reviewed_artifact(
        binding,
        binding_digest,
        branch_packet_path(args),
        branch_approval_path(args),
        BRANCH_PACKET_SCHEMA,
        BRANCH_REVIEW_SCOPE,
    )
    close_receipts: list[dict[str, object]] = []
    final_roles: dict[str, object] = {}
    for role in CLOSE_ROLES:
        loaded = shutdown.read_private_json(close_receipt_path(args, role), required=True)
        assert loaded is not None
        task_after, _todo_after = validate_close_receipt(args, binding, binding_digest, approval_payload, role, loaded[0])
        if shutdown.task_bytes(source_path(args, role.task_ref)) != task_after.encode():
            raise TaskFrontmatterError(f"Source-1383 {role.name} final task bytes changed.")
        record = task_record(args, role.task_ref)
        if record["status"] != "done" or record["pending_items"] != [] or record["todo_sections"] != ["previous"]:
            raise TaskFrontmatterError(f"Source-1383 {role.name} is not terminal and queue-empty.")
        close_receipts.append(loaded[0])
        final_roles[role.name] = record
    root_initial = dict(role_record(binding, ROLE_BY_NAME["amh_root"]))
    root_pane = str(root_initial.pop("pane_id", ""))
    root_final = task_record(args, AMH_ROOT_REF)
    if root_final != root_initial or not root_pane or shutdown.exact_pane_id(AMH_ROOT_TARGET) != root_pane:
        raise TaskFrontmatterError("Source-1383 AMH root changed despite its unresolved protected hamh:1 dependency.")
    root_final["pane_id"] = root_pane
    destination = source_path(args, DESTINATION_REF)
    if shutdown.task_bytes(destination) != destination_after.encode():
        raise TaskFrontmatterError("Source-1383 destination changed after transfer.")
    parsed, malformed = active_inventory(args, markdown)
    if any(shutdown.raw_target_claims(text, DESTINATION_TARGET) for text in malformed.values()):
        raise TaskFrontmatterError("a malformed task claims the final Source-1383 escrow target.")
    if tuple(path for path, metadata in parsed.items() if metadata.runat == DESTINATION_TARGET) != (destination,):
        raise TaskFrontmatterError("final Source-1383 escrow ownership is not singular.")
    for item in SOURCE_ITEMS:
        owners = Counter(path for path, metadata in parsed.items() for candidate in metadata.pending_task_items if candidate == item)
        if owners != Counter({destination: 1}):
            raise TaskFrontmatterError(f"final Source-1383 item ownership is not singular: {item}")
    if shutdown.exact_pane_id(HUMAN_TARGET) != str(cast(dict[str, object], binding["protected_hamh"])["pane_id"]):
        raise TaskFrontmatterError("protected hamh:1 pane changed.")
    if shutdown.exact_pane_id(VL_ROOT_TARGET) != str(cast(dict[str, object], binding["protected_vl_root"])["pane_id"]):
        raise TaskFrontmatterError("protected VL root pane changed.")
    recovery = [
        transfer_journal_path(args),
        plan_disposal_journal_path(args),
        *(close_journal_path(args, role) for role in ROLES),
    ]
    if any(shutdown.path_entry_exists(path) for path in recovery):
        raise TaskFrontmatterError("Source-1383 recovery state remains before packet publication.")
    return {
        "schema": PACKET_SCHEMA,
        "authority": binding["authority"],
        "prepared_binding": file_anchor(args.prepared_binding, frozenset({0o444}), "Source-1383 prepared binding"),
        "review_approval": file_anchor(args.review_approval, frozenset({0o400}), "Source-1383 review approval"),
        "source1376_chain": binding["source1376_chain"],
        "private_branch_binding_identity": {
            "path": str(args.prepared_binding),
            "sha256": binding_digest,
            "review_approval_sha256": sha256(approval_payload),
        },
        "transfer_receipt": transfer_loaded[0],
        "reviewed_private_branch": branch,
        "reviewed_private_branch_sha256": branch_digest,
        "reviewed_private_branch_approval_sha256": sha256(branch_approval_payload),
        "plan_disposal_receipt": plan_disposal_loaded[0],
        "retained_temporary_plan": retained_plan_custody(args, cast(dict[str, object], binding["temporary_manager_plan"])),
        "closure_receipts": close_receipts,
        "final_roles": final_roles,
        "preserved_amh_root": root_final,
        "destination": task_record(args, DESTINATION_REF),
        "protected_hamh": unique_target_record(args, markdown, HUMAN_TARGET),
        "protected_vl_root": unique_target_record(args, markdown, VL_ROOT_TARGET),
        "protected_source1376_external_survivors": binding["protected_source1376_external_survivors"],
        "protected_human_inventory": protected_human_manifest(args, markdown),
        "initial_active_vl_inventory": binding["active_vl_inventory"],
        "timer": timer_custody(),
        "recovery_records_absent": [str(path) for path in recovery],
        "source1352": "preserved through the immutable Source-1376 packet; no resend",
        "mail": "no mailbox access and no Human contact",
        "production": "untouched",
        "pcodx": "unused",
        "process_feedback": (
            "The exact VL branch needed a dedicated signed post-Source-1376 custody chain because inserting unrelated items into the "
            "immutable Source-1376 receipt sequence would invalidate its destination preimages. The private branch handoff is therefore "
            "bound in the earlier root-wide snapshot and this supplemental packet. " + RECEIPT_DIRECTORY_MODE_CONTRACT
        ),
        "completion_claim": "exact named private-VL branch subtransaction only; AMH root and every other VL record remain outside the completion claim",
    }


def build_packet_locked(
    args: Args,
    binding: dict[str, object],
    binding_digest: str,
    approval_payload: bytes,
    markdown: tuple[Path, ...],
) -> None:
    body = packet_body(args, binding, binding_digest, approval_payload, markdown)
    if shutdown.path_entry_exists(args.packet_output):
        existing, _payload = shutdown.read_immutable_json(args.packet_output)
        candidate = dict(existing)
        created_at = candidate.pop("created_at", None)
        if not isinstance(created_at, str) or candidate != body:
            raise TaskFrontmatterError("existing Source-1383 custody packet differs from current evidence.")
        return
    _ = write_immutable(
        args.packet_output,
        {**body, "created_at": datetime.now().astimezone().isoformat()},
        "Source-1383 custody packet",
    )


def lock_paths(args: Args, markdown: tuple[Path, ...]) -> tuple[Path, ...]:
    values = {
        *markdown,
        args.root / "TODO.md",
        args.authority,
        args.marker_binding,
        args.marker_approval,
        args.source1376_packet,
        args.source1376_envelope,
        args.prepared_binding,
        args.review_approval,
        args.receipt_dir,
        args.packet_output,
        args.private_handoff,
        PRIVATE_REPOSITORY,
        PRIVATE_REPOSITORY / ".git/index.lock",
        TEMPORARY_PLAN,
        transfer_journal_path(args),
        transfer_receipt_path(args),
        stage_one_path(args),
        stage_one_approval_path(args),
        plan_disposal_journal_path(args),
        plan_disposal_receipt_path(args),
        disposed_plan_path(args),
        branch_packet_path(args),
        branch_approval_path(args),
        Path(__file__).resolve(),
        *(args.private_handoff / name for name in PRIVATE_HANDOFF_FILES),
        *TIMER_FILES,
        *(close_journal_path(args, role) for role in ROLES),
        *(close_receipt_path(args, role) for role in ROLES),
    }
    return tuple(sorted(path.resolve() for path in values))


def validate_fresh_outputs(args: Args) -> None:
    paths = (
        args.prepared_binding,
        args.review_approval,
        args.packet_output,
        PRIVATE_REPOSITORY / ".git/index.lock",
        transfer_journal_path(args),
        transfer_receipt_path(args),
        stage_one_path(args),
        stage_one_approval_path(args),
        plan_disposal_journal_path(args),
        plan_disposal_receipt_path(args),
        disposed_plan_path(args),
        branch_packet_path(args),
        branch_approval_path(args),
        *(close_journal_path(args, role) for role in ROLES),
        *(close_receipt_path(args, role) for role in ROLES),
    )
    if any(shutdown.path_entry_exists(path) for path in paths):
        raise TaskFrontmatterError("fresh Source-1383 execution requires unused binding, receipt, journal, and packet paths.")


def run_locked(args: Args, normalized: bool) -> None:
    marker_binding, _marker_approval, packet = validate_source1376_chain(args)
    markdown = shutdown.markdown_paths(args.root)
    if args.reviewed_handoff:
        validate_fresh_outputs(args)
        if receipt_directory_anchor(args, normalized)["initial_entries"] != []:
            raise TaskFrontmatterError("fresh Source-1383 receipt directory is not empty.")
        records = validate_initial_roles(args, marker_binding, packet)
        for record in records.values():
            target = str(record["target"])
            pane_id = shutdown.exact_pane_id(target)
            if target in {SOURCE_TARGET, MANAGER_TARGET, AMH_ROOT_TARGET} and not pane_id:
                raise TaskFrontmatterError(f"Source-1383 reviewed close target is absent: {target}")
            record["pane_id"] = pane_id
        binding = build_binding(args, markdown, marker_binding, packet, records, normalized)
        binding_payload = write_immutable(args.prepared_binding, binding, "Source-1383 prepared binding")
        binding_digest = sha256(binding_payload)
        _approval, approval_payload = wait_for_review_approval(args, binding, binding_digest)
        validate_binding_unmutated(args, binding, markdown, fresh=True)
    else:
        binding, binding_digest, approval_payload = load_binding(args)
        validate_binding_unmutated(args, binding, markdown, fresh=False)
    _ = commit_transfer_locked(args, binding, binding_digest, approval_payload, markdown)
    _ = close_role_locked(args, binding, binding_digest, approval_payload, ROLE_BY_NAME["source_worker"], markdown)
    if shutdown.path_entry_exists(stage_one_approval_path(args)):
        _stage, stage_digest, stage_approval_payload = load_reviewed_artifact(
            binding,
            binding_digest,
            stage_one_path(args),
            stage_one_approval_path(args),
            STAGE_ONE_SCHEMA,
            STAGE_ONE_REVIEW_SCOPE,
        )
    else:
        stage_body = stage_one_body(args, binding, binding_digest, approval_payload, markdown)
        _stage, stage_digest, stage_approval_payload = reviewed_artifact(
            args,
            binding,
            binding_digest,
            stage_one_path(args),
            stage_one_approval_path(args),
            STAGE_ONE_SCHEMA,
            STAGE_ONE_REVIEW_SCOPE,
            stage_body,
        )
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    _ = dispose_plan_and_record_parent_locked(
        args,
        binding,
        binding_digest,
        approval_payload,
        stage_digest,
        stage_approval_payload,
        markdown,
    )
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    _ = close_role_locked(args, binding, binding_digest, approval_payload, ROLE_BY_NAME["private_manager"], markdown)
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    branch_body = branch_final_body(args, binding, binding_digest, approval_payload, markdown)
    _branch, _branch_digest, _branch_approval = reviewed_artifact(
        args,
        binding,
        binding_digest,
        branch_packet_path(args),
        branch_approval_path(args),
        BRANCH_PACKET_SCHEMA,
        BRANCH_REVIEW_SCOPE,
        branch_body,
    )
    validate_binding_unmutated(args, binding, markdown, fresh=False)
    build_packet_locked(args, binding, binding_digest, approval_payload, markdown)


def run(args: Args) -> int:
    try:
        if threading.current_thread() is not threading.main_thread() or threading.active_count() != 1:
            raise TaskFrontmatterError("Source-1383 execution requires one single-threaded main process.")
        _receipt_dir, normalized = ensure_private_dir(args.receipt_dir)
        targets = sorted({DESTINATION_TARGET, SOURCE_TARGET, MANAGER_TARGET, AMH_ROOT_TARGET})
        with shutdown.root_membership_lock(args.root):
            with ExitStack() as target_locks:
                for target in targets:
                    target_locks.enter_context(shutdown.task_target_lock(args.root, target))
                markdown = shutdown.markdown_paths(args.root)
                with ExitStack() as locks:
                    for path in lock_paths(args, markdown):
                        locks.enter_context(shutdown.task_file_lock(path))
                    if shutdown.markdown_paths(args.root) != markdown:
                        raise TaskFrontmatterError("Source-1383 Markdown membership changed during lock acquisition.")
                    run_locked(args, normalized)
        print(f"committed Source-1383 exact VL transfer, private child-parent closures, and custody packet: {args.packet_output}", flush=True)
        return 0
    except (OSError, TaskFrontmatterError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"omo_source1383_vl_shutdown.py: {exc}", file=sys.stderr)
        return 2


def parse_args(argv: list[str]) -> Args:
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument("--root", type=Path, required=True)
    _ = parser.add_argument("--authority", type=Path, required=True)
    _ = parser.add_argument("--private-handoff", type=Path, required=True)
    _ = parser.add_argument("--private-handoff-manifest-sha256", required=True)
    _ = parser.add_argument("--marker-binding", type=Path, required=True)
    _ = parser.add_argument("--marker-binding-sha256", required=True)
    _ = parser.add_argument("--marker-approval", type=Path, required=True)
    _ = parser.add_argument("--marker-approval-sha256", required=True)
    _ = parser.add_argument("--source1376-packet", type=Path, required=True)
    _ = parser.add_argument("--source1376-packet-sha256", required=True)
    _ = parser.add_argument("--source1376-envelope", type=Path, required=True)
    _ = parser.add_argument("--source1376-envelope-sha256", required=True)
    _ = parser.add_argument("--prepared-binding", type=Path, required=True)
    _ = parser.add_argument("--prepared-binding-sha256", default="")
    _ = parser.add_argument("--review-approval-output", type=Path, required=True)
    _ = parser.add_argument("--reviewed-handoff", action="store_true")
    _ = parser.add_argument("--receipt-dir", type=Path, required=True)
    _ = parser.add_argument("--packet-output", type=Path, required=True)
    parsed = parser.parse_args(argv)
    path_names = (
        "root",
        "authority",
        "private_handoff",
        "marker_binding",
        "marker_approval",
        "source1376_packet",
        "source1376_envelope",
        "prepared_binding",
        "review_approval_output",
        "receipt_dir",
        "packet_output",
    )
    resolved = {name: cast(Path, getattr(parsed, name)).resolve() for name in path_names}
    root = resolved["root"]
    outputs = {
        resolved["prepared_binding"],
        resolved["review_approval_output"],
        resolved["receipt_dir"],
        resolved["packet_output"],
    }
    receipt_dir = resolved["receipt_dir"]
    inputs = {
        resolved["authority"],
        resolved["private_handoff"],
        resolved["marker_binding"],
        resolved["marker_approval"],
        resolved["source1376_packet"],
        resolved["source1376_envelope"],
    }
    digests = (
        parsed.marker_binding_sha256,
        parsed.marker_approval_sha256,
        parsed.source1376_packet_sha256,
        parsed.source1376_envelope_sha256,
        parsed.private_handoff_manifest_sha256,
    )
    if (
        not root.is_dir()
        or resolved["authority"] != (root / AUTHORITY_REF).resolve()
        or resolved["private_handoff"] != PRIVATE_HANDOFF.resolve()
        or str(parsed.private_handoff_manifest_sha256) != PRIVATE_HANDOFF_MANIFEST_SHA256
        or len(outputs) != 4
        or any(receipt_dir == path or receipt_dir in path.parents for path in outputs if path != receipt_dir)
        or bool(outputs & inputs)
        or any(path == root or root in path.parents for path in outputs)
        or any(not path.parent.is_dir() for path in outputs)
        or any(shutdown.SHA256_RE.fullmatch(str(digest)) is None for digest in digests)
        or (parsed.prepared_binding_sha256 and shutdown.SHA256_RE.fullmatch(str(parsed.prepared_binding_sha256)) is None)
        or (bool(parsed.reviewed_handoff) is bool(parsed.prepared_binding_sha256))
        or any(path.suffix != ".json" for path in (resolved["prepared_binding"], resolved["review_approval_output"], resolved["packet_output"]))
    ):
        parser.error("Source-1383 requires exact external inputs, four distinct external outputs, valid digests, and exactly one fresh or resume mode")
    return Args(
        root,
        resolved["authority"],
        resolved["private_handoff"],
        str(parsed.private_handoff_manifest_sha256),
        resolved["marker_binding"],
        str(parsed.marker_binding_sha256),
        resolved["marker_approval"],
        str(parsed.marker_approval_sha256),
        resolved["source1376_packet"],
        str(parsed.source1376_packet_sha256),
        resolved["source1376_envelope"],
        str(parsed.source1376_envelope_sha256),
        resolved["prepared_binding"],
        str(parsed.prepared_binding_sha256),
        resolved["review_approval_output"],
        bool(parsed.reviewed_handoff),
        resolved["receipt_dir"],
        resolved["packet_output"],
    )


def main(argv: list[str] | None = None) -> int:
    return run(parse_args(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
