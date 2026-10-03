#!/usr/bin/env python3
"""Email the configured human from the agent Gmail account."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import imaplib
import os
import re
import secrets
import smtplib
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, replace as dataclass_replace
from datetime import datetime
from email import policy
from email.message import EmailMessage, Message
from email.parser import BytesParser
from email.utils import getaddresses, make_msgid
from html import escape
from pathlib import Path

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
ENV_FILE_PATH = Path.home() / ".config" / ".env"
MANAGER_DIR = Path(__file__).resolve().parents[1] / "omo_manager"
if MANAGER_DIR.is_dir():
    sys.path.insert(0, str(MANAGER_DIR))
    sys.path.insert(0, str(MANAGER_DIR.parent))
from omo_email_config import (  # noqa: E402
    GMAIL_IMAP_HOST,
    GUEST_HEES_ADDRESS,
    GUEST_HEES_SESSION,
    AgentMailSettings,
    configured_agent_mail,
    fulfill_guest_hees_reply_obligation,
    guest_hees_mail,
    guest_hees_target,
    open_guest_hees_reply_message_ids,
    open_guest_hees_reply_source,
)
from omo_email_subject import (  # noqa: E402
    MailRouteProfile,
    OMNIGENT_TARGET_RE,
    SubjectInputError,
    canonical_tmux_target,
    current_agent_session_id as env_agent_session_id,
    fresh_manager_subject,
    manager_digest_authorization_path,
    manager_digest_authorization_payload,
    normalized_subject_key,
    prepare_latest_thread_for_tmux_target,
    prepare_subject,
    prepare_subject_and_headers,
    reply_headers_for_subject,
    starts_w_re,
    strip_leading_tmux_tags,
    subject_base,
    worker_lifecycle_report_guard,
)
from omo_guest_images import GuestImageError, ValidatedImage, reply_attachments  # noqa: E402

PWD_FOOTER_RE = re.compile(r"(?:^|\n)(?:>\s*)?PWD: [^\n]+\n?\Z")
UNQUOTED_PWD_FOOTER_RE = re.compile(r"(?:^|\n)PWD: [^\n]+\n?\Z")
TMUX_WINDOW_RE = re.compile(r"[^:\n]+:\d+(?:\.\d+)?\Z")
AGENT_SESSION_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z", re.IGNORECASE
)
LEGACY_PRODUCER_TARGET = r"(?:[A-Za-z][A-Za-z0-9_-]*:\d+(?:\.\d+)?|omnigent://[A-Za-z0-9._-]+|og:[A-Za-z0-9_.-]+(?:\.md)?)"
PRODUCER_TARGET = rf"(?:{LEGACY_PRODUCER_TARGET}|[A-Za-z0-9_-]+(?:\.md)?)"
TMUX_SUBJECT_TAG_RE = re.compile(
    rf"^\s*(?:\[{PRODUCER_TARGET}\]|{LEGACY_PRODUCER_TARGET})(?:\s+|$)"
)
BRACKETED_TMUX_TAG_RE = re.compile(rf"\[{PRODUCER_TARGET}\]")
MANAGER_HUMAN_SUBJECT_RE = re.compile(
    rf"^(?:Re:\s*)?\[{PRODUCER_TARGET}\](?:\s+|$)", re.IGNORECASE
)
MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)(?:\s+#+\s*)?$")
UNORDERED_LIST_RE = re.compile(r"^\s{0,3}[-*+]\s+(.+)$")
ORDERED_LIST_RE = re.compile(r"^\s{0,3}\d+[.)]\s+(.+)$")
BLOCKQUOTE_RE = re.compile(r"^\s{0,3}>\s?(.*)$")
FENCE_RE = re.compile(r"^\s{0,3}(```|~~~)")
HR_RE = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
SOURCE2048_RECOVERY_KEY = (
    "803ba79e684265b9d33fc98159bc0c94366cd93206916a36c5ae5825771dda2e"
)
SOURCE2048_RECOVERY_OWNER = "DeGenTWeb_writeup:0"
SOURCE2048_RECOVERY_THREAD_TARGET = "dw:15"
SOURCE2048_RECOVERY_TASK = "paper_finish.md"
SOURCE2048_RECOVERY_SUBJECT_SHA256 = (
    "d7f322d6687485a7ee16c7fbccb2ac395b87fb39d9e11c0f1959a2702c6f16f0"
)
SOURCE2048_RECOVERY_BODY_SHA256 = (
    "8a49c9552a32908a4f3f36008972f1173877de6e15bfb46bc1ec7292c5f1a453"
)
SOURCE2048_RECOVERY_SENT_SUBJECT_SHA256 = (
    "b2439c1be93a90abff001abd6a6c39bfaddb49354dfd1722f48301ee549f1aa8"
)


@dataclass(frozen=True)
class CliArgs:
    title: str | None
    content: str
    dry_run: bool
    add_pwd_footer: bool
    manager_human: bool
    tmux_target: str | None
    supersedes_message_ids: tuple[str, ...]
    guest_hees: bool
    guest_image_references: tuple[str, ...]
    non_completion: bool
    completion_authorization: str
    digest_authorization: str
    pending_notice_key: str
    require_human_recipient: bool
    preserve_source2048_thread: bool
    task_file: str = ""


class ParsedArgs(argparse.Namespace):
    subject: str | None = None
    legacy_args: list[str]
    subject_file: Path | None = None
    message_file: Path | None = None
    dry_run: bool = False
    no_pwd_footer: bool = False
    manager_human: bool = False
    tmux_target: str | None = None
    sender_tmux_target: str | None = None
    supersedes_message_id: list[str]
    guest_hees: bool = False
    guest_image_reference: list[str]
    non_completion: bool = False
    completion_authorization: str = ""
    digest_authorization: str = ""
    pending_notice_key: str = ""
    require_human_recipient: bool = False
    preserve_source2048_thread: bool = False
    task_file: str = ""


def parse_args(argv: list[str]) -> CliArgs:
    parser = argparse.ArgumentParser(
        usage="email_me.py [--dry-run] [--subject TEXT | --subject-file FILE] [--message-file FILE]",
        description=(
            "Email the human with manager-safe subject handling. The body accepts Markdown input, but plain text is preferred. "
            "Reads the email body from standard input by default; "
            "use --message-file for a saved body. Do not pass body text as a shell argument. "
            "After sending to a thread with earlier unread mail from this agent run, consolidate those emails: "
            "run omo_manager_mail_compress.py agent-unread; send one replacement with "
            "--supersedes-message-id MESSAGE_ID repeated for each replaced message, then "
            "consult omo_manager_mail_compress.py agent-trash-replaced --help, then invoke agent-trash-replaced with the exact inputs and --yes to remove the older unread copies. "
            "The post-send check lists only this thread's unread messages from the same agent session when the mailbox is available. It never removes mail automatically."
        ),
    )
    _ = parser.add_argument("legacy_args", nargs="*", help=argparse.SUPPRESS)
    _ = parser.add_argument("--subject", help="Email subject/title.")
    _ = parser.add_argument(
        "--task-file", help="Exact active task filename; no Codex session ID required."
    )
    _ = parser.add_argument(
        "--subject-file",
        type=Path,
        help="Read the email subject from this one-line file instead of an argument.",
    )
    _ = parser.add_argument(
        "--message-file",
        type=Path,
        help="Read the email body from this file instead of stdin.",
    )
    _ = parser.add_argument(
        "--dry-run", action="store_true", help="Validate without sending."
    )
    _ = parser.add_argument(
        "--no-pwd-footer",
        action="store_true",
        help="Send the body exactly as provided, without appending a PWD footer. Agents must not use this option unless explicitly told to.",
    )
    _ = parser.add_argument(
        "--tmux-target",
        help="Normally omit: the helper infers producer identity from an authenticated OmniGent runtime, then the exact current pane and launch environment. Override only to preserve a different verified producer identity; never pass a task owner or delivery target.",
    )
    _ = parser.add_argument(
        "--sender-tmux-target",
        dest="sender_tmux_target",
        help="Alias for --tmux-target; use only when forwarding or compressing mail while preserving a different verified producer identity.",
    )
    _ = parser.add_argument(
        "--supersedes-message-id",
        action="append",
        default=[],
        help="Exact Message-ID from agent-unread that this replacement supersedes; repeat for multiple messages.",
    )
    _ = parser.add_argument(
        "--manager-human", action="store_true", help=argparse.SUPPRESS
    )
    classification = parser.add_mutually_exclusive_group()
    _ = classification.add_argument(
        "--non-completion", action="store_true", help=argparse.SUPPRESS
    )
    _ = classification.add_argument(
        "--completion-authorization", default="", help=argparse.SUPPRESS
    )
    _ = classification.add_argument(
        "--digest-authorization", default="", help=argparse.SUPPRESS
    )
    _ = parser.add_argument("--pending-notice-key", default="", help=argparse.SUPPRESS)
    _ = parser.add_argument(
        "--preserve-source2048-thread", action="store_true", help=argparse.SUPPRESS
    )
    _ = parser.add_argument(
        "--require-human-recipient",
        action="store_true",
        help="Refuse delivery unless separate agent and human mailboxes are configured.",
    )
    _ = parser.add_argument("--guest-hees", action="store_true", help=argparse.SUPPRESS)
    _ = parser.add_argument(
        "--guest-image-reference", action="append", default=[], help=argparse.SUPPRESS
    )
    parsed = parser.parse_args(argv, namespace=ParsedArgs())
    if parsed.legacy_args:
        parser.error(
            "pass email subject with --subject or --subject-file; pass email body by standard input or --message-file."
        )
    if parsed.subject is not None and parsed.subject_file is not None:
        parser.error("pass email subject with --subject or --subject-file, not both.")
    if parsed.subject is not None and not parsed.subject.strip():
        parser.error(
            "subject must not be empty; omit --subject to continue the latest verified thread."
        )
    if parsed.subject_file is not None:
        try:
            raw_title = parsed.subject_file.read_text(encoding="utf-8")
        except OSError as exc:
            parser.error(f"subject file not readable: {exc}")
        title_lines = raw_title.splitlines()
        if len(title_lines) != 1:
            parser.error("subject file must contain exactly one text line.")
        title = title_lines[0]
        if not title.strip():
            parser.error("subject file must not be empty.")
        if "\r" in title or "\0" in title:
            parser.error("subject file must contain exactly one text line.")
    else:
        title = parsed.subject
    if parsed.message_file is not None:
        try:
            content = parsed.message_file.read_text(encoding="utf-8")
        except OSError as exc:
            parser.error(f"message file not readable: {exc}")
    else:
        content = sys.stdin.read()
    for ch in title or "":
        codepoint = ord(ch)
        if codepoint < 32 or codepoint == 127:
            parser.error("`title` must not contain control characters.")
    if parsed.manager_human and not content.strip():
        parser.error("email body must not be empty.")
    if (
        parsed.tmux_target is not None
        and parsed.sender_tmux_target is not None
        and parsed.tmux_target != parsed.sender_tmux_target
    ):
        parser.error("pass --tmux-target or --sender-tmux-target, not both.")
    tmux_target = parsed.tmux_target or parsed.sender_tmux_target
    if tmux_target is not None and not valid_tmux_target(tmux_target):
        parser.error(
            "--tmux-target must have shape session:window, session:window.pane, or omnigent://SESSION_ID, for example wl:4."
        )
    guest_hees = parsed.guest_hees or (
        parsed.manager_human and guest_hees_tmux_target(tmux_target)
    )
    if guest_hees and not parsed.manager_human:
        parser.error("--guest-hees requires --manager-human.")
    if guest_hees and not guest_hees_tmux_target(tmux_target):
        parser.error("--guest-hees requires a --tmux-target in the guest_hees session.")
    if (
        parsed.non_completion
        or parsed.completion_authorization
        or parsed.digest_authorization
    ) and not parsed.manager_human:
        parser.error("mail classification options require --manager-human.")
    if (
        parsed.completion_authorization
        and re.fullmatch(r"[0-9a-f]{64}", parsed.completion_authorization) is None
    ):
        parser.error("--completion-authorization must be a lowercase SHA-256 digest.")
    if parsed.preserve_source2048_thread and not parsed.completion_authorization:
        parser.error(
            "--preserve-source2048-thread requires --completion-authorization."
        )
    if (
        parsed.digest_authorization
        and re.fullmatch(r"[0-9a-f]{64}", parsed.digest_authorization) is None
    ):
        parser.error("--digest-authorization must be a lowercase SHA-256 digest.")
    if (
        parsed.pending_notice_key
        and re.fullmatch(r"[0-9a-f]{64}", parsed.pending_notice_key) is None
    ):
        parser.error("--pending-notice-key must be a lowercase SHA-256 digest.")
    if parsed.pending_notice_key and (
        not parsed.manager_human or not parsed.non_completion
    ):
        parser.error("--pending-notice-key requires --manager-human --non-completion.")
    if parsed.pending_notice_key and title is not None:
        parser.error(
            "--pending-notice-key must reuse the latest verified thread; omit --subject and --subject-file."
        )
    pending_notice_lines = content.splitlines()
    if parsed.pending_notice_key and not (
        content.endswith("\n")
        and not content.endswith("\n\n")
        and pending_notice_lines
        and pending_notice_lines[0] == "pending item created:"
        and len(pending_notice_lines) > 1
        and all(
            line.startswith("- ") and len(line) > 2 for line in pending_notice_lines[1:]
        )
    ):
        parser.error(
            "--pending-notice-key requires an exact pending-item creation body."
        )
    if any(
        re.fullmatch(r"<[^<>\s]+>", value) is None
        for value in parsed.supersedes_message_id
    ):
        parser.error(
            "--supersedes-message-id must be an exact RFC Message-ID enclosed in angle brackets."
        )
    if len(set(parsed.supersedes_message_id)) != len(parsed.supersedes_message_id):
        parser.error("--supersedes-message-id values must be unique.")
    return CliArgs(
        title=title,
        content=content,
        dry_run=parsed.dry_run,
        add_pwd_footer=not parsed.no_pwd_footer,
        manager_human=parsed.manager_human,
        tmux_target=tmux_target,
        supersedes_message_ids=tuple(parsed.supersedes_message_id),
        guest_hees=guest_hees,
        guest_image_references=tuple(parsed.guest_image_reference),
        non_completion=parsed.non_completion,
        completion_authorization=parsed.completion_authorization,
        digest_authorization=parsed.digest_authorization,
        pending_notice_key=parsed.pending_notice_key,
        require_human_recipient=parsed.require_human_recipient,
        preserve_source2048_thread=parsed.preserve_source2048_thread,
        task_file=parsed.task_file,
    )


def normalize_subject(title: str, tmux_target: str = "") -> str:
    tmux_target = canonical_email_tmux_target(tmux_target)
    if prepare_subject is not None:
        try:
            return prepare_subject(title, tmux_target)
        except SubjectInputError as exc:
            raise ValueError(str(exc)) from exc
    stripped = title.strip()
    lowered = stripped.lower()
    normalized_placeholder = re.sub(r"\W+", "", stripped).casefold()
    if normalized_placeholder == "subject":
        raise ValueError("subject must be a real subject, not the placeholder SUBJECT")
    if re.match(r"^(?:re:\s*)*\[omo\]\s*", lowered):
        raise ValueError("agent email subject must not use deprecated [omo]")
    base = stripped
    reply = False
    while True:
        before = base
        if re.match(r"^\s*re:\s*", base, flags=re.IGNORECASE):
            reply = True
            base = re.sub(r"^\s*re:\s*", "", base, count=1, flags=re.IGNORECASE).strip()
        base = re.sub(
            r"^\s*(?:\[a\]|\[omo_manager\]|\[omo_manager_recover\])\s*",
            "",
            base,
            count=1,
            flags=re.IGNORECASE,
        ).strip()
        base = clean_subject_tmux_tags(base)
        if base == before:
            break
    if re.sub(r"\W+", "", base).casefold() == "subject":
        raise ValueError("subject must be a real subject, not the placeholder SUBJECT")
    clean_target = tmux_target.strip()
    base = clean_subject_tmux_tags(base)
    bracketed_target = f"[{clean_target}]"
    if (
        clean_target
        and valid_tmux_target(clean_target)
        and not base.startswith(f"{bracketed_target} ")
    ):
        base = f"{bracketed_target} {base}"
    if lowered.startswith("re:"):
        return f"Re: {base}"
    if reply:
        return f"Re: {base}"
    return base


def current_pwd() -> str:
    pwd = os.environ.get("PWD", "")
    cwd = Path.cwd()
    if pwd:
        try:
            if Path(pwd).resolve() == cwd.resolve():
                return pwd
        except OSError:
            pass
    return str(cwd)


def current_tmux_window() -> str | None:
    pane_id = os.environ.get("TMUX_PANE", "").strip()
    if not pane_id:
        ancestors = process_ancestor_pids(os.getpid())
        try:
            result = subprocess.run(
                [
                    "tmux",
                    "list-panes",
                    "-a",
                    "-F",
                    "#{pane_pid}\t#{session_name}:#{window_index}.#{pane_index}",
                ],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode != 0:
            return None
        matches = {
            target
            for line in result.stdout.splitlines()
            if (parts := line.split("\t", 1)) and len(parts) == 2
            for pid, target in [parts]
            if pid.isdigit()
            and int(pid) in ancestors
            and TMUX_WINDOW_RE.fullmatch(target)
        }
        return next(iter(matches)) if len(matches) == 1 else None
    command = ["tmux", "display-message", "-p", "-t", pane_id, "#S:#I.#P"]
    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    target = result.stdout.strip()
    if not TMUX_WINDOW_RE.fullmatch(target):
        return None
    return target


def valid_tmux_target(target: str) -> bool:
    return bool(
        TMUX_WINDOW_RE.fullmatch(target) or OMNIGENT_TARGET_RE.fullmatch(target)
    )


# 🧑 "The dedicated guest manager and its agents for hees ... send emails back to `guest@example.invalid`"
def guest_hees_tmux_target(target: str | None) -> bool:
    """Return whether `target` belongs to the dedicated guest session."""
    if target is None:
        return False
    canonical = canonical_email_tmux_target(target)
    return (
        guest_hees_target(canonical)
        and canonical.partition(":")[0] == GUEST_HEES_SESSION
    )


def substantive_guest_reply(content: str) -> bool:
    """Reject blank and canonical lifecycle-only guest mail."""
    lines = [
        line.strip()
        for line in markdown_links_to_plain(content).splitlines()
        if line.strip()
    ]
    if not lines:
        return False
    labels = ("Task:", "Outcome:", "Items:", "Evidence:", "Completion record:")
    lifecycle_shape = any(line.startswith("Task:") for line in lines) and any(
        line.startswith("Outcome:") for line in lines
    )
    if lifecycle_shape and all(
        line.startswith(labels) or line.startswith(("- ", "* ")) for line in lines
    ):
        return False
    normalized = " ".join(lines).casefold().rstrip(".! ")
    return normalized not in {
        "done",
        "task done",
        "completed",
        "task completed",
        "pending item removed",
    }


def verified_guest_reply_headers(reply_headers: dict[str, str]) -> bool:
    """Require one exact reply parent that also appears in References."""
    parent = reply_headers.get("In-Reply-To", "")
    references = reply_headers.get("References", "").split()
    return re.fullmatch(r"<[^<>\s]+>", parent) is not None and parent in references


def sent_plain_text(message: Message) -> str:
    if isinstance(message, EmailMessage):
        body = message.get_body(preferencelist=("plain",))
        return body.get_content() if body is not None else ""
    return ""


def sent_message_matches_guest_reply(
    candidate: Message, expected: EmailMessage, sender: str
) -> bool:
    """Validate exact participants, thread, identity, and substantive Sent content."""
    recipients = [
        address for _name, address in getaddresses(candidate.get_all("To", []))
    ]
    senders = [
        address for _name, address in getaddresses(candidate.get_all("From", []))
    ]
    headers = {
        "In-Reply-To": str(candidate.get("In-Reply-To", "")),
        "References": str(candidate.get("References", "")),
    }
    return (
        senders == [sender]
        and recipients == [GUEST_HEES_ADDRESS]
        and str(candidate.get("Message-ID", "")) == str(expected.get("Message-ID", ""))
        and str(candidate.get("Subject", "")) == str(expected.get("Subject", ""))
        and headers["In-Reply-To"] == str(expected.get("In-Reply-To", ""))
        and headers["References"] == str(expected.get("References", ""))
        and verified_guest_reply_headers(headers)
        and substantive_guest_reply(sent_plain_text(candidate))
        and sent_plain_text(candidate) == sent_plain_text(expected)
    )


@dataclass(frozen=True)
class GuestSentEvidence:
    subject_sha256: str
    body_sha256: str


@dataclass
class GuestReplyClaim:
    fd: int

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


def acquire_guest_reply_claim(state_dir: Path, source: str) -> GuestReplyClaim | None:
    """Acquire and validate one fail-closed process lease for an exact obligation."""
    if not source or any(character in source for character in "\r\n\0"):
        return None
    directory = state_dir / "guest-hees-reply-claims"
    path = directory / f"{hashlib.sha256(source.encode()).hexdigest()}.claim"
    expected = f"version=v1\nsource={source}\n".encode()
    fd = -1
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(8)}")
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
        if not path.exists():
            temporary_fd = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
            try:
                offset = 0
                while offset < len(expected):
                    written = os.write(temporary_fd, expected[offset:])
                    if written <= 0:
                        raise OSError("guest reply claim write failed")
                    offset += written
                os.fsync(temporary_fd)
            finally:
                os.close(temporary_fd)
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
            directory_fd = os.open(
                directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            )
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        metadata = os.fstat(fd)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077
        ):
            raise OSError("unsafe guest reply claim")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.read(fd, len(expected) + 1) != expected:
            raise OSError("invalid guest reply claim")
        return GuestReplyClaim(fd)
    except OSError:
        if fd >= 0:
            os.close(fd)
        return None
    finally:
        temporary.unlink(missing_ok=True)


def guest_reply_attempt_path(state_dir: Path, source: str) -> Path:
    digest = hashlib.sha256(source.encode()).hexdigest()
    return state_dir / "guest-hees-reply-attempts" / f"{digest}.eml"


def store_guest_reply_attempt(
    state_dir: Path, source: str, message: EmailMessage
) -> bool:
    """Persist the exact expected message before SMTP for safe retry reconciliation."""
    path = guest_reply_attempt_path(state_dir, source)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        with tempfile.NamedTemporaryFile(
            "wb", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as handle:
            temporary = Path(handle.name)
            temporary.chmod(0o600)
            _ = handle.write(message.as_bytes(policy=policy.default))
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.replace(temporary, path)
            directory_fd = os.open(
                path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            )
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            temporary.unlink(missing_ok=True)
    except OSError:
        return False
    return (
        load_guest_reply_attempt(
            state_dir, source, str(message["In-Reply-To"]), str(message["From"])
        )
        is not None
    )


def load_guest_reply_attempt(
    state_dir: Path, source: str, inbound_message_id: str, sender: str
) -> EmailMessage | None:
    """Load only an owner-private exact-thread substantive prior attempt."""
    path = guest_reply_attempt_path(state_dir, source)
    try:
        metadata = path.lstat()
        payload = path.read_bytes()
    except OSError:
        return None
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != os.getuid()
        or metadata.st_mode & 0o077
        or len(payload) > 50 * 1024 * 1024
    ):
        return None
    candidate = BytesParser(policy=policy.default).parsebytes(payload)
    if not isinstance(candidate, EmailMessage):
        return None
    if (
        str(candidate.get("In-Reply-To", "")) != inbound_message_id
        or re.fullmatch(r"<[^<>\s]+>", str(candidate.get("Message-ID", ""))) is None
        or not sent_message_matches_guest_reply(candidate, candidate, sender)
    ):
        return None
    return candidate


def verify_guest_reply_in_sent(
    settings: AgentMailSettings, expected: EmailMessage
) -> GuestSentEvidence | None:
    """Find one exact immutable copy in Gmail Sent Mail before reporting success."""
    try:
        timeout_s = max(
            float(os.environ.get("OMO_GUEST_HEES_SENT_VERIFY_TIMEOUT_S", "20")), 0
        )
    except ValueError:
        timeout_s = 20
    deadline_s = time.monotonic() + timeout_s
    while True:
        client: imaplib.IMAP4_SSL | None = None
        try:
            client = imaplib.IMAP4_SSL(
                GMAIL_IMAP_HOST, timeout=min(max(timeout_s, 1), 30)
            )
            client.login(settings.agent_address, settings.app_password)
            typ, _data = client.select('"[Gmail]/Sent Mail"', readonly=True)
            if typ != "OK":
                raise imaplib.IMAP4.error("cannot select Sent Mail")
            typ, data = client.uid(
                "search", None, "HEADER", "Message-ID", str(expected["Message-ID"])
            )
            uids = (
                b" ".join(
                    item for item in data or [] if isinstance(item, bytes)
                ).split()
                if typ == "OK"
                else []
            )
            if len(uids) == 1:
                typ, fetched = client.uid(
                    "fetch", uids[0].decode("ascii"), "(BODY.PEEK[])"
                )
                payloads = [
                    item[1]
                    for item in fetched or []
                    if isinstance(item, tuple) and isinstance(item[1], bytes)
                ]
                if typ == "OK" and len(payloads) == 1:
                    candidate = BytesParser(policy=policy.default).parsebytes(
                        payloads[0]
                    )
                    if sent_message_matches_guest_reply(
                        candidate, expected, settings.agent_address
                    ):
                        return GuestSentEvidence(
                            hashlib.sha256(
                                str(candidate["Subject"]).encode()
                            ).hexdigest(),
                            hashlib.sha256(
                                sent_plain_text(candidate).encode()
                            ).hexdigest(),
                        )
        except (OSError, ValueError, imaplib.IMAP4.error):
            pass
        finally:
            if client is not None:
                try:
                    client.logout()
                except (OSError, imaplib.IMAP4.error):
                    pass
        if time.monotonic() >= deadline_s:
            return None
        time.sleep(min(0.5, max(0, deadline_s - time.monotonic())))


def validate_manager_route_identity(
    explicit_target: str | None, selected_target: str
) -> None:
    if explicit_target is None:
        return
    inferred_target = inferred_tmux_target(True)
    if inferred_target is None:
        return
    if OMNIGENT_TARGET_RE.fullmatch(inferred_target) and canonical_email_tmux_target(
        explicit_target
    ) != canonical_email_tmux_target(inferred_target):
        raise ValueError(
            f"explicit tmux target {canonical_email_tmux_target(explicit_target)} conflicts with verified producer route {canonical_email_tmux_target(inferred_target)}"
        )
    if guest_hees_tmux_target(explicit_target) != guest_hees_tmux_target(
        inferred_target
    ):
        raise ValueError(
            f"explicit tmux target {canonical_email_tmux_target(explicit_target)} conflicts with verified producer route {canonical_email_tmux_target(inferred_target)}"
        )
    if guest_hees_tmux_target(selected_target) != guest_hees_tmux_target(
        inferred_target
    ):
        raise ValueError(
            "selected email route conflicts with verified producer identity"
        )


def validate_explicit_omnigent_identity(explicit_target: str | None) -> None:
    """Require an explicit OmniGent route to equal the authenticated runtime."""

    if explicit_target is None:
        return
    inferred_target = omnigent_inferred_target()
    if inferred_target is not None and canonical_email_tmux_target(
        inferred_target
    ) != canonical_email_tmux_target(explicit_target):
        raise ValueError(
            f"explicit tmux target {canonical_email_tmux_target(explicit_target)} conflicts with authenticated OmniGent producer identity"
        )


def canonical_email_tmux_target(target: str) -> str:
    if canonical_tmux_target is not None:
        return canonical_tmux_target(target)
    clean_target = target.strip()
    window_target, dot, pane = clean_target.rpartition(".")
    if dot and pane == "0" and ":" in window_target:
        return window_target
    return clean_target


def env_tmux_target() -> str | None:
    target = os.environ.get("OMO_AGENT_TMUX_TARGET", "").strip()
    if valid_tmux_target(target):
        return canonical_email_tmux_target(target)
    return None


def env_manager_tmux_target() -> str | None:
    target = os.environ.get("OMO_MANAGER_TMUX_TARGET", "").strip()
    if valid_tmux_target(target):
        return canonical_email_tmux_target(target)
    return None


def inferred_tmux_target(manager_human: bool) -> str | None:
    # 🧑 "the tag of these emails are off"
    omnigent_target = omnigent_inferred_target()
    if omnigent_target is not None:
        return omnigent_target
    task_file = os.environ.get("OMO_AGENT_TASK_FILE")
    if task_file:
        from omo_agent_status import DEFAULT_ROOT, read_task_metadata
        from omo_task_context import current_pending_task

        root = (
            Path(os.environ.get("OMO_WORK_LOGS_ROOT", DEFAULT_ROOT))
            .expanduser()
            .resolve()
        )
        metadata = read_task_metadata(current_pending_task(root, task_file), root)
        if metadata is None:
            raise ValueError("named task has no active owner")
        return canonical_email_tmux_target(metadata.runat)
    agent_target = env_tmux_target()
    current_target = current_tmux_window()
    if current_target is not None:
        current_target = canonical_email_tmux_target(current_target)
        return agent_target if agent_target == current_target else current_target
    if os.environ.get("CODEX_CI") == "1" and os.environ.get("CODEX_SESSION_ID"):
        return None
    fallback_target = agent_target or (
        env_manager_tmux_target() if manager_human else None
    )
    if fallback_target is not None:
        return fallback_target
    return None


def omnigent_inferred_target() -> str | None:
    try:
        from omo_omnigent_identity import (
            NotOmniGentEnvironment,
            OmniGentIdentityError,
            authenticate_current_omnigent,
        )
    except ImportError:
        return None
    try:
        target = getattr(authenticate_current_omnigent(), "target", None)
    except NotOmniGentEnvironment:
        return None
    except (OmniGentIdentityError, OSError) as exc:
        raise ValueError(
            "OmniGent producer identity could not be authenticated"
        ) from exc
    if not isinstance(target, str) or OMNIGENT_TARGET_RE.fullmatch(target) is None:
        raise ValueError("OmniGent producer identity could not be authenticated")
    return target


# 🧑 "Let email_me.py prefer the task file name in the subject tag. I find it easier"
def email_subject_target(authenticated_target: str) -> str:
    """Return the visible tag for one authenticated producer target."""

    omnigent = OMNIGENT_TARGET_RE.fullmatch(authenticated_target) is not None
    if not omnigent and not valid_tmux_target(authenticated_target):
        return authenticated_target
    from omo_agent_status import (
        DEFAULT_ROOT,
        parse_task_lines,
        read_task_metadata,
        resolve_task_path,
    )
    from omo_task_context import (
        ACTIVE_STATUSES,
        LIVE_SECTIONS,
        current_pending_task,
        infer_pending_task,
    )

    root = (
        Path(os.environ.get("OMO_WORK_LOGS_ROOT", DEFAULT_ROOT)).expanduser().resolve()
    )
    try:
        named_task = os.environ.get("OMO_AGENT_TASK_FILE", "")
        task = (
            current_pending_task(root, named_task)
            if named_task
            else infer_pending_task(root, authenticated_target)
        )
    except (OSError, ValueError) as exc:
        if (
            not omnigent
            and not named_task
            and str(exc) == "no active work queue matches the current agent"
        ):
            return authenticated_target
        raise ValueError("email tag requires one exact active task owner") from exc
    metadata = read_task_metadata(task, root)
    if metadata is None or canonical_email_tmux_target(
        metadata.runat
    ) != canonical_email_tmux_target(authenticated_target):
        raise ValueError("email task tag does not match its authenticated producer")
    same_name = []
    for row in parse_task_lines(root / "TODO.md"):
        if row.section not in LIVE_SECTIONS - {"todo:previous"}:
            continue
        candidate = resolve_task_path(root, row.task_file)
        metadata = (
            read_task_metadata(candidate, root) if candidate is not None else None
        )
        if (
            candidate is not None
            and candidate.name == task.name
            and metadata is not None
            and metadata.status in ACTIVE_STATUSES
            and row.target == metadata.runat
        ):
            same_name.append(candidate)
    if len(set(same_name)) != 1:
        raise ValueError("email tag requires a unique active task filename")
    tag = task.name.removesuffix(".md")
    if tag.casefold() in {"main", "pb"}:
        if not omnigent:
            return authenticated_target
        raise ValueError("task mail tag collides with a legacy agent identifier")
    return tag


def retag_subject(subject: str, target: str) -> str:
    """Replace one prepared subject's producer tag without changing reply state."""

    reply = starts_w_re(subject)
    base = subject_base(subject)
    tagged = f"[{target}] {base}" if target else base
    return f"Re: {tagged}" if reply else tagged


def prepare_latest_producer_thread(
    authenticated_target: str,
    display_target: str,
    route_profile: MailRouteProfile | None,
    required_agent_session: str | None,
) -> tuple[str, dict[str, str]]:
    """Find the current display-tag thread, then one legacy OmniGent thread."""

    try:
        return prepare_latest_thread_for_tmux_target(
            display_target,
            route_profile=route_profile,
            required_agent_session=required_agent_session,
        )
    except SubjectInputError as exc:
        missing = str(exc).startswith(
            ("no recent email thread found", "no exact email thread found")
        )
        if display_target == authenticated_target or not missing:
            raise
        return prepare_latest_thread_for_tmux_target(
            authenticated_target,
            route_profile=route_profile,
            required_agent_session=required_agent_session,
        )


def agent_session_id() -> str:
    return env_agent_session_id()


def footer_tmux_target(
    explicit_tmux_target: str | None = None, manager_human: bool = False
) -> str | None:
    if explicit_tmux_target is not None:
        if not valid_tmux_target(explicit_tmux_target):
            raise ValueError(
                "tmux target must have shape session:window, session:window.pane, or omnigent://SESSION_ID."
            )
        return canonical_email_tmux_target(explicit_tmux_target)
    return inferred_tmux_target(manager_human)


def clean_subject_tmux_tags(subject: str) -> str:
    if strip_leading_tmux_tags is not None:
        return strip_leading_tmux_tags(subject)
    text = subject.strip()
    while True:
        next_text = TMUX_SUBJECT_TAG_RE.sub("", text, count=1).strip()
        if next_text == text:
            return text
        text = next_text


def validate_manager_human_subject(subject: str) -> None:
    stripped = subject.strip()
    if (
        MANAGER_HUMAN_SUBJECT_RE.match(stripped) is None
        or len(BRACKETED_TMUX_TAG_RE.findall(stripped)) != 1
    ):
        raise ValueError(
            "manager-human subject must contain exactly one bracketed tmux or OmniGent tag."
        )


def append_pwd_footer(
    content: str,
    cwd: str | Path | None = None,
    tmux_target: str | None = None,
    require_unquoted_footer: bool = False,
) -> str:
    pwd_footer = UNQUOTED_PWD_FOOTER_RE if require_unquoted_footer else PWD_FOOTER_RE
    if pwd_footer.search(content):
        return content
    del tmux_target
    footer = f"PWD: {short_pwd(cwd or current_pwd())}"
    body = content.rstrip("\n")
    return f"{body}\n\n{footer}\n"


def short_pwd(cwd: str | Path) -> str:
    path = Path(cwd)
    return path.name or str(path)


def markdown_links_to_plain(text: str) -> str:
    return MARKDOWN_LINK_RE.sub(
        lambda match: f"{match.group(1).strip()}: {match.group(2).strip()}", text
    )


def render_inline_markdown(text: str) -> str:
    parts: list[str] = []
    last_end = 0
    for match in INLINE_CODE_RE.finditer(text):
        parts.append(render_inline_text(text[last_end : match.start()]))
        parts.append(
            f'<code style="font-family: monospace;">{escape(match.group(1))}</code>'
        )
        last_end = match.end()
    parts.append(render_inline_text(text[last_end:]))
    return "".join(parts)


def render_inline_text(text: str) -> str:
    parts: list[str] = []
    last_end = 0
    for match in MARKDOWN_LINK_RE.finditer(text):
        parts.append(render_inline_styles(text[last_end : match.start()]))
        label = render_inline_styles(match.group(1).strip())
        url = escape(match.group(2).strip(), quote=True)
        parts.append(f'<a href="{url}" style="color: #1155cc;">{label}</a>')
        last_end = match.end()
    parts.append(render_inline_styles(text[last_end:]))
    return "".join(parts)


def render_inline_styles(text: str) -> str:
    html = escape(text)
    html = re.sub(
        r"\*\*(?=\S)(.+?)(?<=\S)\*\*|(?<![A-Za-z0-9])__(?=\S)(.+?)(?<=\S)__(?![A-Za-z0-9])",
        lambda match: f"<strong>{match.group(1) or match.group(2)}</strong>",
        html,
    )
    return re.sub(
        r"(?<!\*)\*(?!\*)(?=\S)(.+?)(?<=\S)\*(?!\*)|(?<![A-Za-z0-9])_(?!_)(?=\S)(.+?)(?<=\S)_(?![A-Za-z0-9])",
        lambda match: f"<em>{match.group(1) or match.group(2)}</em>",
        html,
    )


def inline_lines_html(text: str) -> str:
    return "<br> ".join(render_inline_markdown(line) for line in text.splitlines())


def paragraph_html(lines: list[str]) -> str:
    text = "\n".join(lines)
    return f'<p style="margin: 0 0 12px 0;">{inline_lines_html(text)}</p>'


# 🧑 "the email script messes up nested lists by flattening them and needs to be fixed"
def list_html(items: list[tuple[str, int, str]]) -> str:
    def render(start: int, indent: int, kind: str) -> tuple[str, int]:
        tag = "ol" if kind == "ol" else "ul"
        rendered: list[str] = [f'<{tag} style="margin: 0 0 12px 24px; padding: 0;">']
        idx = start
        while idx < len(items):
            item_kind, item_indent, text = items[idx]
            if item_indent != indent or item_kind != kind:
                break
            idx += 1
            rendered_item = f'<li style="margin: 0 0 4px 0;">{inline_lines_html(text)}'
            nested_lists: list[str] = []
            while idx < len(items) and items[idx][1] > indent:
                nested, idx = render(idx, items[idx][1], items[idx][0])
                nested_lists.append(nested)
            if nested_lists:
                nested_html = "\n".join(nested_lists)
                rendered_item = f"{rendered_item}\n{nested_html}"
            rendered.append(f"{rendered_item}</li>")
        rendered.append(f"</{tag}>")
        return "\n".join(rendered), idx

    rendered_lists: list[str] = []
    idx = 0
    while idx < len(items):
        rendered, idx = render(idx, items[idx][1], items[idx][0])
        rendered_lists.append(rendered)
    return "\n".join(rendered_lists)


def blockquote_html(lines: list[str]) -> str:
    text = "\n".join(lines)
    inner = inline_lines_html(text)
    return f'<blockquote style="margin: 0 0 12px 0; padding-left: 12px; border-left: 4px solid #d0d7de; color: #57606a;">{inner}</blockquote>'


def match_list_item(line: str, in_list: bool) -> tuple[str, int, str] | None:
    indent = len(line) - len(line.lstrip(" \t"))
    if (unordered := UNORDERED_LIST_RE.match(line)) is not None:
        return ("ul", indent, unordered.group(1))
    if (ordered := ORDERED_LIST_RE.match(line)) is not None:
        return ("ol", indent, ordered.group(1))
    if not in_list:
        return None
    if (nested_unordered := re.match(r"^\s+[-*+]\s+(.+)$", line)) is not None:
        return ("ul", indent, nested_unordered.group(1))
    if (nested_ordered := re.match(r"^\s+\d+[.)]\s+(.+)$", line)) is not None:
        return ("ol", indent, nested_ordered.group(1))
    return None


def markdown_to_html(text: str) -> str:
    blocks: list[str] = []
    paragraph: list[str] = []
    list_items: list[tuple[str, int, str]] = []
    quote_lines: list[str] = []
    lines = text.splitlines()
    idx = 0

    def flush_paragraph() -> None:
        if paragraph:
            blocks.append(paragraph_html(paragraph))
            paragraph.clear()

    def flush_list() -> None:
        if list_items:
            blocks.append(list_html(list_items))
            list_items.clear()

    def flush_quote() -> None:
        if quote_lines:
            blocks.append(blockquote_html(quote_lines))
            quote_lines.clear()

    def flush_all() -> None:
        flush_paragraph()
        flush_list()
        flush_quote()

    while idx < len(lines):
        line = lines[idx]
        if not line.strip():
            flush_all()
            idx += 1
            continue
        if FENCE_RE.match(line):
            flush_all()
            fence = FENCE_RE.match(line)
            assert fence is not None
            marker = fence.group(1)
            idx += 1
            code_lines: list[str] = []
            while idx < len(lines) and not lines[idx].lstrip().startswith(marker):
                code_lines.append(lines[idx])
                idx += 1
            if idx < len(lines):
                idx += 1
            code = escape("\n".join(code_lines))
            blocks.append(
                f'<pre style="margin: 0 0 12px 0; padding: 10px; background: #f6f8fa; white-space: pre-wrap;"><code>{code}</code></pre>'
            )
            continue
        quote = BLOCKQUOTE_RE.match(line)
        if quote is not None:
            flush_paragraph()
            flush_list()
            quote_lines.append(quote.group(1))
            idx += 1
            continue
        list_item = match_list_item(line, bool(list_items))
        if list_item is not None:
            flush_paragraph()
            flush_quote()
            list_items.append(list_item)
            idx += 1
            continue
        if list_items and (line.startswith(" ") or line.startswith("\t")):
            continuation_indent = len(line) - len(line.lstrip(" \t"))
            item_idx = next(
                (
                    item_index
                    for item_index in range(len(list_items) - 1, -1, -1)
                    if list_items[item_index][1] < continuation_indent
                ),
                len(list_items) - 1,
            )
            kind, indent, item_text = list_items[item_idx]
            list_items[item_idx] = (kind, indent, f"{item_text}\n{line.strip()}")
            idx += 1
            continue
        flush_list()
        flush_quote()
        heading = HEADING_RE.match(line)
        if heading is not None:
            flush_paragraph()
            level = min(len(heading.group(1)), 6)
            blocks.append(
                f'<h{level} style="margin: 0 0 12px 0;">{render_inline_markdown(heading.group(2).strip())}</h{level}>'
            )
        elif HR_RE.match(line):
            flush_paragraph()
            blocks.append(
                '<hr style="border: 0; border-top: 1px solid #d0d7de; margin: 16px 0;">'
            )
        else:
            paragraph.append(line)
        idx += 1
    flush_all()
    body = "\n".join(blocks)
    return f'<!doctype html><html><body style="font-family: -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif; line-height: 1.45;">{body}</body></html>\n'


def build_message(
    sender_email: str,
    title: str,
    content: str,
    add_pwd_footer: bool = True,
    prepared_subject: str | None = None,
    reply_headers: dict[str, str] | None = None,
    tmux_target: str | None = None,
    manager_human: bool = False,
    recipient_email: str | None = None,
    supersedes_message_ids: tuple[str, ...] = (),
    agent_session: str = "",
) -> EmailMessage:
    source_target = footer_tmux_target(tmux_target, manager_human)
    msg = EmailMessage()
    msg.add_header(
        "Subject", prepared_subject or normalize_subject(title, source_target or "")
    )
    msg.add_header("From", sender_email)
    msg.add_header("To", recipient_email or sender_email)
    msg.add_header(
        "Message-ID", make_msgid(domain=sender_email.partition("@")[2] or None)
    )
    if agent_session:
        if AGENT_SESSION_RE.fullmatch(agent_session) is None:
            raise ValueError("agent session identity must be a UUID")
        msg.add_header("X-OMO-Agent-Session-ID", agent_session.lower())
    for message_id in supersedes_message_ids:
        msg.add_header("X-OMO-Supersedes", message_id)
    if reply_headers is not None:
        for name, value in reply_headers.items():
            msg.add_header(name, value)
    elif reply_headers_for_subject is not None:
        for name, value in reply_headers_for_subject(title).items():
            msg.add_header(name, value)
    body = (
        append_pwd_footer(
            content, tmux_target=source_target, require_unquoted_footer=manager_human
        )
        if add_pwd_footer
        else content
    )
    msg.set_content(markdown_links_to_plain(body))
    msg.add_alternative(markdown_to_html(body), subtype="html")
    return msg


def attach_guest_images(msg: EmailMessage, images: tuple[ValidatedImage, ...]) -> None:
    for image in images:
        maintype, subtype = image.mime_type.split("/", 1)
        msg.add_attachment(
            image.data, maintype=maintype, subtype=subtype, filename=image.filename
        )


def parse_env_file(file_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = file_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return values
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
            if "=" not in line:
                continue
        key, value = line.split("=", 1)
        env_key = key.strip()
        if not env_key:
            continue
        env_value = value.strip()
        if env_value.startswith('"'):
            quote = env_value[0]
            end_idx = 1
            escaped = False
            while end_idx < len(env_value):
                ch = env_value[end_idx]
                if escaped:
                    escaped = False
                    end_idx += 1
                    continue
                if ch == "\\":
                    escaped = True
                    end_idx += 1
                    continue
                if ch == quote:
                    break
                end_idx += 1
            if end_idx < len(env_value) and env_value[end_idx] == quote:
                quoted = env_value[1:end_idx]
                env_value = bytes(quoted, "utf-8").decode("unicode_escape")
            else:
                env_value = env_value[1:]
        elif env_value.startswith("'"):
            quote = env_value[0]
            end_idx = env_value.find(quote, 1)
            if end_idx >= 0:
                env_value = env_value[1:end_idx]
            else:
                env_value = env_value[1:]
        else:
            hash_idx = env_value.find("#")
            if hash_idx >= 0 and hash_idx > 0 and env_value[hash_idx - 1].isspace():
                env_value = env_value[:hash_idx].rstrip()
        values[env_key] = env_value
    return values


def manager_state_dir() -> Path:
    return Path(
        os.environ.get(
            "OMO_MANAGER_STATE_DIR",
            Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
            / "omo-manager",
        )
    )


def read_owner_private_file(path: Path, label: str, maximum_bytes: int) -> bytes:
    """Read one stable owner-private regular file without following symlinks."""

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        before = os.fstat(fd)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.getuid()
            or before.st_mode & 0o077
        ):
            raise ValueError(f"{label} must be an owner-private regular file")
        payload = b""
        while chunk := os.read(fd, min(65_536, maximum_bytes + 1 - len(payload))):
            payload += chunk
            if len(payload) > maximum_bytes:
                break
        after = os.fstat(fd)
    finally:
        os.close(fd)
    if len(payload) > maximum_bytes:
        raise ValueError(f"{label} is too large")
    bound = path.lstat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ) or (bound.st_dev, bound.st_ino) != (before.st_dev, before.st_ino):
        raise ValueError(f"{label} changed while read")
    return payload


def fsync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def validate_non_completion_owner(producer_target: str) -> bool:
    """Permit operational Human mail from its exact active task owner."""

    from omo_agent_status import DEFAULT_ROOT, read_task_metadata
    from omo_task_context import infer_pending_task

    validate_invoking_owner_target(producer_target, "non-completion Human mail")
    root = (
        Path(os.environ.get("OMO_WORK_LOGS_ROOT", DEFAULT_ROOT)).expanduser().resolve()
    )
    try:
        task = infer_pending_task(root, producer_target)
        metadata = read_task_metadata(task, root)
    except (OSError, ValueError) as exc:
        raise ValueError(
            "non-completion Human mail requires an exact active task owner"
        ) from exc
    # 🧑 "Worker agents must directly correspond to the human and only go through the managers when they need help."
    if (
        metadata is None
        or canonical_email_tmux_target(metadata.runat)
        != canonical_email_tmux_target(producer_target)
        or (not metadata.is_manager and not metadata.managerat)
    ):
        raise ValueError(
            "non-completion Human mail requires an exact active task owner"
        )
    return metadata.is_manager


def validate_non_completion_thread(
    producer_target: str, reply_headers: dict[str, str]
) -> None:
    """Require worker lifecycle replies to use the authenticated completion path."""

    message_ids = set(re.findall(r"<[^<>\s]+>", reply_headers.get("References", "")))
    message_ids.update(re.findall(r"<[^<>\s]+>", reply_headers.get("In-Reply-To", "")))
    for message_id in message_ids:
        path, expected = worker_lifecycle_report_guard(
            manager_state_dir(), producer_target, message_id
        )
        try:
            guarded = read_owner_private_file(
                path, "worker lifecycle reporting guard", 4096
            )
        except FileNotFoundError:
            continue
        if guarded != expected:
            raise ValueError("worker lifecycle reporting guard is malformed")
        raise ValueError(
            "non-completion mail is disabled on this worker lifecycle thread; "
            "the responsible worker must report through owner completion authorization"
        )


def validate_manager_operational_reply(
    reply_headers: dict[str, str], content: str
) -> None:
    """Limit manager Human mail to fixed acknowledgments or one question."""

    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if not verified_guest_reply_headers(reply_headers):
        raise ValueError(
            "manager operational mail must reply to one verified Human email thread"
        )
    if lines in [
        ["Acknowledged: I accepted this request."],
        ["Acknowledged: I recorded your request."],
        ["Acknowledged: I handled your request without adding a pending item."],
    ]:
        return
    if (
        lines
        and lines[0] == "pending item created:"
        and len(lines) > 1
        and all(line.startswith("- ") and len(line) > 2 for line in lines[1:])
    ):
        return
    if len(lines) == 1 and re.fullmatch(
        r"Question: (?:what|which|who|whose|where|when|why|how|is|are|was|were|do|does|did|can|could|should|would|will|may|must) [^.!;:\r\n]{1,450}\?",
        lines[0],
        re.IGNORECASE,
    ):
        return
    raise ValueError(
        "manager operational mail must be one fixed acknowledgment or one direct question; "
        "the responsible worker reports progress and results"
    )


def validate_invoking_owner_target(producer_target: str, purpose: str) -> None:
    """Bind a Human-mail route to the exact live OmniGent session or pane presenting it."""

    task_file = os.environ.get("OMO_AGENT_TASK_FILE")
    if task_file:
        from omo_agent_status import DEFAULT_ROOT, read_task_metadata
        from omo_task_context import authenticated_pending_task, current_pending_task

        root = (
            Path(os.environ.get("OMO_WORK_LOGS_ROOT", DEFAULT_ROOT))
            .expanduser()
            .resolve()
        )
        task = current_pending_task(root, task_file)
        if (
            purpose == "completion Human mail"
            and authenticated_pending_task(root) != task
        ):
            raise ValueError(f"{purpose} requires the authenticated invoking owner")
        metadata = read_task_metadata(task, root)
        if metadata is None or canonical_email_tmux_target(
            metadata.runat
        ) != canonical_email_tmux_target(producer_target):
            raise ValueError(f"{purpose} target does not match the named task")
        return
    if OMNIGENT_TARGET_RE.fullmatch(canonical_email_tmux_target(producer_target)):
        omnigent_target = omnigent_inferred_target()
        if omnigent_target is None:
            raise ValueError(f"{purpose} requires authenticated OmniGent identity")
        if canonical_email_tmux_target(omnigent_target) != canonical_email_tmux_target(
            producer_target
        ):
            raise ValueError(
                f"{purpose} target does not match the invoking OmniGent session"
            )
        return
    if not os.environ.get("TMUX_PANE", "").strip():
        raise ValueError(f"{purpose} requires the exact invoking owner pane")
    actual_target = current_tmux_window()
    if actual_target is None or canonical_email_tmux_target(
        actual_target
    ) != canonical_email_tmux_target(producer_target):
        raise ValueError(f"{purpose} target does not match the invoking pane")
    if not invoking_process_belongs_to_pane(os.environ["TMUX_PANE"]):
        raise ValueError(f"{purpose} requires an authenticated invoking pane process")


def validate_completion_owner(
    producer_target: str, root: Path, relative_task: str
) -> None:
    """Require the live process and active task presenting a completion claim to own it."""

    validate_invoking_owner_target(producer_target, "completion Human mail")
    from omo_task_context import infer_active_task

    resolved_root = root.resolve()
    if not root.is_absolute() or root != resolved_root:
        raise ValueError("completion email authorization has an invalid task root")
    authorized_task = (resolved_root / relative_task).resolve()
    try:
        authorized_task.relative_to(resolved_root)
        active_task = infer_active_task(resolved_root, producer_target).resolve()
    except (OSError, ValueError) as exc:
        raise ValueError(
            "completion email authorization has no exact active owner task"
        ) from exc
    if active_task != authorized_task:
        raise ValueError(
            "completion email authorization belongs to a different active task"
        )


def process_ancestor_pids(pid: int) -> set[int]:
    """Return the current process lineage, failing closed on unreadable identity."""

    ancestors: set[int] = set()
    current = pid
    while current > 1 and current not in ancestors:
        ancestors.add(current)
        try:
            suffix = (
                Path(f"/proc/{current}/stat")
                .read_text(encoding="ascii")
                .rsplit(")", 1)[1]
                .split()
            )
            current = int(suffix[1])
            continue
        except (OSError, IndexError, ValueError):
            pass
        try:
            result = subprocess.run(
                ["ps", "-p", str(current), "-o", "ppid="],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            current = int(result.stdout.strip()) if result.returncode == 0 else 0
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return set()
    return ancestors


def invoking_process_belongs_to_pane(pane: str) -> bool:
    """Prove the email helper process descends from the selected tmux pane shell."""

    try:
        result = subprocess.run(
            ["tmux", "display-message", "-p", "-t", pane, "#{pane_pid}"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    pane_pid = result.stdout.strip()
    return (
        result.returncode == 0
        and pane_pid.isdigit()
        and int(pane_pid) in process_ancestor_pids(os.getpid())
    )


def validate_completion_authorization(
    args: CliArgs, producer_target: str
) -> dict[str, str]:
    """Bind completion content to one owner-created durable semantic claim."""

    key = args.completion_authorization
    if not key:
        return {}
    state_dir = manager_state_dir()
    authorization_directory = state_dir / "completion-email-authorizations"
    for directory, label in (
        (state_dir, "manager state directory"),
        (authorization_directory, "completion authorization directory"),
    ):
        try:
            directory_state = directory.lstat()
        except FileNotFoundError as exc:
            raise ValueError(f"{label} is missing") from exc
        if (
            not stat.S_ISDIR(directory_state.st_mode)
            or directory_state.st_uid != os.getuid()
            or stat.S_IMODE(directory_state.st_mode) != 0o700
        ):
            raise ValueError(f"{label} is not owner-private")
    authorization = authorization_directory / key
    try:
        payload = read_owner_private_file(
            authorization, "completion email authorization", 4096
        ).decode()
        values = dict(line.split("=", 1) for line in payload.splitlines())
    except (FileNotFoundError, UnicodeDecodeError, ValueError) as exc:
        raise ValueError(
            "completion email authorization is missing or malformed"
        ) from exc
    expected_fields = {
        "version",
        "target",
        "root",
        "task",
        "task_sha256",
        "notice_key",
        "semantic_key",
        "subject_sha256",
        "body_sha256",
    }
    if (
        len(payload.splitlines()) != len(values)
        or set(values) != expected_fields
        or values["version"] != "1"
    ):
        raise ValueError("completion email authorization is missing or malformed")
    if canonical_email_tmux_target(values["target"]) != canonical_email_tmux_target(
        producer_target
    ):
        raise ValueError("completion email authorization belongs to a different owner")
    validate_completion_owner(producer_target, Path(values["root"]), values["task"])
    task = (Path(values["root"]) / values["task"]).resolve()
    if values["task_sha256"] != hashlib.sha256(task.read_bytes()).hexdigest():
        raise ValueError("completion email authorization task bytes changed")
    if (
        values["subject_sha256"]
        != hashlib.sha256((args.title or "").encode()).hexdigest()
        or values["body_sha256"] != hashlib.sha256(args.content.encode()).hexdigest()
    ):
        raise ValueError(
            "completion email content does not match its owner authorization"
        )
    try:
        claims = read_owner_private_file(
            state_dir / "completion-email-claims.tsv",
            "completion claims ledger",
            8_000_000,
        ).decode()
    except (FileNotFoundError, UnicodeDecodeError, ValueError) as exc:
        raise ValueError("completion email authorization has no durable claim") from exc
    matches = [
        fields
        for fields in (line.split("\t") for line in claims.splitlines())
        if len(fields) == 7
        and fields[0] == key
        and canonical_email_tmux_target(fields[1])
        == canonical_email_tmux_target(values["target"])
        and fields[2] == Path(values["task"]).name
        and fields[4] == values["task_sha256"]
        and fields[5] == values["notice_key"]
        and fields[6] == values["semantic_key"]
    ]
    if len(matches) != 1:
        raise ValueError("completion email authorization has no unique durable claim")
    return values


# 🧑 Human: "smallest authenticated same-key recovery preserving the original Human thread and responsible-owner policy"
def validate_source2048_thread_recovery(
    args: CliArgs, values: dict[str, str], producer_target: str
) -> None:
    expected = {
        "target": SOURCE2048_RECOVERY_OWNER,
        "task": SOURCE2048_RECOVERY_TASK,
        "semantic_key": SOURCE2048_RECOVERY_KEY,
        "subject_sha256": SOURCE2048_RECOVERY_SUBJECT_SHA256,
        "body_sha256": SOURCE2048_RECOVERY_BODY_SHA256,
    }
    if (
        not args.preserve_source2048_thread
        or canonical_tmux_target(producer_target) != SOURCE2048_RECOVERY_OWNER
        or any(values.get(name) != value for name, value in expected.items())
    ):
        raise ValueError(
            "Source-2048 thread recovery does not match its exact owner authorization"
        )


def is_source2048_thread_recovery(values: dict[str, str]) -> bool:
    return (
        values.get("target") == SOURCE2048_RECOVERY_OWNER
        and values.get("task") == SOURCE2048_RECOVERY_TASK
        and values.get("semantic_key") == SOURCE2048_RECOVERY_KEY
        and values.get("subject_sha256") == SOURCE2048_RECOVERY_SUBJECT_SHA256
        and values.get("body_sha256") == SOURCE2048_RECOVERY_BODY_SHA256
    )


def validate_digest_authorization(args: CliArgs) -> tuple[Path, bytes]:
    """Validate one exact capability created by the queued-digest helper."""

    if (
        args.title is None
        or re.match(r"^\s*re:\s*", args.title, re.IGNORECASE)
        or args.supersedes_message_ids
    ):
        raise ValueError("queued digest authorization requires one fresh subject")
    state_dir = manager_state_dir()
    authorization_dir = state_dir / "manager-digest-authorizations"
    for directory, label in (
        (state_dir, "manager state directory"),
        (authorization_dir, "digest authorization directory"),
    ):
        try:
            directory_state = directory.lstat()
        except FileNotFoundError as exc:
            raise ValueError(f"{label} is missing") from exc
        if (
            not stat.S_ISDIR(directory_state.st_mode)
            or directory_state.st_uid != os.getuid()
            or stat.S_IMODE(directory_state.st_mode) != 0o700
        ):
            raise ValueError(f"{label} is not owner-private")
    authorization = manager_digest_authorization_path(
        state_dir, args.digest_authorization
    )
    expected = manager_digest_authorization_payload(args.title or "", args.content)
    try:
        payload = read_owner_private_file(authorization, "digest authorization", 4096)
    except (FileNotFoundError, ValueError) as exc:
        raise ValueError("digest authorization is missing or malformed") from exc
    if payload != expected:
        raise ValueError("digest content does not match its authorization")
    return authorization, payload


def consume_digest_authorization(authorization: Path, payload: bytes) -> None:
    """Consume a validated queued-digest capability before outbound delivery."""

    if read_owner_private_file(authorization, "digest authorization", 4096) != payload:
        raise ValueError("digest authorization changed before use")
    authorization.unlink()
    fsync_directory(authorization.parent)


def consume_completion_authorization(key: str, values: dict[str, str]) -> None:
    """Consume a validated completion capability at the outbound boundary."""

    state_dir = manager_state_dir()
    used_directory = state_dir / "completion-email-authorization-used"
    try:
        used_directory.mkdir(mode=0o700)
    except FileExistsError:
        pass
    used_state = used_directory.lstat()
    if (
        not stat.S_ISDIR(used_state.st_mode)
        or used_state.st_uid != os.getuid()
        or stat.S_IMODE(used_state.st_mode) != 0o700
    ):
        raise ValueError("completion authorization use directory is not owner-private")
    lock_path = state_dir / "completion-email-claims.lock"
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(lock_fd, "r+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        claims = read_owner_private_file(
            state_dir / "completion-email-claims.tsv",
            "completion claims ledger",
            8_000_000,
        )
        expected = (
            key,
            values["target"],
            Path(values["task"]).name,
            values["task_sha256"],
            values["notice_key"],
            values["semantic_key"],
        )
        matching = []
        for line in claims.decode().splitlines():
            fields = line.split("\t")
            if (
                len(fields) == 7
                and (fields[0], fields[1], fields[2], fields[4], fields[5], fields[6])
                == expected
            ):
                matching.append(fields)
        if len(matching) != 1:
            raise ValueError(
                "completion email authorization has no current durable claim"
            )
        used = used_directory / key
        try:
            fd = os.open(
                used,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
        except FileExistsError as exc:
            raise ValueError("completion email authorization was already used") from exc
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            _ = handle.write(f"{values['target']}\t{values['task']}\n")
            handle.flush()
            os.fsync(handle.fileno())
        fsync_directory(used_directory)


def release_completion_authorization(key: str, values: dict[str, str]) -> None:
    """Release a capability only when SMTP was provably never attempted."""

    used_directory = manager_state_dir() / "completion-email-authorization-used"
    used = used_directory / key
    expected = f"{values['target']}\t{values['task']}\n"
    if (
        read_owner_private_file(used, "completion authorization use", 4096).decode()
        != expected
    ):
        raise ValueError("completion authorization use does not match its capability")
    used.unlink()
    fsync_directory(used_directory)


def should_send_manager_email(subject: str, content: str) -> bool:
    return should_send_manager_email_key(subject, subject, content)


def manager_email_dedupe_digest(subject: str, content: str) -> str:
    return hashlib.sha256(subject.encode() + b"\0" + content.encode()).hexdigest()


# 🧑 “If there is a bug in the system, report it to the operations manager. Report it all the way up through the manager chain to find the proper agent to handle this.”
def update_manager_email_key(
    dedupe_subject: str,
    display_subject: str,
    content: str,
    state_scope: str,
    *,
    release: bool,
) -> bool:
    try:
        state_dir = manager_state_dir()
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        state_dir.chmod(0o700)
        dedupe_s = int(os.environ.get("OMO_MANAGER_EMAIL_DEDUPE_S", "300"))
        dedupe_file = state_dir / f"{state_scope}-email-dedupe.tsv"
        lock_file = state_dir / f"{state_scope}-email-dedupe.lock"
        digest = manager_email_dedupe_digest(dedupe_subject, content)
        now_s = int(time.time())
        fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(fd, "r+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            rows: list[tuple[int, str, str]] = []
            try:
                for line in dedupe_file.read_text(encoding="utf-8").splitlines():
                    raw_s, old_digest, old_subject = line.split("\t", 2)
                    sent_s = int(raw_s)
                    if now_s - sent_s <= max(dedupe_s, 0):
                        rows.append((sent_s, old_digest, old_subject))
            except (OSError, ValueError):
                pass
            claimed = any(old_digest == digest for _, old_digest, _ in rows)
            if not release and claimed:
                return False
            if release:
                rows = [row for row in rows if row[1] != digest]
            else:
                rows.append(
                    (
                        now_s,
                        digest,
                        display_subject.replace("\t", " ").replace("\n", " "),
                    )
                )
            tmp = dedupe_file.with_name(f".{dedupe_file.name}.tmp")
            tmp.write_text(
                "".join(
                    f"{sent_s}\t{old_digest}\t{old_subject}\n"
                    for sent_s, old_digest, old_subject in rows
                ),
                encoding="utf-8",
            )
            tmp.chmod(0o600)
            tmp.replace(dedupe_file)
    except (OSError, ValueError):
        return True
    return True


def should_send_manager_email_key(
    dedupe_subject: str, display_subject: str, content: str, state_scope: str = "human"
) -> bool:
    return update_manager_email_key(
        dedupe_subject, display_subject, content, state_scope, release=False
    )


def release_manager_email_key(
    dedupe_subject: str, display_subject: str, content: str, state_scope: str = "human"
) -> None:
    _ = update_manager_email_key(
        dedupe_subject, display_subject, content, state_scope, release=True
    )


def exact_once_email_record(
    dedupe_subject: str,
    display_subject: str,
    content: str,
    authenticated_producer_target: str,
    producer_display_target: str = "",
) -> tuple[str, bytes]:
    targets = BRACKETED_TMUX_TAG_RE.findall(display_subject)
    if len(targets) != 1:
        raise ValueError(
            "manager email exact-once subject has no unique producer target"
        )
    producer_target = canonical_email_tmux_target(authenticated_producer_target)
    expected_display_target = producer_display_target or email_subject_target(
        producer_target
    )
    if targets[0][1:-1] != expected_display_target:
        raise ValueError(
            "manager email exact-once subject target does not match its authenticated producer"
        )
    digest = hashlib.sha256(
        dedupe_subject.encode()
        + b"\0"
        + producer_target.encode()
        + b"\0"
        + content.encode()
    ).hexdigest()
    payload = (
        "schema=omo-manager-human-email-exact-once/v1\n"
        f"digest={digest}\n"
        f"producer_target={producer_target}\n"
        f"dedupe_subject_sha256={hashlib.sha256(dedupe_subject.encode()).hexdigest()}\n"
        f"content_sha256={hashlib.sha256(content.encode()).hexdigest()}\n"
    ).encode()
    return digest, payload


def exact_once_email_claim(
    dedupe_subject: str,
    display_subject: str,
    content: str,
    authenticated_producer_target: str,
    producer_display_target: str = "",
) -> str:
    """Reserve one non-completion Human email permanently before SMTP."""

    state_dir = manager_state_dir()
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    state_info = state_dir.lstat()
    if (
        not stat.S_ISDIR(state_info.st_mode)
        or state_info.st_uid != os.getuid()
        or state_info.st_mode & 0o077
    ):
        raise ValueError(
            "manager email exact-once state directory is not owner-private"
        )
    claims = state_dir / "human-email-exact-once"
    claims.mkdir(mode=0o700, exist_ok=True)
    claims_info = claims.lstat()
    if (
        not stat.S_ISDIR(claims_info.st_mode)
        or claims_info.st_uid != os.getuid()
        or claims_info.st_mode & 0o077
    ):
        raise ValueError(
            "manager email exact-once claim directory is not owner-private"
        )
    digest, payload = exact_once_email_record(
        dedupe_subject,
        display_subject,
        content,
        authenticated_producer_target,
        producer_display_target,
    )
    claim = claims / f"{digest}.claim"
    delivered = claim.with_suffix(".delivered")
    release = claim.with_suffix(".release")
    if os.path.lexists(delivered) or os.path.lexists(release):
        if not os.path.lexists(claim):
            raise ValueError(
                "manager email exact-once state has an orphan terminal artifact"
            )
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        fd = os.open(claim, flags, 0o600)
    except FileExistsError:
        if (
            read_owner_private_file(claim, "manager email exact-once claim", 4096)
            != payload
        ):
            raise ValueError(
                "manager email exact-once claim conflicts with this delivery"
            )
        if os.path.lexists(release):
            raise ValueError(
                "manager email exact-once claim has incomplete release state"
            )
        if not os.path.lexists(delivered):
            return "uncertain"
        claim_info = claim.lstat()
        delivered_info = delivered.lstat()
        if (claim_info.st_dev, claim_info.st_ino) != (
            delivered_info.st_dev,
            delivered_info.st_ino,
        ) or read_owner_private_file(
            delivered, "manager email exact-once delivery", 4096
        ) != payload:
            raise ValueError(
                "manager email exact-once delivery conflicts with its claim"
            )
        return "delivered"
    preserve_claim = False
    try:
        if os.path.lexists(delivered) or os.path.lexists(release):
            preserve_claim = True
            os.close(fd)
            raise ValueError(
                "manager email exact-once state changed during reservation"
            )
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        fsync_directory(claims)
    except BaseException:
        if not preserve_claim:
            try:
                claim.unlink()
                fsync_directory(claims)
            except OSError:
                pass
        raise
    return "new"


def mark_exact_once_email_delivered(
    dedupe_subject: str,
    display_subject: str,
    content: str,
    authenticated_producer_target: str,
    producer_display_target: str = "",
) -> None:
    """Commit a successful SMTP return without changing the reserved bytes."""

    digest, payload = exact_once_email_record(
        dedupe_subject,
        display_subject,
        content,
        authenticated_producer_target,
        producer_display_target,
    )
    claims = manager_state_dir() / "human-email-exact-once"
    claim = claims / f"{digest}.claim"
    delivered = claim.with_suffix(".delivered")
    release = claim.with_suffix(".release")
    if os.path.lexists(release):
        raise ValueError("manager email exact-once claim has incomplete release state")
    if (
        read_owner_private_file(claim, "manager email exact-once claim", 4096)
        != payload
    ):
        raise ValueError("manager email exact-once claim conflicts with this delivery")
    try:
        os.link(claim, delivered, follow_symlinks=False)
    except FileExistsError:
        claim_info = claim.lstat()
        delivered_info = delivered.lstat()
        if (claim_info.st_dev, claim_info.st_ino) != (
            delivered_info.st_dev,
            delivered_info.st_ino,
        ) or read_owner_private_file(
            delivered, "manager email exact-once delivery", 4096
        ) != payload:
            raise ValueError(
                "manager email exact-once delivery conflicts with its claim"
            )
    fsync_directory(claims)


def release_exact_once_email_claim(
    dedupe_subject: str,
    display_subject: str,
    content: str,
    authenticated_producer_target: str,
    producer_display_target: str = "",
) -> None:
    """Release a reservation only after proving SMTP was never attempted."""

    digest, payload = exact_once_email_record(
        dedupe_subject,
        display_subject,
        content,
        authenticated_producer_target,
        producer_display_target,
    )
    claims = manager_state_dir() / "human-email-exact-once"
    claim = claims / f"{digest}.claim"
    delivered = claim.with_suffix(".delivered")
    release = claim.with_suffix(".release")
    if os.path.lexists(delivered):
        raise ValueError("manager email exact-once delivery is already committed")
    if os.path.lexists(release):
        raise ValueError("manager email exact-once claim has incomplete release state")
    if (
        read_owner_private_file(claim, "manager email exact-once claim", 4096)
        != payload
    ):
        raise ValueError("manager email exact-once claim conflicts with this delivery")
    os.link(claim, release, follow_symlinks=False)
    try:
        claim.unlink()
        if os.path.lexists(delivered):
            os.link(release, claim, follow_symlinks=False)
            raise ValueError(
                "manager email exact-once delivery became committed during release"
            )
        release.unlink()
        fsync_directory(claims)
    except BaseException:
        if not os.path.lexists(claim) and os.path.lexists(release):
            try:
                os.link(release, claim, follow_symlinks=False)
            except OSError:
                pass
        try:
            release.unlink()
            fsync_directory(claims)
        except OSError:
            pass
        raise


def claim_email_delivery(
    dedupe_subject: str,
    display_subject: str,
    content: str,
    state_scope: str,
    authenticated_producer_target: str,
    *,
    exact_once: bool,
    producer_display_target: str = "",
) -> str:
    if exact_once:
        return exact_once_email_claim(
            dedupe_subject,
            display_subject,
            content,
            authenticated_producer_target,
            producer_display_target,
        )
    return (
        "new"
        if should_send_manager_email_key(
            dedupe_subject, display_subject, content, state_scope
        )
        else "delivered"
    )


def release_email_delivery(
    dedupe_subject: str,
    display_subject: str,
    content: str,
    state_scope: str,
    authenticated_producer_target: str,
    *,
    exact_once: bool,
    producer_display_target: str = "",
) -> None:
    if exact_once:
        release_exact_once_email_claim(
            dedupe_subject,
            display_subject,
            content,
            authenticated_producer_target,
            producer_display_target,
        )
    else:
        release_manager_email_key(dedupe_subject, display_subject, content, state_scope)


def log_manager_email(subject: str, state_scope: str = "human") -> None:
    try:
        state_dir = manager_state_dir()
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        state_dir.chmod(0o700)
        log_file = state_dir / f"{state_scope}-email-sent.tsv"
        safe_subject = subject.replace("\t", " ").replace("\n", " ")
        with log_file.open("a", encoding="utf-8") as handle:
            handle.write(
                f"{datetime.now().astimezone().isoformat(timespec='seconds')}\t{safe_subject}\n"
            )
    except OSError:
        pass


def fake_send_log_path() -> Path | None:
    value = os.environ.get("EMAIL_ME_FAKE_SEND_LOG", "")
    return Path(value) if value else None


def maybe_print_thread_reminder() -> None:
    if secrets.randbelow(8) == 0:
        print("Tip: omit --subject to continue this agent run's latest email thread.")


# 🧑 "sending email on a thread with unread emails from the same agent prompts the agent to replace unread emails with one single after the send"
def print_prior_unread_mail(target: str | None, sent_message_id: str, supersedes_message_ids: tuple[str, ...] = ()) -> None:
    if not target:
        print("Unread-mail check unavailable: sender window was not authenticated.")
        return
    sender_session = agent_session_id()
    if not sender_session:
        print("Unread-mail check unavailable: sender session was not authenticated.")
        return
    try:
        from omo_manager import omo_manager_mail_compress as mail_compress

        client, config = mail_compress.open_mailbox(readonly=True)
        try:
            sender, recipient = mail_compress.mail_boundary(config)
            sent_record = None
            for attempt in range(3):
                if attempt:
                    time.sleep(1)
                    mail_compress.select_mailbox(client, "INBOX", readonly=True)
                records = mail_compress.agent_unread_records(
                    client, sender, recipient, target, sender_session
                )
                sent_record = next((record for record in records if record.message_id == sent_message_id), None)
                if sent_record is not None:
                    break
                all_mailbox = mail_compress.special_use_mailboxes(client).get(r"\All", "")
                if not all_mailbox:
                    raise RuntimeError("All Mail could not be identified for the thread check")
                mail_compress.select_mailbox(client, all_mailbox, readonly=True)
                status, data = mail_compress.imap_uid(client, "post-send-thread-search", "search", None, "HEADER", "Message-ID", mail_compress.imap_quoted(sent_message_id))
                if status != "OK":
                    raise RuntimeError("sent message thread lookup failed")
                sent_uids = [raw.decode() for raw in data[0].split()] if data and data[0] else []
                if len(sent_uids) > 1:
                    raise RuntimeError("sent message thread is ambiguous")
                if sent_uids:
                    sent_record = mail_compress.fetch_record(client, sent_uids[0], with_body=False, with_metadata=True)
                    break
            if sent_record is None:
                raise RuntimeError("sent message thread is not yet visible")
            if sent_record.message_id != sent_message_id or sent_record.agent_session_id != sender_session or not sent_record.gmail_thrid.isdecimal():
                raise RuntimeError("sent message thread or sender session could not be verified")
            prior = [
                record for record in records
                if record.message_id != sent_message_id
                and record.agent_session_id == sender_session
                and record.gmail_thrid == sent_record.gmail_thrid
            ]
        finally:
            mail_compress.logout_mailbox(client)
    except (OSError, RuntimeError, ValueError, imaplib.IMAP4.error) as error:
        print(f"Unread-mail check unavailable: {error}")
        return
    if not prior:
        return
    print(f"Earlier unread email in this thread from this agent run: {len(prior)}")
    for record in prior[:10]:
        print(f"  {record.message_id} {record.subject!r}")
    if len(prior) > 10:
        print(
            f"  ... and {len(prior) - 10} more; run omo_manager_mail_compress.py agent-unread"
        )
    if {record.message_id for record in prior} <= set(supersedes_message_ids):
        print("The email just sent already supersedes these unread messages. Keep it; do not send another replacement solely because of this reminder.")
    else:
        print(
            "Send one replacement email in this thread that retains everything still needed from these unread emails and the email just sent. "
            "Use --supersedes-message-id for each replaced Message-ID, including the just-sent message if it is still unread."
        )
    print(
        "Then run omo_manager_mail_compress.py agent-unread, consult agent-trash-replaced --help, and invoke agent-trash-replaced with the exact inputs and --yes to remove only the superseded, unread messages from this agent run. "
        "Do not remove mail before the replacement is sent; this check has not changed any mail."
    )


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    guest_reply_source = ""
    completion_authorization: dict[str, str] = {}
    digest_authorization: tuple[Path, bytes] | None = None
    non_completion_manager = False
    try:
        if args.task_file:
            from omo_agent_status import DEFAULT_ROOT, read_task_metadata
            from omo_task_context import current_pending_task

            os.environ["OMO_AGENT_TASK_FILE"] = args.task_file
            root = (
                Path(os.environ.get("OMO_WORK_LOGS_ROOT", DEFAULT_ROOT))
                .expanduser()
                .resolve()
            )
            task = current_pending_task(root, args.task_file)
            metadata = read_task_metadata(task, root)
            if metadata is None:
                raise ValueError("task file has no active owner")
            if args.tmux_target is not None and canonical_email_tmux_target(
                args.tmux_target
            ) != canonical_email_tmux_target(metadata.runat):
                raise ValueError("task file and explicit producer target disagree")
            args = dataclass_replace(args, tmux_target=metadata.runat)
        validate_explicit_omnigent_identity(args.tmux_target)
        subject_tmux_target = footer_tmux_target(args.tmux_target, args.manager_human)
        if (
            subject_tmux_target is None
            and not args.dry_run
            and os.environ.get("CODEX_CI") == "1"
            and os.environ.get("CODEX_SESSION_ID")
        ):
            raise ValueError(
                "Codex email requires an authenticated tmux pane; use --tmux-target only after verifying the sender's window"
            )
        if args.manager_human and subject_tmux_target is not None:
            validate_manager_route_identity(args.tmux_target, subject_tmux_target)
        if (
            args.manager_human
            and guest_hees_tmux_target(subject_tmux_target)
            and not args.guest_hees
        ):
            args = dataclass_replace(args, guest_hees=True)
        if args.manager_human and subject_tmux_target is None:
            raise ValueError("manager-human email requires a tmux target.")
        if (
            args.manager_human
            and not args.guest_hees
            and not (
                args.non_completion
                or args.completion_authorization
                or args.digest_authorization
            )
        ):
            raise ValueError(
                "primary manager-human mail requires --non-completion or an owner authorization"
            )
        if (
            args.non_completion or args.digest_authorization
        ) and fake_send_log_path() is None:
            non_completion_manager = validate_non_completion_owner(subject_tmux_target)
        if (
            args.digest_authorization
            and not non_completion_manager
            and fake_send_log_path() is None
        ):
            raise ValueError(
                "digest authorization requires an exact active manager owner"
            )
        if (
            args.pending_notice_key
            and not non_completion_manager
            and fake_send_log_path() is None
        ):
            raise ValueError(
                "pending-item creation notice requires an exact active manager owner"
            )
        if args.guest_image_references and not args.guest_hees:
            raise ValueError(
                "--guest-image-reference requires a guest_hees producer target."
            )
        try:
            split_settings = (
                configured_agent_mail() if configured_agent_mail is not None else None
            )
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
        if args.require_human_recipient and (
            split_settings is None
            or split_settings.agent_address.casefold()
            == split_settings.human_address.casefold()
        ):
            raise ValueError(
                "--require-human-recipient requires separate agent and human mailboxes"
            )
        if args.manager_human and split_settings is None:
            raise ValueError("manager-human email requires split email configuration")
        if args.guest_hees:
            if split_settings is None or guest_hees_mail is None:
                raise ValueError("guest-hees email requires split email configuration")
            split_settings = guest_hees_mail(split_settings)
            if split_settings.human_address != GUEST_HEES_ADDRESS:
                raise ValueError("guest-hees recipient configuration is not pinned")
        sender_agent_session = agent_session_id() or None
        route_profile = None
        if args.manager_human or (
            split_settings is not None
            and sender_agent_session is not None
            and subject_tmux_target is not None
            and not args.guest_hees
        ):
            if MailRouteProfile is None or split_settings is None:
                raise ValueError(
                    "agent-human route-profile validation is unavailable"
                )
            if not args.guest_hees and split_settings.human_address.casefold() == GUEST_HEES_ADDRESS.casefold():
                raise ValueError("primary email route must not use the pinned guest recipient")
            route_profile = MailRouteProfile(
                agent_address=split_settings.agent_address,
                counterparty_address=split_settings.human_address,
                route_kind="guest-hees" if args.guest_hees else "primary",
                parent_message_ids=open_guest_hees_reply_message_ids(
                    manager_state_dir()
                )
                if args.guest_hees
                else None,
            )
        if args.completion_authorization:
            completion_authorization = validate_completion_authorization(
                args, subject_tmux_target
            )
            reserved_source2048 = (
                completion_authorization.get("semantic_key") == SOURCE2048_RECOVERY_KEY
            )
            source2048_recovery = is_source2048_thread_recovery(
                completion_authorization
            )
            if (
                reserved_source2048 != source2048_recovery
                or source2048_recovery != args.preserve_source2048_thread
                or (source2048_recovery and not args.require_human_recipient)
            ):
                raise ValueError(
                    "Source-2048 owner authorization requires preserved-thread recovery and the Human-recipient guard"
                )
            if source2048_recovery:
                validate_source2048_thread_recovery(
                    args, completion_authorization, subject_tmux_target
                )
        if args.digest_authorization:
            digest_authorization = validate_digest_authorization(args)
        display_target = email_subject_target(subject_tmux_target or "")
        omnigent_sender = bool(
            subject_tmux_target and OMNIGENT_TARGET_RE.fullmatch(subject_tmux_target)
        )
        if omnigent_sender and not sender_agent_session:
            raise ValueError(
                "OmniGent email thread lookup requires the current agent session identity"
            )
        if args.title is None:
            if subject_tmux_target is None:
                raise ValueError(
                    "email without a subject requires an inferred tmux target."
                )
            if prepare_latest_thread_for_tmux_target is None:
                raise ValueError(
                    "email thread lookup is unavailable; pass --subject or --subject-file."
                )
            session_bound_thread = (
                bool(args.completion_authorization or args.pending_notice_key)
                or omnigent_sender
                or bool(sender_agent_session)
            )
            required_agent_session = (
                agent_session_id() if session_bound_thread else None
            )
            if session_bound_thread and not required_agent_session:
                raise ValueError(
                    "email thread lookup requires the current agent session identity"
                )
            subject, reply_headers = prepare_latest_producer_thread(
                subject_tmux_target,
                display_target,
                route_profile,
                required_agent_session,
            )
            if display_target != subject_tmux_target:
                subject = retag_subject(subject, display_target)
            title = subject
        elif args.digest_authorization:
            subject, reply_headers = (
                fresh_manager_subject(
                    args.title,
                    display_target,
                ),
                {},
            )
            title = args.title
        elif prepare_subject_and_headers is not None:
            if route_profile is None:
                subject, reply_headers = prepare_subject_and_headers(
                    args.title,
                    display_target,
                    legacy_target=subject_tmux_target or "",
                    required_agent_session=sender_agent_session,
                )
            else:
                subject, reply_headers = prepare_subject_and_headers(
                    args.title,
                    display_target,
                    route_profile=route_profile,
                    preserve_verified_thread_target=SOURCE2048_RECOVERY_THREAD_TARGET
                    if args.preserve_source2048_thread
                    else "",
                    legacy_target=subject_tmux_target or "",
                    required_agent_session=sender_agent_session,
                )
            title = args.title
        else:
            subject, reply_headers = (
                normalize_subject(
                    args.title,
                    display_target,
                ),
                {},
            )
            title = args.title
        if (
            args.preserve_source2048_thread
            and hashlib.sha256(subject.encode()).hexdigest()
            != SOURCE2048_RECOVERY_SENT_SUBJECT_SHA256
        ):
            raise ValueError(
                "Source-2048 recovery subject does not match the exact preserved thread"
            )
        if args.manager_human and not (
            args.title is None
            and (args.completion_authorization or args.pending_notice_key)
        ):
            try:
                validate_manager_human_subject(subject)
            except ValueError:
                if BRACKETED_TMUX_TAG_RE.findall(subject):
                    raise
                # Some inbound human subjects are untagged.  Reply safely by
                # rebuilding the prepared subject with the known sender
                # target, rather than rejecting a valid acknowledgement.
                subject = normalize_subject(subject, display_target)
                validate_manager_human_subject(subject)
        if args.non_completion and fake_send_log_path() is None:
            validate_non_completion_thread(subject_tmux_target, reply_headers)
            if non_completion_manager and not args.guest_hees:
                validate_manager_operational_reply(reply_headers, args.content)
        if args.guest_hees:
            if not substantive_guest_reply(args.content):
                raise ValueError(
                    "guest-hees reply must contain a substantive guest-facing answer"
                )
            if not subject.casefold().startswith(
                "re:"
            ) or not verified_guest_reply_headers(reply_headers):
                raise ValueError(
                    "guest-hees reply must continue one verified guest email thread"
                )
            guest_reply_source = open_guest_hees_reply_source(
                manager_state_dir(), reply_headers["In-Reply-To"]
            )
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if route_profile is not None:
        if split_settings is None or (
            split_settings.agent_address.casefold()
            != route_profile.agent_address.casefold()
            or split_settings.human_address.casefold()
            != route_profile.counterparty_address.casefold()
        ):
            print(
                "outbound email settings do not match the verified route profile",
                file=sys.stderr,
            )
            return 2
    guest_images: tuple[ValidatedImage, ...] = ()
    if args.guest_image_references:
        if reply_attachments is None:
            print("guest image validation is unavailable", file=sys.stderr)
            return 2
        try:
            guest_images = reply_attachments(
                args.guest_image_references, recipient=GUEST_HEES_ADDRESS
            )
        except GuestImageError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    add_pwd_footer = (
        False
        if split_settings is not None
        else args.add_pwd_footer or args.manager_human
    )
    if args.dry_run:
        body = (
            append_pwd_footer(
                args.content,
                tmux_target=subject_tmux_target,
                require_unquoted_footer=args.manager_human,
            )
            if add_pwd_footer
            else args.content
        )
        print(
            f"dry-run: email not sent; subject={subject}; body-bytes={len(body.encode())}"
        )
        return 0
    dedupe_subject = args.pending_notice_key or (
        normalized_subject_key(title)
        if args.manager_human and normalized_subject_key is not None
        else subject
    )
    dedupe_content = args.content + "\0" + "\0".join(args.guest_image_references)
    state_scope = "guest-hees" if args.guest_hees else "human"
    exact_once = (
        args.manager_human
        and (args.non_completion or bool(args.digest_authorization))
        and not args.guest_hees
    )
    delivery_state_subject = (
        normalize_subject(
            "pending item notice",
            display_target,
        )
        if args.pending_notice_key
        else subject
    )
    if fake_log := fake_send_log_path():
        if args.guest_hees:
            print("EMAIL_ME_FAKE_SEND_LOG cannot verify a guest reply", file=sys.stderr)
            return 2
        fake_log.parent.mkdir(parents=True, exist_ok=True)
        if digest_authorization is not None:
            try:
                consume_digest_authorization(*digest_authorization)
            except (OSError, ValueError) as exc:
                print(str(exc), file=sys.stderr)
                return 2
        if args.completion_authorization:
            try:
                consume_completion_authorization(
                    args.completion_authorization, completion_authorization
                )
            except (OSError, ValueError) as exc:
                print(str(exc), file=sys.stderr)
                return 2
        else:
            try:
                claim_state = claim_email_delivery(
                    dedupe_subject,
                    delivery_state_subject,
                    dedupe_content,
                    state_scope,
                    subject_tmux_target or "",
                    exact_once=exact_once,
                    producer_display_target=display_target,
                )
            except (OSError, ValueError) as exc:
                print(
                    f"Human email exact-once state is unavailable: {exc}",
                    file=sys.stderr,
                )
                return 2
            if claim_state == "delivered":
                print("Skipped duplicate human email")
                return 0
            if claim_state == "uncertain":
                print(
                    "Human email delivery remains uncertain; refusing replay",
                    file=sys.stderr,
                )
                return 1
        try:
            fake_log.write_text(f"{subject}\n{args.content}", encoding="utf-8")
        except OSError:
            if args.completion_authorization:
                release_completion_authorization(
                    args.completion_authorization, completion_authorization
                )
            else:
                release_email_delivery(
                    dedupe_subject,
                    delivery_state_subject,
                    dedupe_content,
                    state_scope,
                    subject_tmux_target or "",
                    exact_once=exact_once,
                    producer_display_target=display_target,
                )
            raise
        if exact_once:
            try:
                mark_exact_once_email_delivered(
                    dedupe_subject,
                    delivery_state_subject,
                    dedupe_content,
                    subject_tmux_target or "",
                    display_target,
                )
            except (OSError, ValueError) as exc:
                print(
                    f"Human email was submitted but its exact-once receipt failed: {exc}",
                    file=sys.stderr,
                )
                return 1
        if args.manager_human:
            log_manager_email(subject, state_scope)
            print("Emailed the human")
        else:
            print("Email sent.")
        maybe_print_thread_reminder()
        return 0
    if split_settings is not None:
        sender_email = split_settings.agent_address
        recipient_email = split_settings.human_address
        app_password = split_settings.app_password
    else:
        env_values = parse_env_file(ENV_FILE_PATH)
        sender_email = env_values.get("EMAIL_ME_GMAIL_ADDRESS", "")
        recipient_email = sender_email
        app_password = env_values.get("EMAIL_ME_GMAIL_APP_PASSWORD", "")

    if not sender_email or not app_password:
        hint = "Set OMO_AGENT_GMAIL_ADDRESS, OMO_AGENT_GMAIL_APP_PASSWORD, and OMO_HUMAN_EMAIL_ADDRESS in ~/.config/omo_manager/local.env."
        print(
            hint,
            file=sys.stderr,
        )
        return 2
    if "@" not in sender_email or any(ch.isspace() for ch in sender_email):
        print("Invalid Gmail address format.", file=sys.stderr)
        return 2

    guest_claim = (
        acquire_guest_reply_claim(manager_state_dir(), guest_reply_source)
        if args.guest_hees
        else None
    )
    if args.guest_hees and guest_claim is None:
        print(
            "Guest reply obligation claim is unavailable; retry after local state recovers",
            file=sys.stderr,
        )
        return 1
    if args.guest_hees:
        prior_attempt = load_guest_reply_attempt(
            manager_state_dir(),
            guest_reply_source,
            reply_headers["In-Reply-To"],
            sender_email,
        )
        if (
            guest_reply_attempt_path(manager_state_dir(), guest_reply_source).exists()
            and prior_attempt is None
        ):
            guest_claim.close()
            print(
                "Guest reply prior attempt is invalid; refusing SMTP", file=sys.stderr
            )
            return 1
        prior_evidence = (
            verify_guest_reply_in_sent(split_settings, prior_attempt)
            if prior_attempt is not None
            else None
        )
        if prior_attempt is not None and prior_evidence is not None:
            try:
                source = fulfill_guest_hees_reply_obligation(
                    manager_state_dir(),
                    str(prior_attempt["In-Reply-To"]),
                    str(prior_attempt["Message-ID"]),
                    prior_evidence.subject_sha256,
                    prior_evidence.body_sha256,
                )
            except OSError as exc:
                guest_claim.close()
                print(
                    f"Guest reply evidence could not be recorded: {exc}",
                    file=sys.stderr,
                )
                return 1
            guest_claim.close()
            print(f"Guest reply verified in Sent Mail for {source}")
            return 0

    smtp_uncertain = False
    try:
        msg = build_message(
            sender_email=sender_email,
            title=title,
            content=args.content,
            add_pwd_footer=add_pwd_footer,
            prepared_subject=subject,
            reply_headers=reply_headers,
            tmux_target=subject_tmux_target,
            manager_human=args.manager_human,
            recipient_email=recipient_email,
            supersedes_message_ids=args.supersedes_message_ids,
            agent_session=agent_session_id(),
        )
        attach_guest_images(msg, guest_images)
    except ValueError as exc:
        if args.guest_hees:
            guest_claim.close()
        print(str(exc), file=sys.stderr)
        return 2
    if args.guest_hees and not store_guest_reply_attempt(
        manager_state_dir(), guest_reply_source, msg
    ):
        guest_claim.close()
        print("Guest reply attempt could not be recorded before SMTP", file=sys.stderr)
        return 1
    try:
        ssl_context = ssl.create_default_context()
    except OSError as exc:
        if guest_claim is not None:
            guest_claim.close()
        print(f"Email send failed before SMTP: {exc}", file=sys.stderr)
        return 1
    email_claimed = False
    if digest_authorization is not None:
        try:
            consume_digest_authorization(*digest_authorization)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    if args.completion_authorization:
        try:
            consume_completion_authorization(
                args.completion_authorization, completion_authorization
            )
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    elif not args.guest_hees:
        try:
            claim_state = claim_email_delivery(
                dedupe_subject,
                delivery_state_subject,
                dedupe_content,
                state_scope,
                subject_tmux_target or "",
                exact_once=exact_once,
                producer_display_target=display_target,
            )
        except (OSError, ValueError) as exc:
            print(
                f"Human email exact-once state is unavailable: {exc}", file=sys.stderr
            )
            return 2
        if claim_state == "delivered":
            print("Skipped duplicate human email")
            return 0
        if claim_state == "uncertain":
            print(
                "Human email delivery remains uncertain; refusing replay",
                file=sys.stderr,
            )
            return 1
        email_claimed = True
    smtp_delivery_attempted = False
    try:
        with smtplib.SMTP_SSL(
            host=SMTP_HOST,
            port=SMTP_PORT,
            timeout=30,
            context=ssl_context,
        ) as smtp:
            _ = smtp.login(sender_email, app_password)
            smtp_delivery_attempted = True
            _ = smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError:
        if email_claimed and not smtp_delivery_attempted:
            release_email_delivery(
                dedupe_subject,
                delivery_state_subject,
                dedupe_content,
                state_scope,
                subject_tmux_target or "",
                exact_once=exact_once,
                producer_display_target=display_target,
            )
        elif args.completion_authorization and not smtp_delivery_attempted:
            release_completion_authorization(
                args.completion_authorization, completion_authorization
            )
        if args.guest_hees:
            guest_claim.close()
        if smtp_delivery_attempted:
            print(
                "Email send failed: authentication error after delivery began",
                file=sys.stderr,
            )
            print(
                f"Delivery-uncertain Message-ID: {msg['Message-ID']}", file=sys.stderr
            )
        else:
            print(
                "Authentication failed. Ensure Gmail 2-Step Verification is enabled and use a valid app password.",
                file=sys.stderr,
            )
        return 1
    except (OSError, smtplib.SMTPException) as exc:
        if not smtp_delivery_attempted:
            if email_claimed:
                release_email_delivery(
                    dedupe_subject,
                    delivery_state_subject,
                    dedupe_content,
                    state_scope,
                    subject_tmux_target or "",
                    exact_once=exact_once,
                    producer_display_target=display_target,
                )
            elif args.completion_authorization:
                release_completion_authorization(
                    args.completion_authorization, completion_authorization
                )
            print(f"Email send failed before delivery: {exc}", file=sys.stderr)
            return 1
        print(f"Email send failed: {exc}", file=sys.stderr)
        print(f"Delivery-uncertain Message-ID: {msg['Message-ID']}", file=sys.stderr)
        smtp_uncertain = True

    if args.guest_hees:
        sent_evidence = (
            verify_guest_reply_in_sent(split_settings, msg)
            if split_settings is not None
            else None
        )
        if sent_evidence is None:
            guest_claim.close()
            print(
                f"Guest reply delivery is unverified; Message-ID: {msg['Message-ID']}",
                file=sys.stderr,
            )
            return 1
        try:
            source = fulfill_guest_hees_reply_obligation(
                manager_state_dir(),
                str(msg["In-Reply-To"]),
                str(msg["Message-ID"]),
                sent_evidence.subject_sha256,
                sent_evidence.body_sha256,
            )
        except OSError as exc:
            guest_claim.close()
            print(f"Guest reply evidence could not be recorded: {exc}", file=sys.stderr)
            return 1
        guest_claim.close()
        print(f"Guest reply verified in Sent Mail for {source}")
    elif smtp_uncertain:
        return 1

    if exact_once:
        try:
            mark_exact_once_email_delivered(
                dedupe_subject,
                delivery_state_subject,
                dedupe_content,
                subject_tmux_target or "",
                display_target,
            )
        except (OSError, ValueError) as exc:
            print(
                f"Human email was submitted but its exact-once receipt failed: {exc}",
                file=sys.stderr,
            )
            return 1

    if args.manager_human:
        log_manager_email(subject, state_scope)
        print("Emailed the human")
    else:
        print("Email sent.")
    print(f"Message-ID: {msg['Message-ID']}")
    print_prior_unread_mail(subject_tmux_target, str(msg["Message-ID"]), args.supersedes_message_ids)
    maybe_print_thread_reminder()
    return 0


if __name__ == "__main__":
    exit(main(sys.argv[1:]))
