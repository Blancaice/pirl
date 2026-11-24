"""Self-generation closed loop (B6).

Ties the pieces together::

    def on_run_end(trace, outcome):
        if should_propose(trace, outcome):
            p = generate_skill(trace)          # model call -> SKILL.md + tests/
            if verify(p):                      # self-authored smoke tests
                if audit(p) and evaluate(p):   # safety + independent cases
                    move_to(p, "candidate/")
                    notify(f"新候选 skill「{p.name}」,待审核")
            else:
                log(f"skill {p.name} 验证失败,丢弃")

``generate_skill`` is a model call we cannot perform ourselves, so it is injected
as a ``SkillGenerator`` callable (or a ready-made :class:`Proposal` is passed in).

The generator grades its own homework in the first gate, so it is never enough
for promotion: an :class:`~pirl.skill_eval.SkillEvaluator` must also pass an
evaluator-owned case bank and the regression cases of the currently pinned
version. Rejected drafts are moved into ``failed/`` rather than deleted.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from ..lifecycle import SkillRecord, SkillStore
from ..proposal import (
    Proposal,
    VerificationResult,
    should_propose,
    verify,
)
from ..skill_audit import AuditReport, audit_skill
from ..skill_eval import EvaluationReport, SkillEvaluator

# A model call that turns a run trace into a skill proposal (SKILL.md + tests/).
SkillGenerator = Callable[[Sequence, str], Proposal]
IndependentVerifier = Callable[[Proposal, Path], VerificationResult]


@dataclass
class LoopResult:
    """Outcome of :meth:`SelfGenLoop.on_run_end`."""

    proposed: bool  # did a trigger fire and a proposal get generated?
    status: str  # "skipped" | "candidate" | "rejected" | "error"
    name: str = ""
    verification: Optional[VerificationResult] = None
    record: Optional[SkillRecord] = None
    message: str = ""
    evaluation: Optional[EvaluationReport] = None
    audit: Optional[AuditReport] = None


class SelfGenLoop:
    """Runs the propose -> audit -> verify -> evaluate -> candidate loop."""

    def __init__(
        self,
        store: SkillStore,
        *,
        generator: Optional[SkillGenerator] = None,
        n_repeat: int = 3,
        independent_verifier: Optional[IndependentVerifier] = None,
        evaluator: Optional[SkillEvaluator] = None,
        require_independent_verification: bool = False,
    ) -> None:
        self.store = store
        self.generator = generator
        self.n_repeat = n_repeat
        self.independent_verifier = independent_verifier
        self.evaluator = evaluator
        self.require_independent_verification = require_independent_verification

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _reject(
        self,
        proposal: Proposal,
        draft: Path,
        verification: VerificationResult,
        *,
        audit: Optional[AuditReport] = None,
        evaluation: Optional[EvaluationReport] = None,
    ) -> LoopResult:
        """Keep the draft for post-mortem and record the rejection reason."""
        reason = verification.reason
        try:
            self.store.reject(proposal.name, reason, src_dir=draft)
        except Exception:  # noqa: BLE001 - bookkeeping must not mask the verdict
            shutil.rmtree(draft, ignore_errors=True)
        return LoopResult(
            True,
            "rejected",
            name=proposal.name,
            verification=verification,
            evaluation=evaluation,
            audit=audit,
            message=f"skill {proposal.name} 验证失败,丢弃: {reason}",
        )

    # ------------------------------------------------------------------ #
    # Main entry point
    # ------------------------------------------------------------------ #

    def on_run_end(
        self,
        trace: Sequence,
        outcome: str,
        *,
        proposal: Optional[Proposal] = None,
        generator: Optional[SkillGenerator] = None,
        user_requested: bool = False,
    ) -> LoopResult:
        """Called at the end of a run. Proposes and verifies a skill if warranted."""
        if proposal is None and not should_propose(
            trace, outcome, user_requested=user_requested, n=self.n_repeat
        ):
            return LoopResult(False, "skipped", message="no trigger fired")

        if proposal is None:
            gen = generator or self.generator
            if gen is None:
                return LoopResult(
                    True, "error", message="trigger fired but no proposal/generator given"
                )
            try:
                proposal = gen(trace, outcome)
            except Exception as exc:  # noqa: BLE001 - model output is untrusted
                return LoopResult(
                    True, "error", message=f"generator raised: {exc}"
                )

        if not isinstance(proposal, Proposal):
            return LoopResult(
                True, "error", message="generator must return a Proposal"
            )

        # Materialize into a transient draft dir, then verify on held-out cases.
        draft = Path(tempfile.mkdtemp(prefix="pirl-draft-"))
        try:
            # Gate 1 — the proposal's own examples. This is a smoke test only:
            # the generator wrote both the script and these cases.
            result = verify(
                proposal,
                work_dir=draft,
                strict=self.require_independent_verification,
            )
            if not result.passed:
                return self._reject(proposal, draft, result)

            # Gate 2 — static safety. Runs before any generated script executes
            # in later gates (verify already audited its own smoke run).
            audit = audit_skill(draft)
            if not audit.passed:
                return self._reject(
                    proposal,
                    draft,
                    VerificationResult(False, result.results, audit.reason()),
                    audit=audit,
                )

            # Gate 3 — independent evidence: evaluator-owned cases, a minimum
            # bank size, overlap checks and a regression comparison.
            evaluation: Optional[EvaluationReport] = None
            if self.require_independent_verification:
                if self.evaluator is not None:
                    evaluation = self.evaluator.evaluate(proposal, draft)
                    if not evaluation.passed:
                        return self._reject(
                            proposal,
                            draft,
                            VerificationResult(
                                False, result.results, evaluation.reason
                            ),
                            audit=evaluation.audit or audit,
                            evaluation=evaluation,
                        )
                elif self.independent_verifier is not None:
                    independent = self.independent_verifier(proposal, draft)
                    if not independent.passed:
                        return self._reject(
                            proposal, draft, independent, audit=audit
                        )
                else:
                    return self._reject(
                        proposal,
                        draft,
                        VerificationResult(
                            False,
                            result.results,
                            "independent verifier is required before candidate promotion",
                        ),
                        audit=audit,
                    )
        except Exception as exc:  # noqa: BLE001 - surface as an error result
            shutil.rmtree(draft, ignore_errors=True)
            return LoopResult(
                True, "error", name=proposal.name, message=f"verify raised: {exc}"
            )

        # Every gate passed: pin the verified bytes and the cases that proved it.
        cases = evaluation.bank_cases if evaluation is not None else ()
        try:
            record = self.store.promote_to_candidate(
                proposal,
                draft,
                cases=cases,
                audit=audit,
                evaluation=evaluation,
            )
        except Exception as exc:  # noqa: BLE001
            shutil.rmtree(draft, ignore_errors=True)
            return LoopResult(
                True, "error", name=proposal.name, message=f"promote failed: {exc}"
            )
        # draft was moved into candidate/ by promote_to_candidate.
        return LoopResult(
            True,
            "candidate",
            name=proposal.name,
            verification=result,
            record=record,
            evaluation=evaluation,
            audit=audit,
            message=f"新候选 skill「{proposal.name}」,待审核",
        )

    # ------------------------------------------------------------------ #
    # Human-in-the-loop + utility bookkeeping (delegated to the store)
    # ------------------------------------------------------------------ #

    def activate(self, name: str, reviewer: str = "", reason: str = "") -> SkillRecord:
        """Human activation: candidate -> active."""
        return self.store.activate(name, reviewer=reviewer, reason=reason)

    def retire(self, name: str, reason: str = "") -> SkillRecord:
        return self.store.retire(name, reason=reason)

    def reject_candidate(self, name: str, reason: str = "") -> SkillRecord:
        return self.store.reject_candidate(name, reason=reason)

    def rollback(
        self, name: str, to_version: int | None = None, *, reason: str = ""
    ) -> SkillRecord:
        return self.store.rollback(name, to_version, reason=reason)

    def on_retrieve(self, name: str) -> SkillRecord:
        return self.store.on_retrieve(name)

    def on_adopt(self, name: str, success: bool) -> SkillRecord:
        return self.store.on_adopt(name, success)

    def periodic_retire(self, **kwargs):
        return self.store.periodic_retire(**kwargs)
