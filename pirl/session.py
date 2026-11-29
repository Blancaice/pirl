"""Append-only *linear* session journal with a derived model view.

The journal is a JSONL file: the single source of truth for messages,
compaction boundaries, context edits, model switches, and usage. Nothing in it
is ever rewritten; every model request is built by *projecting* the concrete
path of entries that leads to the append head.

Why this shape:

* **One session is one timeline (a chain).** Entries keep ``parentId`` so the
  log is self-validating (``replay()`` catches missing parents), and so a
  future version *could* grow a branch cursor, but pirl never creates a
  sibling: ``_append()`` always parents to the current head. There is no
  ``branch()`` mutation API by design. "Start over from an earlier point" is a
  *file fork* (:func:`fork_session`), which copies the root→entry path into a
  new chain; "drop/replace one message from the view" is a ``context_edit``.
  Both keep every session file a straight line.
* **Journal is append-only.** Compaction does not delete or rewrite messages —
  it appends a ``compaction`` entry that names the first entry to keep
  (``firstKeptEntryId``). The original entries stay on disk and can be
  inspected or replayed.
* **The view is a pure function.** ``build_context()`` derives the message list
  from the recorded entries plus the projection settings frozen in the
  session, so a compaction is reversible by construction.
* **State is a file.** The same JSONL doubles as journal, checkpoint, trace, and
  audit artifact — there is no second store that can drift out of sync.

Reading old history is supported (every ``entry_id`` parameter is read-only),
but writing always continues at the head. ``branch_summary``/``context_edit``
are parsed for compatibility with pi sessions; pirl can produce the latter via
``append_context_edit()`` but never produces the former.

Entry types
-----------
``session``        header (id, cwd, model, version) — first line only
``message``        one chat message
``compaction``     summary + ``firstKeptEntryId`` + ``tokensBefore``
``context_edit``   omit (``replacement: null``) or replace one target entry
``model_change``   model/provider switch, replayed on resume
``usage``          model-attributed usage that is not an assistant message
``projection``     frozen view settings (recorded once per session)
``offload``        one object-externalisation decision (object hash + source)
``tool_call``      one tool dispatch (call id, name, ok, duration, message id)
``migration``      an audited in-memory schema upgrade
``interrupted``    an audited torn-tail repair
"""

from __future__ import annotations

import json
import hashlib
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

from .locking import file_lock
from .redaction import redact_message, redact_text

SESSION_VERSION = 3
CONFIG_DIR_NAME = ".pirl"
SESSIONS_DIR_NAME = "sessions"
COMPACTED_PREFIX = "[COMPACTED]"
# Bumped whenever the derivation of a message from journal bytes changes.
# A session freezes one projection setting set at creation/first resume.
PROJECTION_SCHEMA = 1

# Keys that only exist for local accounting and must never reach the provider.
RUNTIME_ONLY_PREFIX = "_"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def compaction_content(summary: str, kind: str = "summary") -> str:
    """Render a compaction entry exactly the same way every time.

    The request that first carries a compaction and every later replay of that
    entry must produce identical bytes, so both paths go through this function.
    """
    if kind == "fallback":
        return summary.strip()
    return f"{COMPACTED_PREFIX} earlier progress:\n{summary.strip()}"


def _new_id() -> str:
    return uuid.uuid4().hex[:8]


def stable_hash(value: Any) -> str:
    """Hash canonical JSON so replay metadata is independent of formatting."""
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class SessionError(Exception):
    """Raised when a session file cannot be read or is structurally invalid."""


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LoadReport:
    """What a read found on disk, including a repairable torn tail."""

    entries: List[Dict[str, Any]]
    valid_bytes: int = 0
    dropped_bytes: int = 0
    needs_newline: bool = False


class SessionStore:
    """Append-only JSONL persistence for one session file.

    A crash can leave a partially written final record. That is a *torn tail*,
    not corruption: the record was never committed, so it is dropped and the
    repair is recorded as an ``interrupted`` entry by the manager. A malformed
    record anywhere before the tail is real corruption and still raises.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def _lock_path(self) -> Path:
        return self.path.with_name(self.path.name + ".lock")

    def append(self, entry: Mapping[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Serialise appenders so two pirl processes cannot interleave records.
        # ``file_lock`` is advisory and degrades to a no-op where fcntl is
        # unavailable (Windows), matching the previous single-writer default.
        with file_lock(self._lock_path()):
            self._write(entry)

    def append_checked(
        self,
        entry: Mapping[str, Any],
        expected_head: Optional[str],
    ) -> None:
        """Append only if the on-disk head is still the one this manager saw.

        The lock serialises bytes, but a second process would still append from
        a stale ``parentId`` and silently turn the chain into a fork. Verifying
        the head inside the lock turns that into an explicit "reopen" error.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(self._lock_path()):
            last = self._last_entry()
            actual = None if last is None or last.get("type") == "session" else str(last.get("id"))
            expected = str(expected_head) if expected_head is not None else None
            if actual != expected:
                raise SessionError(
                    "session changed on disk "
                    f"(head {actual!r}, expected {expected!r}); reopen before appending"
                )
            self._write(entry)

    def _write(self, entry: Mapping[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _last_entry(self) -> Optional[Dict[str, Any]]:
        """Read only the final record, scanning backwards from the end."""
        if not self.path.exists():
            return None
        with self.path.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            if not size:
                return None
            end = size
            while end > 0:
                handle.seek(end - 1)
                if handle.read(1) == b"\n":
                    end -= 1
                else:
                    break
            if end == 0:
                return None
            start = end
            while start > 0:
                step = min(8192, start)
                handle.seek(start - step)
                block = handle.read(step)
                index = block.rfind(b"\n")
                if index >= 0:
                    start = start - step + index + 1
                    break
                start -= step
            handle.seek(start)
            line = handle.read(end - start)
        parsed = self._parse(line)
        if parsed is None:
            raise SessionError("session tail is not valid JSON")
        return parsed

    def load(self) -> List[Dict[str, Any]]:
        return self.load_report().entries

    def load_report(self, *, repair: bool = False) -> LoadReport:
        """Parse the file, tolerating only a torn final record.

        With ``repair=True`` the read and the truncate/normalize step happen
        under one lock, so a loader cannot mistake another process's in-flight
        append for a torn tail and cut it off.
        """
        if not self.path.exists():
            return LoadReport([])
        with file_lock(self._lock_path()):
            report = self._parse_bytes(self.path.read_bytes())
            if repair:
                if report.dropped_bytes:
                    with self.path.open("r+b") as handle:
                        handle.truncate(report.valid_bytes)
                elif report.needs_newline:
                    with self.path.open("ab") as handle:
                        handle.write(b"\n")
            return report

    def _parse_bytes(self, data: bytes) -> LoadReport:
        if not data:
            return LoadReport([], valid_bytes=0)

        entries: List[Dict[str, Any]] = []
        dropped = 0
        needs_newline = False
        valid_end = data.rfind(b"\n") + 1

        # Bytes after the last newline: either nothing, a complete record that
        # lost its terminator, or a torn write. Only the last two are possible.
        tail_entry: Optional[Dict[str, Any]] = None
        if valid_end < len(data):
            tail = data[valid_end:]
            parsed = self._parse(tail)
            if parsed is None:
                dropped = len(data) - valid_end
            else:
                tail_entry = parsed
                valid_end = len(data)
                needs_newline = True

        for number, line in enumerate(data[:valid_end].split(b"\n"), start=1):
            if not line.strip():
                continue
            parsed = self._parse(line)
            if parsed is None:
                raise SessionError(
                    f"invalid session line {number}: {line[:120].decode('utf-8', 'replace')}"
                )
            entries.append(parsed)
        if tail_entry is not None:
            entries.append(tail_entry)
        return LoadReport(
            entries,
            valid_bytes=valid_end,
            dropped_bytes=dropped,
            needs_newline=needs_newline,
        )

    @staticmethod
    def _parse(raw: bytes) -> Optional[Dict[str, Any]]:
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def sync(self) -> None:
        """Flush the journal to stable storage (a durability barrier).

        Appends are small and immediately closed, so this only pays the fsync
        cost at explicit barriers (one per agent step), not per entry.
        """
        if not self.path.exists():
            return
        descriptor = os.open(self.path, os.O_RDWR)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

def default_session_path(workspace: str | Path, session_id: Optional[str] = None) -> Path:
    """``<cwd>/.pirl/sessions/<timestamp>_<id>.jsonl``."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    sid = session_id or uuid.uuid4().hex[:8]
    return Path(workspace) / CONFIG_DIR_NAME / SESSIONS_DIR_NAME / f"{stamp}_{sid}.jsonl"


def latest_session_path(workspace: str | Path) -> Optional[Path]:
    root = Path(workspace) / CONFIG_DIR_NAME / SESSIONS_DIR_NAME
    if not root.is_dir():
        return None
    files = sorted(root.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


# ---------------------------------------------------------------------------
# Projection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProjectedEntry:
    """One journal entry plus the messages it contributes to the model view."""

    entry: Dict[str, Any]
    messages: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def id(self) -> str:
        return str(self.entry.get("id", ""))


def _apply_edit(message: Mapping[str, Any], edit: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """Return the replacement message, or ``None`` when the target is omitted."""
    replacement = edit.get("replacement")
    if replacement is None:
        return None
    if not isinstance(replacement, Mapping):
        replacement = {"content": str(replacement)}
    updated = dict(message)
    if "content" in replacement:
        updated["content"] = replacement["content"]
    return updated


def entry_messages(
    entry: Mapping[str, Any],
    edit: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Map one session entry to the messages it contributes to the model view."""
    kind = str(entry.get("type", ""))

    if kind == "message":
        message = entry.get("message")
        if not isinstance(message, Mapping):
            return []
        message = dict(message)
        if edit is not None:
            replaced = _apply_edit(message, edit)
            return [replaced] if replaced is not None else []
        return [message]

    if kind == "compaction":
        if edit is not None and edit.get("replacement") is None:
            return []
        return [{
            "role": "user",
            "content": compaction_content(
                str(entry.get("summary", "")), str(entry.get("kind", "summary"))
            ),
        }]

    if kind == "branch_summary":
        summary = str(entry.get("summary", "")).strip()
        return [{"role": "user", "content": f"[BRANCH SUMMARY]\n{summary}"}]

    # context_edit / model_change / usage / custom carry no model context.
    return []


def strip_runtime_keys(messages: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Drop local-only keys (``_usage`` etc.) before sending a request."""
    return [
        {
            key: value
            for key, value in message.items()
            if not str(key).startswith(RUNTIME_ONLY_PREFIX)
        }
        for message in messages
    ]


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------


class SessionManager:
    """Owns one append-only journal and derives the model view from it."""

    def __init__(
        self,
        store: Optional[SessionStore] = None,
        *,
        cwd: Optional[str | Path] = None,
        model: str = "",
        provider: str = "",
        entries: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self.store = (
            store
            if store is None or isinstance(store, SessionStore)
            else SessionStore(store)
        )
        self._head_id: Optional[str] = None
        report: Optional[LoadReport] = None
        if entries is None:
            if self.store is not None:
                report = self.store.load_report(repair=True)
                entries = report.entries
            else:
                entries = []
        self.entries = list(entries or [])

        # A torn final record was never committed. ``repair=True`` dropped it;
        # the ``interrupted`` entry appended below records that it happened.

        self.version = SESSION_VERSION
        self._ids_are_virtual = False
        migrated_from = None
        if self.entries:
            header = self.entries[0]
            if header.get("type") != "session":
                raise SessionError("session file must start with a session header")
            self.cwd = str(header.get("cwd", cwd or ""))
            self.model = str(header.get("model", model))
            self.provider = str(header.get("provider", provider))
            self.session_id = str(header.get("id", ""))
            migrated_from = self._migrate_entries(header)
            # v1 records have no ids on disk; they were assigned in memory. The
            # file's physical head cannot be verified until it is rewritten, so
            # appends fall back to the raw (locked) path for such a session.
            self._ids_are_virtual = migrated_from is not None and migrated_from < 2
            chain = [entry for entry in self.entries if entry.get("type") != "session"]
            self._head_id = chain[-1].get("id") if chain else None
        else:
            self.cwd = str(cwd or "")
            self.model = model
            self.provider = provider
            self.session_id = uuid.uuid4().hex[:8]
            self._append(
                {
                    "type": "session",
                    "version": SESSION_VERSION,
                    "id": self.session_id,
                    "timestamp": now_iso(),
                    "cwd": self.cwd,
                    "model": model,
                    "provider": provider,
                },
                header=True,
            )

        if report is not None and report.dropped_bytes:
            self._append(
                {
                    "type": "interrupted",
                    "reason": "torn journal tail",
                    "droppedBytes": int(report.dropped_bytes),
                }
            )

        if migrated_from is not None and migrated_from < SESSION_VERSION:
            already = any(
                entry.get("type") == "migration"
                and entry.get("toVersion") == SESSION_VERSION
                for entry in self.entries
            )
            if not already:
                self._append(
                    {
                        "type": "migration",
                        "fromVersion": int(migrated_from),
                        "toVersion": SESSION_VERSION,
                    }
                )

    # -- construction ----------------------------------------------------

    def _migrate_entries(self, header: Dict[str, Any]) -> Optional[int]:
        """Validate the header version and migrate older shapes in memory.

        Returns the version the file was written with, or ``None`` when it is
        already current. Unknown *newer* versions are refused rather than
        silently downgraded. Migrations are deterministic, so re-running one on
        the same bytes produces the same ids and no duplicate marker.
        """
        from_version = int(header.get("version", 1) or 1)
        if from_version > SESSION_VERSION:
            raise SessionError(
                f"unsupported session version {from_version}; "
                f"this build supports up to {SESSION_VERSION}"
            )
        if from_version >= SESSION_VERSION:
            return None
        if from_version < 2:
            self._assign_linear_ids()
        header["version"] = SESSION_VERSION
        return from_version

    def _assign_linear_ids(self) -> None:
        """Give v1 (linear, no ids) entries deterministic ids and a parent chain."""
        previous: Optional[str] = None
        used = {str(entry.get("id")) for entry in self.entries if entry.get("id")}
        for index, entry in enumerate(self.entries):
            if entry.get("type") == "session":
                continue
            if not entry.get("id"):
                seed = f"{index}:{json.dumps(entry, ensure_ascii=False, sort_keys=True)}"
                candidate = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8]
                while candidate in used:
                    candidate = hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:8]
                entry["id"] = candidate
            used.add(str(entry["id"]))
            if "parentId" not in entry:
                entry["parentId"] = previous
            previous = str(entry["id"])

    @classmethod
    def open(cls, path: str | Path, **kwargs: Any) -> "SessionManager":
        # Let __init__ load so a torn tail is repaired/recorded on open.
        return cls(SessionStore(path), **kwargs)

    @classmethod
    def create(cls, path: str | Path, **kwargs: Any) -> "SessionManager":
        path = Path(path)
        if path.exists():
            raise SessionError(f"session file already exists: {path}")
        return cls(SessionStore(path), **kwargs)

    # -- append ----------------------------------------------------------

    def _append(self, entry: Dict[str, Any], *, header: bool = False) -> Dict[str, Any]:
        if header:
            # The header is metadata, not part of the entry chain: it has no
            # parent and is never a parent. Entries form one straight line.
            if self.store is not None:
                self.store.append(entry)
            self.entries.append(entry)
            return entry
        entry = {"id": _new_id(), "parentId": self._head_id, **entry}
        entry.setdefault("timestamp", now_iso())
        if self.store is not None:
            # Fails loudly if another process advanced the file since we loaded.
            # (A freshly migrated v1 file has only in-memory ids; skip the check
            # until it is rewritten.)
            if self._ids_are_virtual:
                self.store.append(entry)
            else:
                self.store.append_checked(entry, self._head_id)
        self.entries.append(entry)
        if entry.get("id"):
            self._head_id = entry["id"]
        return entry

    def append_message(self, message: Mapping[str, Any], usage: Mapping[str, int] | None = None) -> Dict[str, Any]:
        stored = redact_message(message)
        if usage is not None:
            stored["_usage"] = dict(usage)
        return self._append({"type": "message", "message": stored})

    def append_compaction(
        self,
        summary: str,
        first_kept_entry_id: str,
        tokens_before: int = 0,
        *,
        details: Mapping[str, Any] | None = None,
        usage: Mapping[str, int] | None = None,
        previous_summary_used: bool = False,
        kind: str = "summary",
        summarized_entry_ids: Iterable[str] | None = None,
    ) -> Dict[str, Any]:
        return self._append(
            {
                "type": "compaction",
                "kind": kind,
                "summary": redact_text(summary),
                "firstKeptEntryId": first_kept_entry_id,
                "tokensBefore": int(tokens_before),
                "details": dict(details or {}),
                "usage": dict(usage or {}),
                "previousSummaryUsed": bool(previous_summary_used),
                # Which entries this summary covered. ``firstKeptEntryId`` says
                # where the tail starts; this says what was actually distilled.
                "summarizedEntryIds": [str(i) for i in (summarized_entry_ids or [])],
            }
        )

    def append_context_edit(self, target_id: str, replacement: Any = None) -> Dict[str, Any]:
        return self._append(
            {"type": "context_edit", "targetId": str(target_id), "replacement": replacement}
        )

    def append_model_change(self, provider: str, model_id: str) -> Dict[str, Any]:
        self.model = model_id
        self.provider = provider
        return self._append(
            {"type": "model_change", "provider": provider, "modelId": model_id}
        )

    def append_usage(self, kind: str, usage: Mapping[str, int], *, provider: str = "", model: str = "") -> Dict[str, Any]:
        return self._append(
            {
                "type": "usage",
                "kind": kind,
                "provider": provider or self.provider,
                "model": model or self.model,
                "usage": dict(usage),
            }
        )

    def append_runtime_identity(self, identity: Mapping[str, Any]) -> Dict[str, Any]:
        """Record the immutable runtime contract used by a run."""
        return self._append({"type": "runtime_identity", "identity": dict(identity)})

    def append_run_start(self, run_id: str, identity: Mapping[str, Any]) -> Dict[str, Any]:
        """Record per-run inputs without changing the session header."""
        return self._append({"type": "run_start", "runId": str(run_id), "identity": dict(identity)})

    def append_projection(self, settings: Mapping[str, Any]) -> Dict[str, Any]:
        """Freeze the view settings used to derive messages for this session.

        Rendering a message must not depend on the *current* config, because
        that would change bytes that were already sent (and break prompt
        caching). The first record on the chain wins; later runs reuse it.
        """
        return self._append(
            {"type": "projection", "schema": PROJECTION_SCHEMA, "settings": dict(settings)}
        )

    def projection_settings(self, entry_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """The session's frozen view settings, or ``None`` for a legacy file."""
        for entry in self.ancestry(entry_id):
            if entry.get("type") == "projection":
                return dict(entry.get("settings") or {})
        return None

    def sync(self) -> None:
        """Durability barrier for everything appended so far."""
        if self.store is not None:
            self.store.sync()

    def append_model_request(
        self,
        step: int,
        request_hash: str,
        tool_schema_hash: str,
        messages: Iterable[Mapping[str, Any]] = (),
        *,
        base_request_id: Optional[str] = None,
        appended: Optional[Iterable[Mapping[str, Any]]] = None,
        params: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Record the request and a hash of the exact bytes stored on disk.

        ``requestHash`` identifies the bytes handed to the provider;
        ``storedHash`` hashes the redacted copy in this entry so a replay can
        verify the log without the original secret. They differ if and only if
        redaction changed the request (also flagged by ``redacted``).

        When the request is a strict extension of an earlier one, pass the
        earlier entry id as ``base_request_id`` and only the new tail as
        ``appended``: the journal grows linearly instead of rewriting the whole
        history every step. ``messages`` is still the full list (used for the
        hash and for validation).
        """
        full = [redact_message(message) for message in messages]
        stored_hash = stable_hash(full)
        entry: Dict[str, Any] = {
            "type": "model_request", "step": int(step),
            "requestHash": str(request_hash), "toolSchemaHash": str(tool_schema_hash),
            "storedHash": stored_hash,
            "redacted": stored_hash != str(request_hash),
            "messageCount": len(full),
            "params": dict(params or {}),
        }
        if base_request_id is not None and appended is not None:
            entry["base"] = str(base_request_id)
            entry["appended"] = [redact_message(message) for message in appended]
        else:
            entry["messages"] = full
        return self._append(entry)

    def append_tool_call(
        self,
        call_id: str,
        name: str,
        *,
        ok: bool,
        duration_ms: float = 0.0,
        message_id: str = "",
    ) -> Dict[str, Any]:
        """Record one tool dispatch as an event, not just as provider messages."""
        return self._append(
            {
                "type": "tool_call",
                "callId": str(call_id),
                "name": str(name),
                "ok": bool(ok),
                "durationMs": round(float(duration_ms), 3),
                "messageId": str(message_id),
            }
        )

    def append_model_error(self, error: str) -> Dict[str, Any]:
        return self._append({"type": "model_error", "error": redact_text(str(error)[:2000])})

    def append_offload(self, object_hash: str, chars: int, source: str = "") -> Dict[str, Any]:
        """Record an externalisation decision as a first-class event.

        The object store itself only holds ``sha256 -> text``; this entry is the
        reference that makes the blob alive for auditing and GC.
        """
        digest = str(object_hash).split("sha256:")[-1]
        return self._append(
            {
                "type": "offload",
                "object": f"sha256:{digest}",
                "chars": int(chars),
                "source": str(source),
            }
        )

    def import_messages(self, messages: Iterable[Mapping[str, Any]]) -> None:
        for message in messages:
            self.append_message(message)

    # -- derived views ---------------------------------------------------

    @property
    def head_id(self) -> Optional[str]:
        return self._head_id

    def ancestry(self, entry_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Entries from the header to ``entry_id`` (default: the head).

        Read-only. Passing an old entry id inspects history; it does not make
        that entry the write target. Writes always continue at the head, so a
        session file stays a single chain.
        """
        if not self.entries:
            return []
        index = {str(e.get("id", "")): e for e in self.entries if e.get("id")}
        if entry_id is None:
            current = self.entries[-1] if self._head_id is None else index.get(self._head_id)
        else:
            current = index.get(str(entry_id))
            if current is None:
                raise SessionError(f"unknown session entry: {entry_id!r}")

        path: List[Dict[str, Any]] = []
        seen = set()
        while current is not None:
            current_id = str(current.get("id", ""))
            if current_id in seen:  # defensive: corrupt parent cycle
                break
            seen.add(current_id)
            path.append(current)
            parent_id = current.get("parentId")
            current = index.get(str(parent_id)) if parent_id else None
        path.reverse()
        header = self.entries[0]
        if path and path[0].get("type") != "session":
            path.insert(0, header)
        return path

    def projection(self, entry_id: Optional[str] = None) -> List[ProjectedEntry]:
        """Apply compaction boundaries and context edits to the chain."""
        path = self.ancestry(entry_id)
        index_by_id = {
            str(entry.get("id", "")): position for position, entry in enumerate(path)
        }

        edits: Dict[str, Dict[str, Any]] = {}
        for entry in path:
            if entry.get("type") == "context_edit":
                edits[str(entry.get("targetId", ""))] = entry

        compaction_index = -1
        for position, entry in enumerate(path):
            if entry.get("type") == "compaction":
                compaction_index = position

        selected = path
        if compaction_index >= 0:
            compaction = path[compaction_index]
            kept_index = index_by_id.get(str(compaction.get("firstKeptEntryId", "")), -1)
            # A boundary that points at an older compaction resolves to *that*
            # compaction's own boundary, so retained messages get re-summarized
            # and superseded notes never accumulate.
            while 0 <= kept_index < compaction_index and path[kept_index].get("type") == "compaction":
                inner = index_by_id.get(str(path[kept_index].get("firstKeptEntryId", "")), -1)
                if inner < 0 or inner >= kept_index:
                    kept_index = -1
                    break
                kept_index = inner
            if 0 <= kept_index <= compaction_index:
                retained = path[kept_index:compaction_index] + path[compaction_index + 1:]
            elif kept_index > compaction_index:
                retained = path[kept_index:]
            else:
                retained = path[compaction_index + 1:]
            selected = [compaction] + [
                entry for entry in retained if entry.get("type") != "compaction"
            ]
            # The stable system prefix is never summarized away: keep the first
            # system message of the branch byte-identical across compactions.
            lead = next(
                (
                    entry
                    for entry in path[:compaction_index]
                    if entry.get("type") == "message"
                    and str((entry.get("message") or {}).get("role", "")) == "system"
                ),
                None,
            )
            if lead is not None and all(entry.get("id") != lead.get("id") for entry in selected):
                selected = [lead] + selected

        projected: List[ProjectedEntry] = []
        for entry in selected:
            edit = edits.get(str(entry.get("id", ""))) if entry.get("type") == "message" else None
            projected.append(ProjectedEntry(entry=entry, messages=entry_messages(entry, edit)))
        return projected

    def build_context(self, entry_id: Optional[str] = None) -> List[Dict[str, Any]]:
        messages: List[Dict[str, Any]] = []
        for projected in self.projection(entry_id):
            messages.extend(projected.messages)
        return messages

    def message_owners(self, entry_id: Optional[str] = None) -> List[str]:
        """Entry id for each message index in :meth:`build_context`."""
        owners: List[str] = []
        for projected in self.projection(entry_id):
            owners.extend([projected.id] * len(projected.messages))
        return owners

    def compactions(self, entry_id: Optional[str] = None) -> List[Dict[str, Any]]:
        return [e for e in self.ancestry(entry_id) if e.get("type") == "compaction"]

    def latest_model_request(self, entry_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        for entry in reversed(self.ancestry(entry_id)):
            if entry.get("type") == "model_request":
                return entry
        return None

    def request_messages(self, entry: Mapping[str, Any]) -> List[Dict[str, Any]]:
        """Expand a (possibly delta-encoded) ``model_request`` back to messages.

        New entries store ``base`` + ``appended``; older entries store the full
        ``messages`` list. Both expand to the same redacted byte sequence.
        """
        if "messages" in entry:
            return list(entry.get("messages") or [])
        index = {str(item.get("id", "")): item for item in self.entries if item.get("id")}
        chunks: List[List[Dict[str, Any]]] = []
        seen: set[str] = set()
        current: Optional[Mapping[str, Any]] = entry
        while current is not None and "messages" not in current:
            current_id = str(current.get("id", ""))
            if current_id in seen:  # defensive: corrupt base cycle
                break
            seen.add(current_id)
            chunks.append(list(current.get("appended") or []))
            base = current.get("base")
            current = index.get(str(base)) if base else None
        prefix = list(current.get("messages") or []) if current is not None else []
        for chunk in reversed(chunks):
            prefix.extend(chunk)
        return prefix

    def latest_compaction(self, entry_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Newest compaction on the chain, used to continue its summary."""
        for entry in reversed(self.ancestry(entry_id)):
            if entry.get("type") == "compaction":
                return entry
        return None

    def last_model(self, entry_id: Optional[str] = None) -> str:
        model = self.model
        for entry in self.ancestry(entry_id):
            if entry.get("type") == "model_change":
                model = str(entry.get("modelId", model))
            elif entry.get("type") == "message":
                message = entry.get("message") or {}
                if message.get("role") == "assistant" and message.get("model"):
                    model = str(message["model"])
        return model

    # -- audit -----------------------------------------------------------

    def identity(self) -> Dict[str, Any]:
        """Facts that make a journal replay safe (or not)."""
        runtime = {}
        for entry in self.ancestry():
            if entry.get("type") == "runtime_identity":
                runtime = dict(entry.get("identity") or {})
        return {
            "session_id": self.session_id,
            "cwd": self.cwd,
            "model": self.last_model(),
            "entries": len(self.entries),
            "version": self.version,
            "head_id": self._head_id,
            "runtime": runtime,
        }

    def replay(self, entry_id: Optional[str] = None) -> Dict[str, Any]:
        """Validate the journal's causal chain and return replay metadata.

        Replay is intentionally read-only. It does not call the provider or
        execute tools; it proves that the recorded chain is structurally
        replayable, that each logged request still hashes to ``storedHash``,
        and exposes the request hashes for an external replayer to compare.
        """
        path = self.ancestry(entry_id)
        errors: List[str] = []
        seen: set[str] = set()
        calls: set[str] = set()
        requests: List[Dict[str, Any]] = []
        for entry in path:
            current_id = str(entry.get("id", ""))
            if current_id in seen:
                errors.append(f"duplicate entry id: {current_id}")
            if current_id:
                seen.add(current_id)
            parent = entry.get("parentId")
            if parent is not None and str(parent) not in seen:
                errors.append(f"missing parent for entry: {current_id}")
            if entry.get("type") == "model_request":
                base = entry.get("base")
                if base is not None and str(base) not in seen:
                    errors.append(
                        f"model_request {current_id}: base entry not found before it: {base}"
                    )
                expanded = self.request_messages(entry)
                recorded = entry.get("storedHash")
                if recorded is not None and stable_hash(expanded) != str(recorded):
                    errors.append(
                        f"model_request {current_id}: storedHash does not match logged messages"
                    )
                if "messageCount" in entry and len(expanded) != int(entry["messageCount"]):
                    errors.append(
                        f"model_request {current_id}: messageCount does not match expanded request"
                    )
                requests.append({**dict(entry), "messages": expanded})
            message = entry.get("message") or {}
            for call in message.get("tool_calls") or []:
                call_id = str(call.get("id", ""))
                if call_id:
                    calls.add(call_id)
            if message.get("role") == "tool":
                call_id = str(message.get("tool_call_id", ""))
                if call_id and call_id not in calls:
                    errors.append(f"tool result has no preceding call: {call_id}")
        return {
            "ok": not errors,
            "errors": errors,
            "messages": self.build_context(entry_id),
            "requests": requests,
            "redactedRequests": sum(1 for request in requests if request.get("redacted")),
            "identity": self.identity(),
        }

    # -- fork ------------------------------------------------------------

    def fork(
        self,
        target_path: str | Path,
        entry_id: Optional[str] = None,
        *,
        session_id: Optional[str] = None,
    ) -> "SessionManager":
        """Copy the root→entry path into a new session file (a new chain).

        This is how pirl "rewinds": the old timeline is untouched, and the new
        file continues from the chosen entry as a straight parent chain.
        """
        return fork_session(self, target_path, entry_id=entry_id, session_id=session_id)

    def stats(self) -> Dict[str, Any]:
        kinds: Dict[str, int] = {}
        for entry in self.entries:
            kind = str(entry.get("type", "?"))
            kinds[kind] = kinds.get(kind, 0) + 1
        return {
            "entries": len(self.entries),
            "kinds": kinds,
            "compactions": kinds.get("compaction", 0),
            "context_edits": kinds.get("context_edit", 0),
            "path": str(self.store.path) if self.store is not None else "",
        }


def fork_session(
    source: SessionManager,
    target_path: str | Path,
    entry_id: Optional[str] = None,
    *,
    session_id: Optional[str] = None,
) -> SessionManager:
    """Write the root→``entry_id`` path as a new, independent session chain.

    The source file is never modified. The new header gets a fresh session id
    and records ``parentSession`` so the fork is auditable. Entry ids and
    parent ids are preserved, so ``context_edit`` targets and compaction
    boundaries still resolve inside the fork.
    """
    path = source.ancestry(entry_id)
    if not path or path[0].get("type") != "session":
        raise SessionError("cannot fork a session without a header")
    target = Path(target_path)
    if target.exists():
        raise SessionError(f"session file already exists: {target}")
    header = dict(path[0])
    header["id"] = session_id or uuid.uuid4().hex[:8]
    header["timestamp"] = now_iso()
    if source.store is not None:
        header["parentSession"] = str(source.store.path)
    store = SessionStore(target)
    store.append(header)
    for entry in path[1:]:
        store.append(entry)
    store.sync()
    return SessionManager(store)
