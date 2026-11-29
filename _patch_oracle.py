"""Apply local-HTTP oracle support (policy + eval driver + manifests)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def patch(rel: str, old: str, new: str) -> None:
    path = ROOT / rel
    text = path.read_text(encoding="utf-8")
    if old not in text:
        raise SystemExit(f"{rel}: missing anchor {old[:100]!r}")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


# --- policy: allow localhost curl only when explicitly enabled -------------- #
patch(
    "pirl/tools.py",
    '''@dataclass(frozen=True)
class ExecutionPolicy:
''',
    '''_URL_RE = re.compile(r"https?://[^\\s'\\"`]+")
_LOCAL_URL_RE = re.compile(r"^https?://(?:127\\.0\\.0\\.1|localhost)(?::\\d+)?(?:[/?#].*)?$")


def _local_http_allowed(command: str) -> bool:
    """Localhost HTTP is allowed only when the host opts in (eval oracles)."""
    if os.environ.get("PIRL_ALLOW_LOCAL_HTTP") != "1":
        return False
    urls = [url.rstrip("',;)]}") for url in _URL_RE.findall(command)]
    return bool(urls) and all(_LOCAL_URL_RE.match(url) for url in urls)


@dataclass(frozen=True)
class ExecutionPolicy:
''',
)
patch(
    "pirl/tools.py",
    '''        for pattern in self.deny_patterns:
            if re.search(pattern, command, flags=re.IGNORECASE):
                return f"bash command rejected by policy: {pattern}"
''',
    '''        for pattern in self.deny_patterns:
            if re.search(pattern, command, flags=re.IGNORECASE):
                if "(curl|wget" in pattern and _local_http_allowed(command):
                    continue
                return f"bash command rejected by policy: {pattern}"
''',
)

# --- eval driver: Task.oracle + oracle lifecycle --------------------------- #
patch(
    "eval/run_eval.py",
    """    checks: List[str] = field(default_factory=list)
""",
    """    checks: List[str] = field(default_factory=list)
    # Name of a local black-box oracle service (eval.oracles) exposed as
    # $PIRL_ORACLE_URL for the duration of the run.
    oracle: str = ""
""",
)
patch(
    "eval/run_eval.py",
    """                checks=[str(item) for item in data.get("checks", [])],
""",
    """                checks=[str(item) for item in data.get("checks", [])],
                oracle=str(data.get("oracle", "")),
""",
)
patch(
    "eval/run_eval.py",
    """    env = isolated_env(slot)
    command = [
""",
    """    env = isolated_env(slot)
    oracle = None
    if task.oracle:
        from .oracles import start_oracle

        oracle = start_oracle(task.oracle)
        env["PIRL_ORACLE_URL"] = oracle.url
        env["PIRL_ALLOW_LOCAL_HTTP"] = "1"
    command = [
""",
)
patch(
    "eval/run_eval.py",
    """    started = time.monotonic()
    timed_out = False
    proc = subprocess.Popen(
        command,
        cwd=str(PIRL_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    try:
        output, _ = proc.communicate(timeout=timeout if timeout is not None else task.timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        os.killpg(proc.pid, signal.SIGKILL)
        output, _ = proc.communicate()
    seconds = time.monotonic() - started
""",
    """    started = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.Popen(
            command,
            cwd=str(PIRL_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        try:
            output, _ = proc.communicate(
                timeout=timeout if timeout is not None else task.timeout
            )
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(proc.pid, signal.SIGKILL)
            output, _ = proc.communicate()
    finally:
        if oracle is not None:
            oracle.close()
    seconds = time.monotonic() - started
""",
)
print("patched oracle support")
