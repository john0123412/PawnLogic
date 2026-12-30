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
        # Root's home holds host credentials even when the agent is not root.
        Path("/root"),
    ]
    return [Path(os.path.realpath(os.path.expandvars(os.path.expanduser(str(p))))) for p in roots]


def _system_secret_files() -> list[Path]:
    files = [
        Path("/etc/shadow"),
        Path("/etc/gshadow"),
        Path("/etc/shadow-"),
        Path("/etc/gshadow-"),
    ]
    return [Path(os.path.realpath(path)) for path in files]


def _path_is_proc_environ(path: Path) -> bool:
    """True for process-environment dumps such as /proc/self/environ."""
    parts = path.parts
    return (
        len(parts) >= 4
        and parts[0] == "/"
        and parts[1] == "proc"
        and path.name == "environ"
    )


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
    if any(_is_within(path, root) for root in _sensitive_roots()):
        return True
    if any(path == secret or _is_within(path, secret) for secret in _system_secret_files()):
        return True
    return _path_is_proc_environ(path)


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
_WRAPPER_CODE_FLAGS = frozenset({"-c", "-e", "-r", "--eval"})
_SHELL_INTERPRETERS = frozenset(
    {"sh", "bash", "dash", "zsh", "ksh", "ash", "mksh", "csh", "tcsh"}
)
_COMMAND_PREFIXES = frozenset(
    {"env", "sudo", "command", "exec", "nice", "nohup", "builtin", "time"}
)
_PREFIX_FLAGS_WITH_ARG = frozenset(
    {
        "-u",
        "-g",
        "-C",
        "-D",
        "-h",
        "-p",
        "-r",
        "-t",
        "-U",
        "-n",
        "-T",
        "--user",
        "--group",
        "--unset",
        "--chdir",
        "--adjustment",
    }
)
_MAX_WRAPPER_DEPTH = 8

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


def _command_name(token: str) -> str:
    return Path(_strip_shell_token(token)).name.lower()


def _is_env_assignment(token: str) -> bool:
    if not token or token.startswith("-") or "=" not in token:
        return False
    key, _, _value = token.partition("=")
    return bool(key) and all(ch.isalnum() or ch == "_" for ch in key)


def _shell_dash_c_payload(args: list[str]) -> str | None:
    """Return the command string of a shell ``-c`` invocation, if present."""
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            index += 1
            continue
        is_command_flag = arg in {"-c", "--command"} or (
            arg.startswith("-")
            and not arg.startswith("--")
            and "c" in arg[1:]
        )
        if is_command_flag:
            if index + 1 < len(args):
                return args[index + 1]
            return None
        if arg.startswith("-"):
            index += 1
            continue
        return None
    return None


def _shell_wrapper_command(tokens: list[str]) -> str | None:
    """Extract the inner command of ``sh -c`` / ``bash -lc`` / ``busybox sh -c``.

    Prefixes such as ``sudo`` and ``env`` are skipped only for wrapper
    discovery so ``sudo echo ok`` still classifies as a sudo misuse pattern.
    """
    index = 0
    while index < len(tokens) and _is_env_assignment(tokens[index]):
        index += 1
    if index >= len(tokens):
        return None

    start_name = _command_name(tokens[index])
    if (
        start_name not in _SHELL_INTERPRETERS
        and start_name != "busybox"
        and start_name not in _COMMAND_PREFIXES
    ):
        return None

    scan_from = index
    while scan_from < len(tokens):
        token = tokens[scan_from]
        name = _command_name(token)
        if _is_env_assignment(token) or name in _COMMAND_PREFIXES or name == "busybox":
            scan_from += 1
            continue
        if token.startswith("-"):
            takes_arg = token in _PREFIX_FLAGS_WITH_ARG or token.split("=", 1)[0] in {
                "--user",
                "--group",
                "--unset",
                "--chdir",
                "--adjustment",
            }
            scan_from += 1
            if (
                takes_arg
                and scan_from < len(tokens)
                and not tokens[scan_from].startswith("-")
                and _command_name(tokens[scan_from]) not in _SHELL_INTERPRETERS
                and _command_name(tokens[scan_from]) != "busybox"
            ):
                scan_from += 1
            continue
        if name in _SHELL_INTERPRETERS:
            return _shell_dash_c_payload(tokens[scan_from + 1 :])
        return None
    return None


def _payload_command_candidates(code: str) -> list[str]:
    """Collect shell-like fragments embedded in interpreter inline code."""
    candidates = [code]
    literals = _code_string_literals(code)
    candidates.extend(literals)
    if len(literals) >= 2:
        candidates.append(" ".join(literals))
    unique: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        text = candidate.strip()
        if text and text not in seen:
            seen.add(text)
            unique.append(text)
    return unique


def _rebind_decision(
    decision: OperationDecision, command: str, rule_prefix: str
) -> OperationDecision:
    return OperationDecision(
        action=decision.action,
        risk=decision.risk,
        reason=decision.reason,
        matched_rule=f"{rule_prefix}{decision.matched_rule}",
        redacted_command=redact_command(command),
    )


def _stricter_decision(
    left: OperationDecision, right: OperationDecision
) -> OperationDecision:
    rank = {
        OperationAction.ALLOW: 0,
        OperationAction.CONFIRM: 1,
        OperationAction.DENY: 2,
    }
    return left if rank[left.action] >= rank[right.action] else right


def _classify_wrapper_payload(
    code: str,
    cwd: Path,
    workspace: Path,
    command: str,
    depth: int,
) -> OperationDecision | None:
    """Run full command classification against interpreter payload fragments."""
    strictest: OperationDecision | None = None
    for candidate in _payload_command_candidates(code):
        decision = classify_shell_command(
            candidate,
            cwd=cwd,
            workspace_dir=workspace,
            _depth=depth + 1,
        )
        if decision.action is OperationAction.ALLOW:
            continue
        rebound = _rebind_decision(decision, command, "wrapper_interpreter:")
        if rebound.action is OperationAction.DENY:
            return rebound
        strictest = rebound if strictest is None else _stricter_decision(strictest, rebound)
    return strictest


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
    writes a protected path, else None. Destructive commands hidden in the
    payload are classified separately by ``_classify_wrapper_payload``.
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


def classify_shell_command(
    command: str,
    *,
    cwd: str | Path,
    workspace_dir: str | Path | None = None,
    _depth: int = 0,
) -> OperationDecision:
    """Classify a host shell command before execution."""
    cwd_path = Path(cwd).expanduser().resolve()
    workspace = Path(workspace_dir or cwd_path).expanduser().resolve()
    tokens = _split_shell(command)

    if _depth > _MAX_WRAPPER_DEPTH:
        return _decision(
            OperationAction.DENY,
            RiskLevel.CRITICAL,
            "Nested shell or interpreter wrappers exceed the inspection depth.",
            "wrapper_depth_exceeded",
            command,
        )

    nested_decision: OperationDecision | None = None

    # Shell wrappers hide the real command in a -c string. Classify that
    # inner command with the same policy, including nested wrappers.
    shell_payload = _shell_wrapper_command(tokens)
    if shell_payload:
        nested_decision = _rebind_decision(
            classify_shell_command(
                shell_payload,
                cwd=cwd_path,
                workspace_dir=workspace,
                _depth=_depth + 1,
            ),
            command,
            "shell_wrapper:",
        )
        if nested_decision.action is OperationAction.DENY:
            return nested_decision

    # Wrapper interpreters (python3 -c, perl -e, ...) hide their real path
    # and redirection surface inside an inline code string. Extract it and
    # re-run the path/redirection checks against its contents, then classify
    # embedded shell fragments so destructive payloads cannot skip the gate.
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
        payload_decision = _classify_wrapper_payload(
            wrapper_code, cwd_path, workspace, command, _depth
        )
        if payload_decision is not None:
            if payload_decision.action is OperationAction.DENY:
                return payload_decision
            nested_decision = (
                payload_decision
                if nested_decision is None
                else _stricter_decision(nested_decision, payload_decision)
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
        allowed = _decision(
            OperationAction.ALLOW,
            RiskLevel.MEDIUM,
            "Command matches a misuse-risk pattern; this is classified, not sandbox-blocked.",
            f"misuse_pattern:{legacy_match}",
            command,
        )
        if nested_decision is not None and nested_decision.action is not OperationAction.ALLOW:
            return _stricter_decision(nested_decision, allowed)
        return allowed

    allowed = _decision(
        OperationAction.ALLOW,
        RiskLevel.LOW,
        "No high-risk shell operation detected.",
        "default_allow",
        command,
    )
    if nested_decision is not None and nested_decision.action is not OperationAction.ALLOW:
        return _stricter_decision(nested_decision, allowed)
    return allowed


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
