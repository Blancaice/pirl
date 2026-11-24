"""Skill lifecycle state machine, sidecar registry, and version pinning (B1/B2).

Four states, carried by *directories* (activation == moving files, simplest and
most auditable):

    draft ──验证通过──▶ candidate ──人工激活──▶ active ──退化/闲置──▶ retired
       └─验证失败→ 丢弃

Directory layout (``~/.pirl/skills/`` by default)::

    skills/
    ├── active/          # only this directory feeds <available_skills>
    ├── candidate/       # awaiting human activation
    ├── retired/         # retired, never loaded
    ├── failed/          # rejected proposals, kept for post-mortem
    ├── evaluator/       # evaluator-owned acceptance cases (never written by the loop)
    ├── versions/        # immutable snapshots: versions/<name>/v<N>/ + v<N>.json
    └── skill-registry.json   # sidecar registry (status + utility stats + pin)

Skill *files* stay immutable; state and statistics live in the sidecar registry.
Every promotion snapshots the exact bytes into ``versions/`` and records a
SHA-256 digest. Activation re-checks that digest, so what runs is what was
verified; ``rollback`` restores an earlier snapshot by number.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import MISSING, asdict, dataclass, field, fields, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .plugins.skills import CONFIG_DIR_NAME
from .locking import file_lock
from .proposal import CaseSpec
from .skill_audit import AuditReport, UnsafeSkillError, audit_skill, skill_digest

STATUS_DRAFT = "draft"
STATUS_CANDIDATE = "candidate"
STATUS_ACTIVE = "active"
STATUS_RETIRED = "retired"

ALL_STATUSES = (STATUS_DRAFT, STATUS_CANDIDATE, STATUS_ACTIVE, STATUS_RETIRED)


class SkillIntegrityError(RuntimeError):
    """The bytes on disk no longer match the digest recorded at promotion."""


def now_iso() -> str:
    """Current UTC time as an ISO-8601 string (registry timestamps)."""
    return datetime.now(timezone.utc).isoformat()


@dataclass
class SkillRecord:
    """A registry entry: lifecycle state + utility statistics + version pin.

    The utility stats follow the MemRL "Q-value" idea: ``retrievals`` counts how
    often the skill was pulled into a prompt, ``adoptions`` how often the skill
    was adopted (used) at all, ``failures`` the subset of those adoptions where
    the task failed.

    The pin fields make "verified" a durable property of exact bytes:
    ``version`` + ``digest`` identify the snapshot in ``versions/`` that was
    verified, ``verified_cases`` records which acceptance cases it passed (the
    regression baseline), and ``previous_version`` keeps the rollback target.
    """

    name: str
    status: str  # draft | candidate | active | retired
    created_at: str
    version: int = 1  # +1 on every revise
    # --- version pinning / verification evidence ---
    digest: str = ""  # sha256 of the verified skill tree
    verified_at: str = ""
    verified_cases: List[str] = field(default_factory=list)  # case digests
    audit_digest: str = ""
    audit_findings: List[str] = field(default_factory=list)
    previous_version: int = 0
    pinned_at: str = ""
    rolled_back_from: int = 0
    # --- utility stats ---
    retrievals: int = 0  # times recalled into the prompt
    adoptions: int = 0  # compatibility alias for explicit applications
    failures: int = 0  # compatibility alias for explicit application failures
    applications: int = 0
    application_successes: int = 0
    application_failures: int = 0
    unknown_outcomes: int = 0
    # --- audit ---
    reviewer: str = ""
    activate_reason: str = ""
    # --- extensions (not in the design's dataclass, added for bookkeeping) ---
    reject_reason: str = ""
    activated_at: str = ""
    retired_at: str = ""
    retire_reason: str = ""

    @property
    def success_rate(self) -> float:
        """Explicit-application success rate; unknown outcomes are excluded."""
        observed = self.application_successes + self.application_failures
        # Read old registries written before explicit application metrics.
        if observed == 0 and self.adoptions:
            observed = self.adoptions
            return (self.adoptions - self.failures) / observed
        if observed == 0:
            return 1.0
        return self.application_successes / observed


_FIELD_NAMES = [f.name for f in fields(SkillRecord)]


def _record_from_dict(payload: dict) -> SkillRecord:
    """Build a :class:`SkillRecord` from a registry dict, tolerating missing keys."""
    kwargs: Dict[str, object] = {}
    for f in fields(SkillRecord):
        if f.name in payload:
            kwargs[f.name] = payload[f.name]
        elif f.default is not MISSING:
            kwargs[f.name] = f.default
        elif f.default_factory is not MISSING:  # pragma: no cover - no factories today
            kwargs[f.name] = f.default_factory()
        else:
            kwargs[f.name] = ""  # required fields (name/status/created_at) fallback
    return SkillRecord(**kwargs)


def default_store_root() -> Path:
    """Default skills store root: ``$PIRL_SKILLS_ROOT`` or ``~/.pirl/skills``.

    The env override exists so an evaluation run (or a test harness) can point
    the store at a throwaway directory instead of the user's real skill pool.
    """
    override = os.environ.get("PIRL_SKILLS_ROOT", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / CONFIG_DIR_NAME / "skills"


class SkillStore:
    """Owns the skills directory layout, the sidecar registry, and the pins."""

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root) if root is not None else default_store_root()
        self.active_dir = self.root / "active"
        self.candidate_dir = self.root / "candidate"
        self.retired_dir = self.root / "retired"
        self.failed_dir = self.root / "failed"
        self.evaluator_dir = self.root / "evaluator"
        self.versions_dir = self.root / "versions"
        self.registry_path = self.root / "skill-registry.json"
        self.init()

    # ------------------------------------------------------------------ #
    # Setup
    # ------------------------------------------------------------------ #

    def init(self) -> None:
        """Create the directory layout and an empty registry if missing."""
        for directory in (
            self.active_dir,
            self.candidate_dir,
            self.retired_dir,
            self.failed_dir,
            self.evaluator_dir,
            self.versions_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        if not self.registry_path.exists():
            self._write_registry({})

    # ------------------------------------------------------------------ #
    # Registry persistence
    # ------------------------------------------------------------------ #

    def _read_registry(self) -> Dict[str, SkillRecord]:
        if not self.registry_path.exists():
            return {}
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        skills = data.get("skills", {}) if isinstance(data, dict) else {}
        if not isinstance(skills, dict):
            return {}
        records: Dict[str, SkillRecord] = {}
        for name, payload in skills.items():
            if isinstance(payload, dict):
                records[str(name)] = _record_from_dict(payload)
        return records

    def _write_registry(self, records: Dict[str, SkillRecord]) -> None:
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"skills": {name: asdict(rec) for name, rec in sorted(records.items())}}
        tmp = self.registry_path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        os.replace(tmp, self.registry_path)

    def _upsert(self, record: SkillRecord) -> None:
        # Read-modify-write under a lock: two processes updating different
        # skills at the same time must not drop one of the updates.
        with file_lock(self.root / ".registry.lock"):
            records = self._read_registry()
            records[record.name] = record
            self._write_registry(records)

    # ------------------------------------------------------------------ #
    # Read access
    # ------------------------------------------------------------------ #

    def get(self, name: str) -> Optional[SkillRecord]:
        return self._read_registry().get(name)

    def records(self, status: Optional[str] = None) -> List[SkillRecord]:
        records = list(self._read_registry().values())
        if status is not None:
            records = [r for r in records if r.status == status]
        return records

    # ------------------------------------------------------------------ #
    # Version snapshots + integrity
    # ------------------------------------------------------------------ #

    def _snapshot_version(
        self,
        name: str,
        version: int,
        src_dir: str | Path,
        *,
        cases: Sequence[CaseSpec] = (),
        audit: Optional[AuditReport] = None,
        evaluation: Any = None,
        source: str = "",
    ) -> Dict[str, Any]:
        """Copy a verified skill tree into ``versions/<name>/v<N>/``.

        The manifest lives beside the snapshot (``v<N>.json``) so it is not part
        of the digest and cannot be edited by a skill that modifies its own tree.
        """
        src = Path(src_dir)
        dest = self.versions_dir / name / f"v{version}"
        if dest.exists():
            shutil.rmtree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dest)
        manifest = {
            "name": name,
            "version": version,
            "digest": skill_digest(dest),
            "created_at": now_iso(),
            "source": source,
            "audit_digest": audit.digest if audit is not None else "",
            "audit_findings": audit.summary() if audit is not None else [],
            "cases": [
                {"input": case.input, "expected": case.expected} for case in cases
            ],
            # Evidence, not decoration: this is what the promotion gate saw.
            "evaluation": (
                evaluation.to_dict()
                if evaluation is not None and hasattr(evaluation, "to_dict")
                else None
            ),
        }
        manifest_path = self.versions_dir / name / f"v{version}.json"
        temporary = manifest_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, manifest_path)
        return manifest

    def version_manifest(self, name: str, version: int) -> Optional[Dict[str, Any]]:
        path = self.versions_dir / name / f"v{int(version)}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def version_manifests(self, name: str) -> List[Dict[str, Any]]:
        """All recorded snapshots for ``name``, oldest first."""
        directory = self.versions_dir / name
        if not directory.is_dir():
            return []
        manifests: List[Dict[str, Any]] = []
        for path in directory.glob("v*.json"):
            try:
                version = int(path.stem[1:])
            except ValueError:
                continue
            manifest = self.version_manifest(name, version)
            if manifest is not None:
                manifests.append(manifest)
        return sorted(manifests, key=lambda item: int(item.get("version", 0)))

    def verify_integrity(self, name: str) -> Tuple[bool, str]:
        """Compare the live directory with the digest pinned in the registry."""
        record = self.get(name)
        if record is None:
            return False, f"no registry record for {name!r}"
        directory = None
        for candidate in (
            self.active_dir / name,
            self.candidate_dir / name,
        ):
            if candidate.is_dir():
                directory = candidate
                break
        if directory is None:
            return False, f"skill directory for {name!r} is missing"
        if not record.digest:
            return True, "no pinned digest (legacy record)"
        actual = skill_digest(directory)
        if actual != record.digest:
            return (
                False,
                f"digest mismatch for {name!r}: registry {record.digest[:12]}… "
                f"!= disk {actual[:12]}…",
            )
        return True, ""

    def pinned(self, name: str) -> Tuple[int, str]:
        """(version, digest) currently pinned for a skill; (0, "") if unknown."""
        record = self.get(name)
        if record is None:
            return 0, ""
        return record.version, record.digest

    # ------------------------------------------------------------------ #
    # Lifecycle transitions
    # ------------------------------------------------------------------ #

    def promote_to_candidate(
        self,
        proposal,
        src_dir: str | Path,
        *,
        cases: Sequence[CaseSpec] = (),
        audit: Optional[AuditReport] = None,
        evaluation: Any = None,
    ) -> SkillRecord:
        """Move a *verified* proposal dir into ``candidate/<name>/``.

        ``src_dir`` is typically a temporary draft dir that has already passed
        the verification gate. A re-proposal of an existing skill bumps the
        version (revise) and keeps the active version as the regression /
        rollback baseline.

        The tree is snapshotted into ``versions/<name>/v<N>/`` and its digest is
        recorded, so later tampering is detectable and ``rollback`` can restore
        the exact bytes.
        """
        self.init()
        src = Path(src_dir)
        report = audit if audit is not None else audit_skill(src)
        if not report.passed:
            raise UnsafeSkillError(report)

        existing = self.get(proposal.name)
        version = 1
        previous = 0
        if existing is not None:
            version = existing.version + 1
            previous = (
                existing.version
                if existing.status in (STATUS_ACTIVE, STATUS_RETIRED)
                else existing.previous_version
            )

        manifest = self._snapshot_version(
            proposal.name,
            version,
            src,
            cases=cases,
            audit=report,
            evaluation=evaluation,
            source="revise" if existing is not None else "proposal",
        )

        dest = self.candidate_dir / proposal.name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.move(str(src), str(dest))

        record = SkillRecord(
            name=proposal.name,
            status=STATUS_CANDIDATE,
            created_at=existing.created_at if existing else now_iso(),
            version=version,
            previous_version=previous,
            digest=manifest["digest"],
            verified_at=now_iso(),
            verified_cases=[_case_identity(case) for case in cases],
            audit_digest=report.digest,
            audit_findings=report.summary(),
        )
        self._upsert(record)
        return record

    def activate(self, name: str, reviewer: str = "", reason: str = "") -> SkillRecord:
        """Human-in-the-loop: ``candidate/<name>`` -> ``active/<name>``.

        Re-audits the candidate and refuses to activate bytes that differ from
        the snapshot that passed verification.
        """
        self.init()
        src = self.candidate_dir / name
        if not src.exists():
            raise FileNotFoundError(f"candidate skill not found: {name}")

        report = audit_skill(src)
        if not report.passed:
            raise UnsafeSkillError(report)

        existing = self.get(name) or SkillRecord(
            name=name, status=STATUS_CANDIDATE, created_at=now_iso()
        )
        actual = skill_digest(src)
        if existing.digest and actual != existing.digest:
            raise SkillIntegrityError(
                f"refusing to activate {name!r}: digest mismatch between the "
                f"verified snapshot ({existing.digest[:12]}…) and the candidate "
                f"on disk ({actual[:12]}…)"
            )

        dest = self.active_dir / name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.move(str(src), str(dest))

        record = replace(
            existing,
            status=STATUS_ACTIVE,
            digest=actual,
            reviewer=reviewer,
            activate_reason=reason,
            activated_at=now_iso(),
            pinned_at=now_iso(),
            audit_digest=report.digest,
            audit_findings=report.summary(),
        )
        self._upsert(record)
        return record

    def retire(self, name: str, reason: str = "") -> SkillRecord:
        """``active/<name>`` -> ``retired/<name>``."""
        self.init()
        src = self.active_dir / name
        if not src.exists():
            raise FileNotFoundError(f"active skill not found: {name}")

        dest = self.retired_dir / name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.move(str(src), str(dest))

        existing = self.get(name) or SkillRecord(
            name=name, status=STATUS_ACTIVE, created_at=now_iso()
        )
        record = replace(
            existing,
            status=STATUS_RETIRED,
            retired_at=now_iso(),
            retire_reason=reason,
        )
        self._upsert(record)
        return record

    def reject_candidate(self, name: str, reason: str = "") -> SkillRecord:
        """Reject a candidate: ``candidate/<name>`` -> ``retired/<name>``."""
        self.init()
        src = self.candidate_dir / name
        if not src.exists():
            raise FileNotFoundError(f"candidate skill not found: {name}")

        dest = self.retired_dir / name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.move(str(src), str(dest))

        existing = self.get(name) or SkillRecord(
            name=name, status=STATUS_CANDIDATE, created_at=now_iso()
        )
        record = replace(
            existing,
            status=STATUS_RETIRED,
            retired_at=now_iso(),
            retire_reason=f"rejected: {reason}" if reason else "rejected",
        )
        self._upsert(record)
        return record

    def reject(
        self, name: str, reason: str = "", src_dir: str | Path | None = None
    ) -> SkillRecord:
        """Record a rejected proposal (audit trail).

        When ``src_dir`` is given, the rejected draft is moved into
        ``failed/<name>/`` for post-mortem instead of being deleted — a rejected
        proposal is evidence about the generator, not garbage.
        """
        self.init()
        if src_dir is not None:
            src = Path(src_dir)
            if src.exists():
                dest = self.failed_dir / name
                if dest.exists():
                    shutil.rmtree(dest)
                self.failed_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dest))

        existing = self.get(name)
        if existing is None:
            record = SkillRecord(
                name=name, status=STATUS_DRAFT, created_at=now_iso(),
                reject_reason=reason,
            )
        else:
            # A rejected revise must not erase the active version's record.
            record = replace(existing, reject_reason=reason)
        self._upsert(record)
        return record

    # ------------------------------------------------------------------ #
    # Rollback (version pinning)
    # ------------------------------------------------------------------ #

    def rollback(
        self,
        name: str,
        to_version: int | None = None,
        *,
        reviewer: str = "",
        reason: str = "",
    ) -> SkillRecord:
        """Restore ``versions/<name>/v<to_version>/`` into the live directory.

        Defaults to the recorded ``previous_version``. Works for both an active
        skill (swaps ``active/``) and a candidate (swaps ``candidate/``). The
        restored tree is re-audited and its digest is re-pinned.
        """
        self.init()
        record = self.get(name)
        if record is None:
            raise FileNotFoundError(f"no registry record for {name!r}")
        if record.status not in (STATUS_ACTIVE, STATUS_CANDIDATE):
            raise ValueError(
                f"rollback only applies to active or candidate skills; "
                f"{name!r} is {record.status}"
            )

        target = int(to_version) if to_version is not None else (
            record.previous_version or record.version - 1
        )
        if target <= 0:
            raise ValueError(f"no previous version recorded for {name!r}")
        snapshot = self.versions_dir / name / f"v{target}"
        if not snapshot.is_dir():
            raise FileNotFoundError(
                f"no snapshot for {name!r} v{target} in {self.versions_dir / name}"
            )
        manifest = self.version_manifest(name, target) or {}

        report = audit_skill(snapshot)
        if not report.passed:
            raise UnsafeSkillError(report)

        live = (
            self.active_dir / name
            if record.status == STATUS_ACTIVE
            else self.candidate_dir / name
        )
        if live.exists():
            shutil.rmtree(live)
        shutil.copytree(snapshot, live)

        restored = replace(
            record,
            version=target,
            previous_version=max(0, target - 1),
            digest=skill_digest(live),
            pinned_at=now_iso(),
            rolled_back_from=record.version,
            reviewer=reviewer or record.reviewer,
            activate_reason=reason or record.activate_reason,
            audit_digest=report.digest,
            audit_findings=report.summary(),
        )
        # The manifest is read so a corrupt snapshot pair fails loudly instead
        # of silently restoring bytes with no provenance.
        if manifest.get("version") not in (None, target):
            raise SkillIntegrityError(
                f"snapshot manifest for {name!r} v{target} is inconsistent"
            )
        self._upsert(restored)
        return restored

    # ------------------------------------------------------------------ #
    # Regression baseline
    # ------------------------------------------------------------------ #

    def baseline_cases(self, name: str) -> Tuple[int, Tuple[CaseSpec, ...]]:
        """Acceptance cases that the currently pinned version already passed.

        A new candidate must keep passing these even if the evaluator's bank has
        since been rewritten, which is what makes a regression *comparable*.
        """
        record = self.get(name)
        if record is None:
            return 0, ()
        if record.status == STATUS_ACTIVE:
            version = record.version
        elif record.status == STATUS_CANDIDATE:
            version = record.previous_version
        else:
            version = 0
        if version <= 0:
            return 0, ()
        manifest = self.version_manifest(name, version)
        if not manifest:
            return 0, ()
        cases: List[CaseSpec] = []
        for payload in manifest.get("cases", []) or []:
            if isinstance(payload, dict):
                cases.append(
                    CaseSpec(
                        input=str(payload.get("input", "")),
                        expected=str(payload.get("expected", "")),
                    )
                )
        return int(version), tuple(cases)

    def baseline_passed_digests(self, name: str) -> List[str]:
        """Recorded case digests for the pinned version (audit/debug surface)."""
        record = self.get(name)
        return list(record.verified_cases) if record is not None else []

    # ------------------------------------------------------------------ #
    # Utility statistics (B6)
    # ------------------------------------------------------------------ #

    def _mutate(self, name: str, update: Callable[[SkillRecord], None]) -> SkillRecord:
        """Atomic counter update: read, mutate, write while holding the lock.

        Reading outside the lock and then upserting loses increments when two
        processes touch the registry at once (the second write starts from a
        stale record), so the whole cycle happens inside one critical section.
        """
        with file_lock(self.root / ".registry.lock"):
            records = self._read_registry()
            record = records.get(name)
            if record is None:
                record = SkillRecord(
                    name=name, status=STATUS_ACTIVE, created_at=now_iso()
                )
            update(record)
            records[name] = record
            self._write_registry(records)
        return record

    def on_retrieve(self, name: str) -> SkillRecord:
        """Increment the retrieval counter when a skill enters a prompt.

        Self-healing: an active-dir skill loaded from disk may not be registered
        yet, so a missing record is created as ``active`` rather than dropped.
        """

        def update(record: SkillRecord) -> None:
            record.retrievals += 1

        return self._mutate(name, update)

    def on_adopt(self, name: str, success: bool) -> SkillRecord:
        """Backward-compatible alias for an explicit application."""
        return self.on_apply(name, success)

    def on_apply(self, name: str, success: bool | None) -> SkillRecord:
        """Record explicit skill use; retrieval alone never calls this."""

        def update(record: SkillRecord) -> None:
            record.applications += 1
            record.adoptions = record.applications
            if success is True:
                record.application_successes += 1
            elif success is False:
                record.application_failures += 1
                record.failures = record.application_failures
            else:
                record.unknown_outcomes += 1

        return self._mutate(name, update)

    # ------------------------------------------------------------------ #
    # Periodic retirement (B6)
    # ------------------------------------------------------------------ #

    @staticmethod
    def _parse_dt(value: str) -> Optional[datetime]:
        try:
            dt = datetime.fromisoformat(value)
        except (ValueError, TypeError):
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt

    def _is_stale(self, record: SkillRecord, stale_weeks: int, now: datetime) -> bool:
        ref = record.activated_at or record.created_at
        dt = self._parse_dt(ref)
        if dt is None:
            return False
        return now - dt >= timedelta(weeks=stale_weeks)

    def periodic_retire(
        self,
        *,
        stale_weeks: int = 4,
        min_adoptions: int = 5,
        min_success_rate: float = 0.3,
        now: Optional[datetime] = None,
    ) -> List[str]:
        """Retire active skills that are stale or perform poorly.

        Returns the names of the skills that were retired.
        """
        now = now or datetime.now(timezone.utc)
        retired: List[str] = []
        for record in self.records(STATUS_ACTIVE):
            if record.retrievals == 0 and self._is_stale(record, stale_weeks, now):
                self.retire(
                    record.name, f"stale: never retrieved in {stale_weeks} weeks"
                )
                retired.append(record.name)
            elif (
                record.adoptions >= min_adoptions
                and record.success_rate < min_success_rate
            ):
                self.retire(
                    record.name,
                    f"success rate {record.success_rate:.2f} below {min_success_rate}",
                )
                retired.append(record.name)
        return retired

    # ------------------------------------------------------------------ #
    # Bridge to Part A
    # ------------------------------------------------------------------ #

    def load_active_skills(self):
        """Discover active skills using Part A's loader (for ``<available_skills>``)."""
        from .plugins.skills import discover_skills

        return discover_skills(self.active_dir, "path")


def _case_identity(case: CaseSpec) -> str:
    """Digest of one case, used for ``SkillRecord.verified_cases``."""
    from .skill_eval import case_digest

    return case_digest(case)


__all__ = [
    "ALL_STATUSES",
    "STATUS_ACTIVE",
    "STATUS_CANDIDATE",
    "STATUS_DRAFT",
    "STATUS_RETIRED",
    "SkillIntegrityError",
    "SkillRecord",
    "SkillStore",
    "default_store_root",
    "now_iso",
]
