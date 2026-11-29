"""pirl — a Python port of the skill system.

Two parts:

* **Part A** makes skills first-class citizens, ported from pi
  (``packages/coding-agent/src/core/skills.ts``):
  A1 disk format, A2 data model, A3 discovery, A4 validation, A5 progressive
  disclosure.
* **Part B** is the self-generation closed loop (pi does not have this):
  B1 lifecycle state machine, B2 sidecar registry, B3 trigger sources,
  B4 proposal structure, B5 verification gate, B6 the loop + utility/retirement.

Public API::

    from pirl import (
        load_skills, format_skills_for_prompt, expand_skill_command,   # Part A
        SkillStore, SelfGenLoop, Proposal, verify,     # Part B
    )
"""

from .frontmatter import parse_frontmatter, strip_frontmatter
from .prompt import PromptSection, format_skills_for_prompt, render_sections
from .plugins.skills import (
    Diagnostic,
    LoadSkillsResult,
    Skill,
    discover_skills,
    load_skill_from_file,
    load_skills,
    validate_description,
    validate_name,
)
from .lifecycle import (
    SkillIntegrityError,
    SkillRecord,
    SkillStore,
    default_store_root,
)
from .proposal import (
    CaseResult,
    Proposal,
    CaseSpec,
    ToolCall,
    VerificationResult,
    repeated_operation_pattern,
    verify,
)
from .plugins.self_generation import LoopResult, SelfGenLoop
from .skill_audit import (
    AuditReport,
    Finding,
    UnsafeSkillError,
    audit_skill,
    audit_text,
    skill_digest,
)
from .skill_eval import (
    CaseBankError,
    EvaluationReport,
    IndependentCaseBank,
    MIN_INDEPENDENT_CASES,
    SkillEvaluator,
    case_digest,
)
from .llm import (
    ChatClient,
    Completion,
    LLMConfigError,
    LLMError,
    LLMHTTPError,
    LLMResponseError,
    ToolCall,
    ToolSpec,
    Usage,
    client_from_env,
)
from .generate import (
    build_generation_messages,
    generator_from_client,
    parse_proposal_json,
)
from .execution import (
    ApprovalExecutor,
    AuditExecutor,
    DirectExecutor,
    DisabledExecutor,
    ExecRequest,
    ExecResult,
    ExecutionInfo,
    Executor,
    ExecutorRegistry,
    PolicyExecutor,
    builtin_executor_registry,
)
from .tools import ExecutionPolicy, Tool, ToolRegistry, ToolResult, builtin_tools
from .agent import Agent, FinishCalled, RunResult, StepStart, ToolCalled
from .harness import HarnessResult, TaskHarness, TaskSpec
from .protocols import (
    AgentExtension,
    CheckpointWriter,
    EventSink,
    ModelProvider,
    PromptBuilder,
    ToolProvider,
    Verifier,
)
from .plugins.memory import memory_path, read_memory, write_memory
from .run_history import RunRecord, RunStore
from .plugins.git_safety import GitSnapshot, is_git, restore, snapshot
from .plugins.compaction import (
    DEFAULT_KEEP_RECENT_TOKENS,
    DEFAULT_RESERVE_TOKENS,
    CompactionPreparation,
    SummarizationError,
    compact,
    default_summarizer,
    estimate_context_tokens,
    estimate_messages_tokens,
    estimate_tokens,
    find_cut_point,
    prepare_compaction,
    should_compact,
)
from .env import load_dotenv
from .context import CompactionRecord, ContextManager, ContextView
from .session import (
    LoadReport,
    ProjectedEntry,
    SessionError,
    SessionManager,
    SessionStore,
    default_session_path,
    fork_session,
    latest_session_path,
)
from .objects import collect_garbage, referenced_hashes
from .verification import CommandVerifier
from .checkpoint import CheckpointStore
from .plugins.hooks import SelfGenerationHook, SkillUsageHook
from . import ui

__all__ = [
    # UI
    "ui",
    # Part A
    "Diagnostic",
    "LoadSkillsResult",
    "PromptSection",
    "Skill",
    "render_sections",
    "discover_skills",
    "expand_skill_command",
    "format_skills_for_prompt",
    "load_skill_from_file",
    "load_skills",
    "parse_frontmatter",
    "strip_frontmatter",
    "validate_description",
    "validate_name",
    # Part B — lifecycle
    "SkillRecord",
    "SkillStore",
    "default_store_root",
    # Part B — proposal / verification
    "CaseResult",
    "Proposal",
    "CaseSpec",
    "ToolCall",
    "VerificationResult",
    "repeated_operation_pattern",
    "verify",
    # Part B — closed loop
    "LoopResult",
    "SelfGenLoop",
    # Part B — safety audit + independent evaluation + version pinning
    "AuditReport",
    "Finding",
    "UnsafeSkillError",
    "audit_skill",
    "audit_text",
    "skill_digest",
    "CaseBankError",
    "EvaluationReport",
    "IndependentCaseBank",
    "MIN_INDEPENDENT_CASES",
    "SkillEvaluator",
    "case_digest",
    "SkillIntegrityError",
    # LLM client
    "ChatClient",
    "Completion",
    "Usage",
    "LLMConfigError",
    "LLMError",
    "LLMHTTPError",
    "LLMResponseError",
    "ToolCall",
    "ToolSpec",
    "client_from_env",
    # Skill generation
    "build_generation_messages",
    "generator_from_client",
    "parse_proposal_json",
    # Agent runtime
    "Agent",
    "RunResult",
    "HarnessResult",
    "TaskHarness",
    "TaskSpec",
    "AgentExtension",
    "CheckpointWriter",
    "EventSink",
    "ModelProvider",
    "PromptBuilder",
    "ToolProvider",
    "Verifier",
    "StepStart",
    "ToolCalled",
    "FinishCalled",
    "Tool",
    "ToolRegistry",
    "ToolResult",
    "ExecRequest",
    "ExecResult",
    "ExecutionInfo",
    "Executor",
    "ExecutorRegistry",
    "DirectExecutor",
    "DisabledExecutor",
    "PolicyExecutor",
    "ApprovalExecutor",
    "AuditExecutor",
    "builtin_executor_registry",
    "ExecutionPolicy",
    "builtin_tools",
    # Run memory + history + env
    "memory_path",
    "read_memory",
    "write_memory",
    "RunRecord",
    "RunStore",
    "GitSnapshot",
    "is_git",
    "snapshot",
    "restore",
    "compact",
    "default_summarizer",
    "estimate_messages_tokens",
    "estimate_tokens",
    "estimate_context_tokens",
    "should_compact",
    "find_cut_point",
    "prepare_compaction",
    "CompactionPreparation",
    "SummarizationError",
    "DEFAULT_RESERVE_TOKENS",
    "DEFAULT_KEEP_RECENT_TOKENS",
    "load_dotenv",
    "ContextManager",
    "ContextView",
    "CompactionRecord",
    "SessionManager",
    "SessionStore",
    "LoadReport",
    "fork_session",
    "collect_garbage",
    "referenced_hashes",
    "ProjectedEntry",
    "SessionError",
    "default_session_path",
    "latest_session_path",
    "CommandVerifier",
    "CheckpointStore",
    "SkillUsageHook",
    "SelfGenerationHook",
]

__version__ = "0.2.0"


def __getattr__(name: str):
    # Lazy import so ``from pirl import expand_skill_command`` works without a
    # circular import at module load time.
    if name == "expand_skill_command":
        from .commands import expand_skill_command

        return expand_skill_command
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
