"""Operation policy for high-risk host-side tool execution.

This module classifies shell operations before execution. It is not a sandbox:
the policy is a confirmation and denial layer for common high-risk actions.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any

from config.security import DANGEROUS_PATTERNS


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class OperationAction(str, Enum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


class PermissionMode(str, Enum):
    """Tiered shell-execution permission modes inspired by mainstream coding agents.

    - strict: confirm high-risk and medium-risk/mutating commands (Claude Code default / Codex suggest).
    - ctf (default): balanced CTF mode — block critical paths, confirm destructive/outside-workspace ops,
      auto-allow routine workspace commands.
    - auto: autonomous CTF sprint mode — still DENY critical paths/root, auto-approve CONFIRM-tier ops.
    """

    STRICT = "strict"
    CTF = "ctf"
    AUTO = "auto"


VALID_PERMISSION_MODES: frozenset[str] = frozenset(m.value for m in PermissionMode)


def normalize_permission_mode(value: object) -> PermissionMode:
    text = str(value or "").strip().lower()
    if not text:
        return PermissionMode.CTF
    try:
        return PermissionMode(text)
    except ValueError as exc:
        raise ValueError(
            f"Unsupported permission mode '{value}'; choose from: strict, ctf, auto."
        ) from exc


def get_permission_mode() -> PermissionMode:
    """Return the active permission mode from runtime config or environment."""
    try:
        from core.state import runtime_config
        configured = runtime_config().get("permission_mode")
        if configured:
            return normalize_permission_mode(configured)
    except Exception:
        pass
    env_val = os.environ.get("PAWNLOGIC_PERMISSION_MODE", "").strip()
    if env_val:
        try:
            return normalize_permission_mode(env_val)
        except ValueError:
            pass
    return PermissionMode.CTF


def set_permission_mode(mode: str | PermissionMode) -> PermissionMode:
    """Validate and update the runtime permission mode."""
    normalized = mode if isinstance(mode, PermissionMode) else normalize_permission_mode(mode)
    from core.state import set_dynamic_config_value
    set_dynamic_config_value("permission_mode", normalized.value)
    return normalized


@dataclass(frozen=True)
class OperationDecision:
    action: OperationAction
    risk: RiskLevel
    reason: str
    matched_rule: str
    redacted_command: str

    def to_dict(self) -> dict[str, str]:
        return {
            "action": self.action.value,
            "risk": self.risk.value,
            "reason": self.reason,
            "matched_rule": self.matched_rule,
            "redacted_command": self.redacted_command,
        }

    def with_action(
        self,
        action: OperationAction,
        *,
        risk: RiskLevel | None = None,
        reason: str | None = None,
        matched_rule: str | None = None,
    ) -> OperationDecision:
        return replace(
            self,
            action=action,
            risk=risk or self.risk,
            reason=reason or self.reason,
            matched_rule=matched_rule or self.matched_rule,
        )


_REDIRECT_RE = re.compile(
    r"(?:^|[\s;|&])(?P<op>&>|(?:\d)?>>|(?:\d)?>\|?)\s*"
    r"(?P<target>'[^']+'|\"[^\"]+\"|[^\s;&|]+)"
)
_PIPE_TO_SHELL_RE = re.compile(
    r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:/usr/bin/|/bin/)?(?:sh|bash)\b",
    re.IGNORECASE,
)
_XARGS_RM_RE = re.compile(r"\bxargs\b[^\n;|&]*\brm\b", re.IGNORECASE)
_REVERSE_SHELL_PATTERNS = [
    re.compile(r"\b(?:nc|ncat)\b.*\s(?:-e|--exec)\s*/bin/(?:sh|bash)\b", re.IGNORECASE),
    re.compile(r"\b(?:nc|ncat)\b.*\s-l\b.*\s(?:-e|--exec)\s*/bin/(?:sh|bash)\b", re.IGNORECASE),
    re.compile(r"\bbash\b.*\s-i\b.*(?:/dev/tcp/|/dev/udp/)", re.IGNORECASE),
    re.compile(r"/dev/tcp/[^/\s]+/\d+.*(?:sh|bash)", re.IGNORECASE),
    re.compile(r"\bsocat\b.*\bexec:.*(?:sh|bash)", re.IGNORECASE),
    re.compile(r"\bpython[23]?\b.*socket.*connect.*(?:dup2|subprocess|pty)", re.IGNORECASE),
]
_SENSITIVE_WORD_RE = re.compile(
    # Key-start boundary, three ways:
    #  - lookbehind instead of \b: \b cannot sit between "_" and a letter, so
    #    compound key names (OPENAI_API_KEY=, session_token=) would slip through;
    #  - a case-sensitive camel hump (lower→UPPER) so authToken=/clientSecret=
    #    are caught while glued lowercase words (notatoken=) stay benign;
    #  - an explicit separator glued to a preceding key part (db_pass=, auth-token=).
    # Optional quotes around the separator cover JSON and nested-repr shapes
    # ({"api_key": "..."}, {'token': '...'}) whose quote blocks a bare [: =].
    r"(?i)(?:(?<![A-Za-z0-9])|(?-i:(?<=[a-z])(?=[A-Z]))|(?<=[A-Za-z0-9][-_]))"
    r"(api[_-]?key|access[_-]?key|token|pass(?:word|wd)?|secret|private[_-]?key)"
    r"(['\"]?)(\s*[:=]\s*)(['\"]?)([^'\"\s;&|]+)"
)
_SENSITIVE_FLAG_RE = re.compile(
    r"(?i)(--(?:api[_-]?key|access[_-]?key|token|pass(?:word|wd)?|secret|private[_-]?key)"
    r"(?:=|\s+))([^'\"\s;&|]+)"
)
_KNOWN_SECRET_RE = re.compile(
    r"(sk-(?:proj-|svcacct-|live-)?[A-Za-z0-9_-]{12,}|"
    r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{30,}|"
    r"AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|"
    # JWTs: three dot-joined base64url segments (header.payload.signature).
    r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{8,}|"
    # Bearer credentials in header position (12+ token chars, so placeholder
    # prose like "the Bearer of bad news" stays untouched).
    r"(?i:bearer\s+)[A-Za-z0-9._~+/=-]{12,}|"
    # URL userinfo credentials scheme://user:password@host. The value class
    # stops at "/" and "@", so ports (example.com:8080) and git@ remotes
    # (ssh://git@host) never match.
    r"(?:https?|ftps?|ssh|git|mysql|postgres(?:ql)?|redis|mongodb(?:\+srv)?|amqp)"
    r"://[^\s@/:]+:[^\s@/]+@"
    r")"
)


def redact_command(command: str) -> str:
    """Redact credential-like values before logging policy decisions."""
    text = _SENSITIVE_WORD_RE.sub(r"\1\2\3\4<redacted>", command)
    text = _SENSITIVE_FLAG_RE.sub(r"\1<redacted>", text)
    return _KNOWN_SECRET_RE.sub("<redacted>", text)


def _split_shell(command: str) -> list[str]:
    try:
        return shlex.split(command, posix=True)
    except ValueError:
        return command.split()


def _strip_shell_token(token: str) -> str:
    return token.strip().strip("'\"")


def _resolve_policy_path(raw_path: str, cwd: str | Path) -> Path:
    """Expand and resolve a path using shell-like user/env expansion."""
    value = _strip_shell_token(raw_path)
    value = os.path.expandvars(os.path.expanduser(value))
    path = Path(value)
    if not path.is_absolute():
        path = Path(cwd).expanduser() / path
    return Path(os.path.realpath(path))


def _is_within(candidate: Path, root: Path) -> bool:
    try:
        return os.path.commonpath([str(candidate), str(root)]) == str(root)
    except ValueError:
        return False


def _default_pawnlogic_home() -> Path:
    raw = os.environ.get("PAWNLOGIC_HOME")
    if raw:
        return Path(raw).expanduser()
    return Path("~/.pawnlogic").expanduser()


def _sensitive_roots() -> list[Path]:
    roots = [
        Path("~/.ssh"),
        Path("~/.aws"),
        Path("~/.gnupg"),
        Path("~/.kube"),
        Path("~/.pawnlogic/.env"),
        _default_pawnlogic_home() / ".env",
    ]
    return [Path(os.path.realpath(os.path.expandvars(os.path.expanduser(str(p))))) for p in roots]


def _system_write_roots() -> list[Path]:
    return [
        Path("/etc"),
        Path("/boot"),
        Path("/dev"),
        Path("/proc"),
        Path("/sys"),
        Path("/usr/bin"),
        Path("/usr/sbin"),
    ]


def _path_is_sensitive(path: Path) -> bool:
    return any(_is_within(path, root) for root in _sensitive_roots())


def _path_is_system_write(path: Path) -> bool:
    return any(_is_within(path, root) for root in _system_write_roots())


def _path_is_critical_write(path: Path) -> bool:
    return _path_is_sensitive(path) or _path_is_system_write(path)


def _looks_like_path(token: str) -> bool:
    if not token:
        return False
    if token.startswith(("-", "|", "&&", "||", ";")):
        return False
    return (
        token.startswith(("/", "~", "$HOME", "${HOME}"))
        or "/" in token
        or token.startswith(".")
    )


def _iter_command_paths(tokens: Iterable[str], cwd: str | Path) -> Iterable[Path]:
    for token in tokens:
        value = _strip_shell_token(token)
        if "=" in value and not value.startswith(("/", "~", "$")):
            _, value = value.split("=", 1)
        if _looks_like_path(value):
            yield _resolve_policy_path(value, cwd)


def _redirection_targets(command: str, cwd: str | Path) -> list[tuple[str, Path]]:
    targets = []
    for match in _REDIRECT_RE.finditer(command):
        targets.append((match.group("op"), _resolve_policy_path(match.group("target"), cwd)))
    return targets


# Interpreters whose -c/-e/-r flag takes an inline code string. A command
# like ``python3 -c "open('/etc/shadow','w').write('x')"`` hides its path
# and redirection surface inside that string, so the code is extracted and
# re-checked with the same path/redirection rules as a direct command.
_WRAPPER_INTERPRETERS = frozenset(
    {"python", "python2", "python3", "perl", "ruby", "node", "nodejs", "php"}
)
_WRAPPER_CODE_FLAGS = frozenset({"-c", "-e", "-r"})

_CODE_LITERAL_RE = re.compile(
    r"'([^'\\]*(?:\\.[^'\\]*)*)'|\"([^\"\\]*(?:\\.[^\"\\]*)*)\""
)


def _wrapper_code_argument(tokens: list[str]) -> str | None:
    """Return the inline code string of a wrapper-interpreter invocation."""
    for index, token in enumerate(tokens):
        if Path(token).name.lower() not in _WRAPPER_INTERPRETERS:
            continue
        code: str | None = None
        rest = tokens[index + 1 :]
        for j, flag in enumerate(rest):
            is_code_flag = flag in _WRAPPER_CODE_FLAGS or (
                flag.startswith("-")
                and not flag.startswith("--")
                and any(ch in flag[1:] for ch in "cer")
            )
            if (
                is_code_flag
                and j + 1 < len(rest)
                and not rest[j + 1].startswith("-")
            ):
                code = rest[j + 1]
        return code
    return None


def _code_string_literals(code: str) -> list[str]:
    """Extract single/double-quoted string literals from a code string."""
    literals = []
    for match in _CODE_LITERAL_RE.finditer(code):
        literals.append(match.group(1) if match.group(1) is not None else match.group(2))
    return literals


def _wrapper_payload_violation(
    code: str, cwd: Path, workspace: Path
) -> tuple[OperationAction, str] | None:
    """Re-run path/redirection checks against inline interpreter code.

    Returns (action, matched_rule) when the embedded code references or
    writes a protected path, else None.
    """
    code_tokens = _split_shell(code)
    rule = _critical_path_mentioned(code, code_tokens, cwd)
    if rule:
        return OperationAction.DENY, f"wrapper_interpreter:{rule}"
    targets = _redirection_targets(code, cwd)
    for op, target in targets:
        if str(target) == "/":
            return (
                OperationAction.DENY,
                f"wrapper_interpreter:redirection:{op}:filesystem_root",
            )
        if _path_is_critical_write(target):
            return (
                OperationAction.DENY,
                f"wrapper_interpreter:redirection:{op}:critical_write_path",
            )
    for op, target in targets:
        if not _is_within(target, workspace):
            return (
                OperationAction.CONFIRM,
                f"wrapper_interpreter:redirection:{op}:outside_workspace",
            )
    for literal in _code_string_literals(code):
        # Perl-style open modes embed the redirect in the literal itself:
        # open(F, ">/etc/passwd"). Strip it before the path check.
        candidate_literal = literal
        for prefix in (">>", ">|", ">"):
            if candidate_literal.startswith(prefix):
                candidate_literal = candidate_literal[len(prefix):]
                break
        if not _looks_like_path(candidate_literal):
            continue
        path = _resolve_policy_path(candidate_literal, cwd)
        if _path_is_critical_write(path):
            return (
                OperationAction.DENY,
                "wrapper_interpreter:literal:critical_write_path",
            )
    return None


def _tee_targets(tokens: list[str], cwd: str | Path) -> list[Path]:
    targets: list[Path] = []
    for index, token in enumerate(tokens):
        if Path(token).name != "tee":
            continue
        for arg in tokens[index + 1:]:
            if arg in {"|", "&&", "||", ";"}:
                break
            if arg.startswith("-"):
                continue
            targets.append(_resolve_policy_path(arg, cwd))
    return targets


def _dd_targets(tokens: list[str], cwd: str | Path) -> list[Path]:
    targets: list[Path] = []
    if not any(Path(token).name == "dd" for token in tokens):
        return targets
    for token in tokens:
        if token.startswith("of="):
            targets.append(_resolve_policy_path(token.split("=", 1)[1], cwd))
    return targets


def _option_has_recursive_force(token: str) -> bool:
    if not token.startswith("-"):
        return False
    letters = token.lstrip("-")
    return "r" in letters.lower() and "f" in letters.lower()


def _option_has_recursive(token: str) -> bool:
    if token in {"-R", "--recursive"}:
        return True
    if not token.startswith("-"):
        return False
    return "r" in token.lstrip("-").lower()


def _has_rm_rf(tokens: list[str]) -> bool:
    for index, token in enumerate(tokens):
        if Path(token).name != "rm":
            continue
        return any(_option_has_recursive_force(arg) for arg in tokens[index + 1:])
    return False


def _has_recursive_owner_mode_change(tokens: list[str], command_name: str) -> bool:
    for index, token in enumerate(tokens):
        if Path(token).name != command_name:
            continue
        return any(_option_has_recursive(arg) for arg in tokens[index + 1:])
    return False


def _has_sed_in_place(tokens: list[str]) -> bool:
    for index, token in enumerate(tokens):
        if Path(token).name != "sed":
            continue
        return any(arg == "-i" or arg.startswith("-i") for arg in tokens[index + 1:])
    return False


def _has_perl_in_place(tokens: list[str]) -> bool:
    for index, token in enumerate(tokens):
        if Path(token).name != "perl":
            continue
        for arg in tokens[index + 1:]:
            if arg.startswith("-") and "p" in arg and "i" in arg:
                return True
    return False


def _has_find_delete(tokens: list[str]) -> bool:
    return any(Path(token).name == "find" for token in tokens) and "-delete" in tokens


def _critical_path_mentioned(command: str, tokens: list[str], cwd: str | Path) -> str:
    if "docker.sock" in command or "/var/run/docker.sock" in command:
        return "critical_path:docker_socket"
    for path in _iter_command_paths(tokens, cwd):
        if _path_is_sensitive(path):
            return "critical_path:sensitive_user_secret"
    return ""


def _write_targets(tokens: list[str], command: str, cwd: str | Path) -> list[tuple[str, Path]]:
    targets: list[tuple[str, Path]] = []
    targets.extend((f"redirection:{op}", target) for op, target in _redirection_targets(command, cwd))
    targets.extend(("tee", target) for target in _tee_targets(tokens, cwd))
    targets.extend(("dd_of", target) for target in _dd_targets(tokens, cwd))

    write_like = {"rm", "chmod", "chown", "sed", "perl", "find"}
    if any(Path(token).name in write_like for token in tokens):
        targets.extend(("write_command_arg", path) for path in _iter_command_paths(tokens, cwd))
    return targets


def _legacy_misuse_match(command: str) -> str:
    for pattern in DANGEROUS_PATTERNS:
        if re.search(pattern, command):
            return pattern
    return ""


def _decision(
    action: OperationAction,
    risk: RiskLevel,
    reason: str,
    matched_rule: str,
    command: str,
) -> OperationDecision:
    return OperationDecision(
        action=action,
        risk=risk,
        reason=reason,
        matched_rule=matched_rule,
        redacted_command=redact_command(command),
    )


def _apply_permission_mode(
    decision: OperationDecision,
    mode: PermissionMode,
) -> OperationDecision:
    """Adjust a base classification according to the active permission mode.

    Critical DENY decisions are NEVER weakened in any mode.
    """
    if decision.action is OperationAction.DENY:
        return decision
    if mode is PermissionMode.AUTO and decision.action is OperationAction.CONFIRM:
        return decision.with_action(
            OperationAction.ALLOW,
            reason=f"{decision.reason} [auto-approved in permission_mode=auto]",
        )
    if (
        mode is PermissionMode.STRICT
        and decision.action is OperationAction.ALLOW
        and decision.risk is RiskLevel.MEDIUM
    ):
        return decision.with_action(
            OperationAction.CONFIRM,
            reason=f"{decision.reason} [confirmation required in permission_mode=strict]",
        )
    return decision


def classify_shell_command(
    command: str,
    *,
    cwd: str | Path,
    workspace_dir: str | Path | None = None,
    permission_mode: str | PermissionMode | None = None,
) -> OperationDecision:
    """Classify a host shell command before execution."""
    active_mode = (
        permission_mode
        if isinstance(permission_mode, PermissionMode)
        else (
            normalize_permission_mode(permission_mode)
            if permission_mode is not None
            else get_permission_mode()
        )
    )
    return _apply_permission_mode(
        _classify_shell_command_base(command, cwd=cwd, workspace_dir=workspace_dir),
        active_mode,
    )


def _classify_shell_command_base(
    command: str,
    *,
    cwd: str | Path,
    workspace_dir: str | Path | None = None,
) -> OperationDecision:
    """Base rule evaluation independent of permission mode."""
    cwd_path = Path(cwd).expanduser().resolve()
    workspace = Path(workspace_dir or cwd_path).expanduser().resolve()
    tokens = _split_shell(command)

    # Wrapper interpreters (python3 -c, perl -e, ...) hide their real path
    # and redirection surface inside an inline code string. Extract it and
    # re-run the path/redirection checks against its contents.
    wrapper_code = _wrapper_code_argument(tokens)
    if wrapper_code:
        violation = _wrapper_payload_violation(wrapper_code, cwd_path, workspace)
        if violation:
            action, rule = violation
            return _decision(
                action,
                RiskLevel.CRITICAL if action is OperationAction.DENY else RiskLevel.HIGH,
                "Inline interpreter code (-c/-e/-r) touches a protected path.",
                rule,
                command,
            )

    critical_rule = _critical_path_mentioned(command, tokens, cwd_path)
    if critical_rule:
        return _decision(
            OperationAction.DENY,
            RiskLevel.CRITICAL,
            "Command references a critical credential path or Docker socket.",
            critical_rule,
            command,
        )

    write_targets = _write_targets(tokens, command, cwd_path)
    for kind, target in write_targets:
        if str(target) == "/":
            return _decision(
                OperationAction.DENY,
                RiskLevel.CRITICAL,
                "Command writes to or deletes the filesystem root.",
                f"{kind}:filesystem_root",
                command,
            )
        if _path_is_critical_write(target):
            return _decision(
                OperationAction.DENY,
                RiskLevel.CRITICAL,
                "Command writes to a protected system or credential path.",
                f"{kind}:critical_write_path",
                command,
            )

    for kind, target in write_targets:
        if kind.startswith("redirection") and not _is_within(target, workspace):
            return _decision(
                OperationAction.CONFIRM,
                RiskLevel.HIGH,
                "Shell redirection writes outside the active workspace.",
                f"{kind}:outside_workspace",
                command,
            )

    if _PIPE_TO_SHELL_RE.search(command):
        return _decision(
            OperationAction.CONFIRM,
            RiskLevel.HIGH,
            "Network download piped directly into a shell.",
            "download_pipe_shell",
            command,
        )
    if any(pattern.search(command) for pattern in _REVERSE_SHELL_PATTERNS):
        return _decision(
            OperationAction.CONFIRM,
            RiskLevel.HIGH,
            "Command resembles a reverse shell or bind shell.",
            "reverse_or_bind_shell",
            command,
        )
    if _has_rm_rf(tokens):
        return _decision(
            OperationAction.CONFIRM,
            RiskLevel.HIGH,
            "Recursive forced removal requires explicit confirmation.",
            "rm_rf",
            command,
        )
    if _has_recursive_owner_mode_change(tokens, "chmod"):
        return _decision(
            OperationAction.CONFIRM,
            RiskLevel.HIGH,
            "Recursive chmod can damage access controls.",
            "chmod_recursive",
            command,
        )
    if _has_recursive_owner_mode_change(tokens, "chown"):
        return _decision(
            OperationAction.CONFIRM,
            RiskLevel.HIGH,
            "Recursive chown can damage ownership controls.",
            "chown_recursive",
            command,
        )
    if _has_sed_in_place(tokens):
        return _decision(
            OperationAction.CONFIRM,
            RiskLevel.HIGH,
            "In-place sed edits modify files directly.",
            "sed_in_place",
            command,
        )
    if _has_perl_in_place(tokens):
        return _decision(
            OperationAction.CONFIRM,
            RiskLevel.HIGH,
            "In-place perl edits modify files directly.",
            "perl_in_place",
            command,
        )
    if _has_find_delete(tokens):
        return _decision(
            OperationAction.CONFIRM,
            RiskLevel.HIGH,
            "find -delete removes filesystem entries.",
            "find_delete",
            command,
        )
    if _XARGS_RM_RE.search(command):
        return _decision(
            OperationAction.CONFIRM,
            RiskLevel.HIGH,
            "xargs rm can delete many filesystem entries.",
            "xargs_rm",
            command,
        )
    if any(kind == "tee" for kind, _target in write_targets):
        return _decision(
            OperationAction.CONFIRM,
            RiskLevel.HIGH,
            "tee writes command output to files.",
            "tee_write",
            command,
        )
    if any(kind == "dd_of" for kind, _target in write_targets):
        return _decision(
            OperationAction.CONFIRM,
            RiskLevel.HIGH,
            "dd of= writes raw bytes to a target path.",
            "dd_output",
            command,
        )

    legacy_match = _legacy_misuse_match(command)
    if legacy_match:
        return _decision(
            OperationAction.ALLOW,
            RiskLevel.MEDIUM,
            "Command matches a misuse-risk pattern; this is classified, not sandbox-blocked.",
            f"misuse_pattern:{legacy_match}",
            command,
        )

    return _decision(
        OperationAction.ALLOW,
        RiskLevel.LOW,
        "No high-risk shell operation detected.",
        "default_allow",
        command,
    )


def is_eval_mode(argv: list[str] | None = None) -> bool:
    args = sys.argv[1:] if argv is None else argv
    return any(arg == "--eval" or arg == "-e" or arg.startswith("--eval=") for arg in args)


DEFAULT_CONFIRMATION_WAIT_SECONDS = 300.0

# How long the tool thread waits *past* the loop-owned deadline before it
# treats the modal as unreachable. Purely a backstop: the loop's
# ``asyncio.wait_for`` is what actually unmounts the selector.
_THREAD_BACKSTOP_GRACE_SECONDS = 5.0

# Module-level marker so the tool watchdog can reclaim a modal whose
# worker thread it is about to abandon. A single confirmation is pending
# at a time (one Turn owns the tool loop), so one slot is enough; the
# GIL makes the read-modify-write below atomic in practice, and the
# watchdog's reclaim is best-effort by design.
_PENDING_CONFIRMATION: Any = None


def _mark_confirmation_pending() -> None:
    """Record the loop and task that own the mounted confirmation modal."""
    global _PENDING_CONFIRMATION
    import asyncio

    try:
        _PENDING_CONFIRMATION = (asyncio.get_running_loop(), asyncio.current_task())
    except RuntimeError:
        _PENDING_CONFIRMATION = None


def _clear_confirmation_pending() -> None:
    """Forget the pending marker once the modal is resolved or torn down."""
    global _PENDING_CONFIRMATION
    _PENDING_CONFIRMATION = None


def pending_confirmation_active() -> bool:
    """Whether a high-risk confirmation modal is currently mounted."""
    return _PENDING_CONFIRMATION is not None


def cancel_pending_confirmation() -> bool:
    """Tear down a mounted confirmation modal from another thread.

    Called by the tool watchdog when it abandons a wedged worker. A tool
    blocked on ``future.result()`` is abandoned, not killed, so without
    this the modal it is waiting on would stay mounted and keep the
    eager key bindings off the composer.

    Cancelling the owning *task* (rather than a bare future) is what
    makes the teardown correct: the ``CancelledError`` lands inside
    ``controller.run_selector``'s ``await``, so its ``finally`` unmounts
    the selector exactly the way a user-driven close does. The cancel is
    marshalled onto the owning loop because ``Task.cancel`` is not
    thread-safe. Returns True when a live modal was reclaimed.
    """
    global _PENDING_CONFIRMATION
    entry = _PENDING_CONFIRMATION
    _PENDING_CONFIRMATION = None
    if not entry:
        return False
    loop, task = entry
    if loop is None or task is None or task.done():
        return False
    try:
        loop.call_soon_threadsafe(task.cancel)
    except RuntimeError:
        return False
    return True


def confirmation_wait_seconds() -> float:
    """How long a mounted confirmation modal waits before denying.

    Kept strictly below the tool watchdog so the modal is always torn
    down by the loop's own deadline while the worker that is waiting on
    it is still alive. A tool stage that is genuinely slow is the
    watchdog's business, not the confirmation's.
    """
    from core.state import runtime_config

    try:
        config = runtime_config()
    except Exception:
        config = {}
    try:
        configured = float(config.get("confirmation_wait_sec", 0) or 0)
    except Exception:
        configured = 0.0
    if configured <= 0:
        configured = DEFAULT_CONFIRMATION_WAIT_SECONDS

    # Import lazily: core.tool_executor is the module that owns the
    # watchdog value, and importing it at module scope would create a
    # configuration cycle.
    try:
        from core.tool_executor import DEFAULT_TOOL_WATCHDOG_SECONDS

        watchdog_default = float(DEFAULT_TOOL_WATCHDOG_SECONDS)
    except Exception:
        watchdog_default = 0.0
    try:
        watchdog = float(config.get("tool_watchdog_sec", watchdog_default))
    except Exception:
        watchdog = watchdog_default
    if watchdog > 0:
        margin = min(1.0, watchdog / 2.0)
        configured = min(configured, watchdog - margin)
    return configured


def is_confirmation_available(*, eval_mode: bool | None = None) -> bool:
    """Return whether an interactive high-risk confirmation can be requested."""
    active_eval_mode = eval_mode if eval_mode is not None else is_eval_mode()
    if active_eval_mode:
        return False
    stdin_tty = bool(getattr(sys.stdin, "isatty", lambda: False) ())
    # A live persistent terminal owns stdin: a raw ``input()`` here would
    # race the Application's own input reader for the same PTY and corrupt
    # the composer (the "Type 'yes' ..." bytes leaking into the draft).
    # Confirmation is still available in that mode — it routes through
    # the in-Application yes/no modal in ``prompt_for_confirmation`` —
    # but only when the live-terminal loop is healthy.
    stdin_tty = stdin_tty or _live_confirmation_loop() is not None
    stdout_tty = bool(getattr(sys.stdout, "isatty", lambda: False) ())
    return stdin_tty and (stdout_tty or _live_confirmation_loop() is not None)


def _live_confirmation_loop() -> Any:
    """Return the live terminal's event loop, if one is registered.

    The CLI registers its persistent-terminal event loop here at startup
    so tool threads can hand the high-risk confirmation to the
    in-Application modal instead of stealing stdin. The registration is
    a plain module attribute; no import of ``pawnlogic.*`` happens here
    (``core`` must stay UI-agnostic).
    """
    loop = getattr(is_confirmation_available, "_live_loop", None)
    if loop is not None and loop.is_closed():
        return None
    return loop


def register_confirmation_loop(loop: Any) -> None:
    """Register (or clear, with ``None``) the live-terminal event loop."""
    is_confirmation_available._live_loop = loop  # type: ignore[attr-defined]


async def run_confirmation_modal(
    decision: OperationDecision, timeout: float | None = None
) -> bool:
    """Run the high-risk confirmation as an in-Application yes/no selector.

    The deadline is owned **here, on the loop**, not by the tool thread
    waiting for this coroutine. That is the whole point of 0.3.12 D1: a
    thread-side ``future.result(timeout=...)`` expiring leaves this
    coroutine parked inside ``controller.run_selector`` on ``await
    future``, so the ``finally`` that unmounts the modal never runs and
    the selector stays installed for the rest of the session. Wrapping
    the await in ``asyncio.wait_for`` guarantees the unmount happens on
    the loop that owns the selector.

    Returns ``False`` on timeout, on cancellation, and when no controller
    is registered — the caller fails closed in every one of those cases.
    """
    import asyncio

    from pawnlogic.confirm_selector import ConfirmOperationSelector

    controller = getattr(is_confirmation_available, "_live_controller", None)
    if controller is None:
        return False
    wait_seconds = confirmation_wait_seconds() if timeout is None else float(timeout)
    selector = ConfirmOperationSelector(decision, timeout_seconds=wait_seconds)
    _mark_confirmation_pending()
    try:
        try:
            return bool(
                await asyncio.wait_for(
                    controller.run_selector(lambda: selector), timeout=wait_seconds
                )
            )
        except (asyncio.TimeoutError, TimeoutError):
            # wait_for cancelled the inner await, so run_selector's
            # finally already unmounted the selector.
            return False
        except asyncio.CancelledError:
            return False
    finally:
        _clear_confirmation_pending()


def register_confirmation_controller(controller: Any) -> None:
    """Register the live-terminal controller used for confirmation modals."""
    is_confirmation_available._live_controller = controller  # type: ignore[attr-defined]


def prompt_for_confirmation(decision: OperationDecision) -> bool:
    """Prompt the user to approve a high-risk operation.

    With a live persistent terminal, the confirmation is an
    in-Application yes/no modal scheduled onto the terminal's event
    loop (this callback runs on a tool thread, so the coroutine is
    marshalled with ``run_coroutine_threadsafe``). Without one, the
    synchronous readline prompt below is unchanged.
    """
    loop = _live_confirmation_loop()
    controller = getattr(is_confirmation_available, "_live_controller", None)
    if loop is not None and controller is not None:
        import asyncio

        wait_seconds = confirmation_wait_seconds()
        future = asyncio.run_coroutine_threadsafe(
            run_confirmation_modal(decision, timeout=wait_seconds), loop
        )
        try:
            # Backstop only, and strictly longer than the loop-side
            # deadline: the modal must always be torn down by the code
            # that mounted it, never by this thread walking away.
            return bool(
                future.result(timeout=wait_seconds + _THREAD_BACKSTOP_GRACE_SECONDS)
            )
        except Exception:
            # The loop did not answer in time. Best-effort cancel so a
            # still-running coroutine releases the modal; one that has
            # already run its own wait_for teardown is left alone.
            future.cancel()
            return False
    print("High-risk host shell operation requires confirmation.")
    print(f"Risk: {decision.risk.value}")
    print(f"Reason: {decision.reason}")
    print(f"Rule: {decision.matched_rule}")
    print(f"Command: {decision.redacted_command}")
    answer = input("Type 'yes' to run this command: ")
    return answer.strip().lower() == "yes"


def audit_operation_decision(
    decision: OperationDecision,
    *,
    operation_type: str,
    cwd: str | Path,
    interactive: bool,
) -> None:
    """Write an operation-policy decision to the existing JSONL audit logger."""
    record = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "operation_type": operation_type,
        "action": decision.action.value,
        "risk": decision.risk.value,
        "reason": decision.reason,
        "matched_rule": decision.matched_rule,
        "redacted_command": decision.redacted_command,
        "cwd": str(cwd),
        "interactive": bool(interactive),
    }
    _write_audit_record(record)


def _write_audit_record(record: dict[str, object]) -> None:
    try:
        from core import logger as logger_mod

        if getattr(logger_mod, "_audit_logger", None) is None:
            return
        logger_mod.get_audit_logger().info(json.dumps(record, ensure_ascii=False))
    except Exception:
        pass


__all__ = [
    "OperationAction",
    "OperationDecision",
    "RiskLevel",
    "audit_operation_decision",
    "classify_shell_command",
    "is_confirmation_available",
    "is_eval_mode",
    "prompt_for_confirmation",
    "redact_command",
]
