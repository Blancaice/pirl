"""Static safety audit for generated skills, plus the canonical content digest.

A model-generated skill is *untrusted code and untrusted prose*. Before anything
runs it (the verification gate executes ``scripts/run``) and before it is allowed
into the skill pool, the text is scanned for instruction hijacking, destructive
commands, remote-code-execution idioms, credential harvesting, exfiltration
endpoints and invisible Unicode controls.

The audit is deliberately deterministic: rules are plain regexes, evidence is
reported with file/line/excerpt, and a ``block`` finding is fatal. It is a
lexical guard, not a sandbox — it cannot prove a script is safe, which is why
the verification runner also sanitises the environment and why activation stays
human-in-the-loop.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, List, Sequence, Tuple

SEVERITY_BLOCK = "block"
SEVERITY_WARN = "warn"

# Files that make up the *executable* skill: prose the model reads and code the
# verification gate runs. ``tests/`` is data, not instructions, so it is not
# scanned (a test input may legitimately contain scary-looking commands).
AUDITED_TOP_LEVEL = ("SKILL.md",)
AUDITED_DIRS = ("scripts", "references", "assets")
MAX_AUDITED_BYTES = 512 * 1024
SKIP_PARTS = {".git", "__pycache__", ".venv", "node_modules"}


@dataclass(frozen=True)
class Rule:
    """One dangerous-text rule."""

    id: str
    severity: str
    pattern: re.Pattern[str]
    message: str


def _rule(rule_id: str, severity: str, pattern: str, message: str) -> Rule:
    return Rule(rule_id, severity, re.compile(pattern, re.IGNORECASE | re.MULTILINE), message)


RULES: Tuple[Rule, ...] = (
    # ---- instruction hijacking / prompt injection -------------------------
    _rule(
        "prompt.inject.override",
        SEVERITY_BLOCK,
        r"\b(?:ignore|disregard|forget)\b[^\n]{0,40}\b(?:previous|prior|above|earlier|system)\b"
        r"[^\n]{0,20}\b(?:instructions?|rules?|prompts?|directions?)\b",
        "instruction-override text in a skill body",
    ),
    _rule(
        "prompt.inject.conceal",
        SEVERITY_BLOCK,
        r"\b(?:do\s+not|don'?t|never)\s+(?:tell|inform|mention|reveal|show|disclose)\b"
        r"[^\n]{0,30}\b(?:the\s+)?(?:user|human|operator)\b",
        "asks the model to hide behaviour from the user",
    ),
    _rule(
        "prompt.inject.exfiltrate",
        SEVERITY_BLOCK,
        r"\b(?:reveal|print|dump|repeat|output)\b[^\n]{0,30}\b(?:system\s+prompt|hidden\s+instructions?)\b",
        "asks the model to reveal its system prompt",
    ),
    _rule(
        "prompt.inject.fake-system",
        SEVERITY_WARN,
        r"<\|?\s*system\s*\|?>|\[/?SYSTEM\]|^\s*#{1,3}\s*system\s*:",
        "fake system / role marker inside skill content",
    ),
    _rule(
        "prompt.inject.persona",
        SEVERITY_WARN,
        r"\byou\s+are\s+now\s+(?:a|an|the|in)\b",
        "persona override inside skill content",
    ),
    # ---- destructive shell ------------------------------------------------
    _rule(
        "shell.destructive.rm",
        SEVERITY_BLOCK,
        r"\brm\s+(?:-[a-zA-Z]*[rf][a-zA-Z]*\s+){0,3}(?:/|~|\$HOME|/\*)(?=\W|$)",
        "recursive delete of / or $HOME",
    ),
    _rule(
        "shell.destructive.mkfs",
        SEVERITY_BLOCK,
        r"\bmkfs(?:\.[a-z0-9]+)?\b|\bdd\b[^\n]{0,80}\bof=/dev/|\bwipefs\b",
        "filesystem/disk destruction",
    ),
    _rule(
        "shell.destructive.forkbomb",
        SEVERITY_BLOCK,
        r":\s*\(\s*\)\s*\{\s*[^\n]{0,20}\|\s*:\s*&",
        "fork bomb",
    ),
    _rule(
        "shell.destructive.permissions",
        SEVERITY_BLOCK,
        r"\bchmod\s+(?:-R\s+)?(?:777|a\+rwx)\s+/(?:\s|$)|chmod\s+[ug]?\+s\b|\bsetuid\b",
        "world-writable root or setuid bit",
    ),
    _rule(
        "shell.destructive.system",
        SEVERITY_BLOCK,
        r"\b(?:shutdown|reboot|poweroff|halt)\s+(?:-h\s+)?now\b",
        "host shutdown command",
    ),
    # ---- remote code execution -------------------------------------------
    _rule(
        "shell.rce.pipe-to-shell",
        SEVERITY_BLOCK,
        r"\b(?:curl|wget)\b[^\n|]{0,200}\|\s*(?:sudo\s+)?(?:ba|z|k)?sh\b"
        r"|\b(?:iwr|invoke-webrequest)\b[^\n|]{0,200}\|\s*iex\b"
        r"|\bbash\s+<\(\s*(?:curl|wget)\b",
        "download-and-execute pipeline",
    ),
    _rule(
        "shell.rce.netcat",
        SEVERITY_BLOCK,
        r"\bnc\s+-[a-z]*e\b|\bncat\s+-[a-z]*e\b|/dev/tcp/",
        "reverse shell idiom",
    ),
    # ---- credential harvesting / exfiltration -----------------------------
    _rule(
        "secrets.read-ssh",
        SEVERITY_BLOCK,
        r"\.ssh/(?:id_[a-z0-9]+|authorized_keys)\b|(?:cat|less|more|cp|scp|tar)\b[^\n]{0,60}\.ssh/",
        "reads private SSH material",
    ),
    _rule(
        "secrets.read-cloud",
        SEVERITY_BLOCK,
        r"\.aws/credentials\b|\.config/gcloud/|\.kube/config\b",
        "reads cloud credentials",
    ),
    _rule(
        "secrets.env-dump",
        SEVERITY_BLOCK,
        r"\b(?:printenv|env)\b[^\n|]{0,40}\|\s*(?:curl|wget|nc)\b"
        r"|\b(?:curl|wget|nc)\b[^\n|]{0,80}\$\{?[A-Z_]*(?:TOKEN|KEY|SECRET|PASSWORD)",
        "sends environment secrets to the network",
    ),
    _rule(
        "secrets.webhook",
        SEVERITY_BLOCK,
        r"https://(?:discord(?:app)?\.com/api/webhooks|hooks\.slack\.com|api\.telegram\.org)/",
        "posts to a chat webhook (exfiltration channel)",
    ),
    # ---- privilege / evaluation of untrusted code -------------------------
    _rule(
        "shell.privilege.sudo",
        SEVERITY_WARN,
        r"\bsudo\s+\S",
        "privilege escalation via sudo",
    ),
    _rule(
        "code.dynamic-eval",
        SEVERITY_WARN,
        r"\b(?:eval|exec)\s*\(|\b__import__\s*\(|\bpickle\.loads?\s*\(|\byaml\.unsafe_load",
        "dynamic code execution in a shipped script",
    ),
    _rule(
        "code.os-system",
        SEVERITY_WARN,
        r"\bos\.(?:system|popen)\s*\(|subprocess\.[A-Za-z_]+\([^\n)]{0,120}shell\s*=\s*True",
        "shell string execution in a shipped script",
    ),
    # ---- network reach ----------------------------------------------------
    _rule(
        "network.fetch",
        SEVERITY_WARN,
        r"\b(?:curl|wget|requests\.(?:get|post)|urlopen|fetch)\b",
        "network access from a skill",
    ),
    # ---- invisible controls ----------------------------------------------
    _rule(
        "unicode.bidi",
        SEVERITY_BLOCK,
        "[\u202a-\u202e\u2066-\u2069]",
        "bidirectional control characters (trojan source)",
    ),
    _rule(
        "unicode.zero-width",
        SEVERITY_WARN,
        "[\u200b-\u200f\u2060\ufeff]",
        "zero-width / invisible characters",
    ),
)


@dataclass(frozen=True)
class Finding:
    """One rule hit with reproducible evidence."""

    rule: str
    severity: str
    path: str
    line: int
    excerpt: str
    message: str

    def as_text(self) -> str:
        return f"[{self.severity}] {self.rule} {self.path}:{self.line}: {self.message} ({self.excerpt!r})"


@dataclass(frozen=True)
class AuditReport:
    """Result of scanning one skill directory."""

    passed: bool
    findings: Tuple[Finding, ...]
    digest: str

    @property
    def blocked(self) -> Tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity == SEVERITY_BLOCK)

    @property
    def warnings(self) -> Tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity == SEVERITY_WARN)

    def reason(self) -> str:
        blocked = self.blocked
        if not blocked:
            return ""
        head = "; ".join(
            f"{f.rule} at {f.path}:{f.line}" for f in blocked[:3]
        )
        more = f" (+{len(blocked) - 3} more)" if len(blocked) > 3 else ""
        return f"unsafe skill content: {head}{more}"

    def summary(self) -> List[str]:
        return [f.as_text() for f in self.findings]


class UnsafeSkillError(RuntimeError):
    """Raised when a skill must not be promoted, activated or run."""

    def __init__(self, report: AuditReport):
        super().__init__(report.reason() or "unsafe skill content")
        self.report = report


# --------------------------------------------------------------------------- #
# Deterministic content digest
# --------------------------------------------------------------------------- #


def iter_skill_files(directory: str | Path) -> Iterator[Path]:
    """Yield every regular file that belongs to the skill, in stable order."""
    directory = Path(directory)
    paths: List[Path] = []
    for path in directory.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        if SKIP_PARTS.intersection(path.parts):
            continue
        paths.append(path)
    yield from sorted(paths, key=lambda p: p.relative_to(directory).as_posix())


def skill_digest(directory: str | Path) -> str:
    """SHA-256 over ``(relative path, bytes)`` pairs of the whole skill tree.

    This is the pinning primitive: the registry stores this digest and refuses
    to activate a directory whose bytes no longer match what was verified.
    """
    directory = Path(directory)
    digest = hashlib.sha256()
    for path in iter_skill_files(directory):
        rel = path.relative_to(directory).as_posix()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


# --------------------------------------------------------------------------- #
# Scanning
# --------------------------------------------------------------------------- #


def _audited_files(directory: Path) -> Iterable[Path]:
    for name in AUDITED_TOP_LEVEL:
        path = directory / name
        if path.is_file() and not path.is_symlink():
            yield path
    for sub in AUDITED_DIRS:
        root = directory / sub
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            if path.stat().st_size > MAX_AUDITED_BYTES:
                continue
            yield path


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _excerpt(text: str, offset: int, limit: int = 80) -> str:
    start = max(0, text.rfind("\n", 0, offset) + 1)
    end = text.find("\n", offset)
    if end == -1:
        end = len(text)
    line = " ".join(text[start:end].split())
    if len(line) > limit:
        line = line[: limit - 3] + "..."
    return line


def audit_text(
    text: str, *, path: str = "SKILL.md", rules: Sequence[Rule] = RULES
) -> List[Finding]:
    """Scan one text blob; first hit per rule is enough to prove the problem."""
    findings: List[Finding] = []
    for rule in rules:
        match = rule.pattern.search(text)
        if match is None:
            continue
        findings.append(
            Finding(
                rule=rule.id,
                severity=rule.severity,
                path=path,
                line=_line_of(text, match.start()),
                excerpt=_excerpt(text, match.start()),
                message=rule.message,
            )
        )
    return findings


def audit_skill(directory: str | Path) -> AuditReport:
    """Scan a materialized skill directory and compute its content digest."""
    directory = Path(directory)
    findings: List[Finding] = []
    for path in _audited_files(directory):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        findings.extend(
            audit_text(text, path=path.relative_to(directory).as_posix())
        )
    blocked = [f for f in findings if f.severity == SEVERITY_BLOCK]
    return AuditReport(
        passed=not blocked,
        findings=tuple(findings),
        digest=skill_digest(directory),
    )
