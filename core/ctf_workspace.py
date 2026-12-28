"""CTF workspace metadata and writeup helpers."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import tempfile
from typing import Any


CTF_METADATA_FILENAME = "ctf.json"
CTF_WRITEUP_FILENAME = "writeup.md"
MAX_CTF_ITEMS = 100
_SECRET_KEY_RE = re.compile(
    r"(^|[^A-Za-z0-9])(api[_-]?key|token|secret|password|private[_-]?key)($|[^A-Za-z0-9])",
    re.IGNORECASE,
)


class CTFMetadataError(Exception):
    """Base error for CTF workspace metadata operations."""


class CTFMetadataReadError(CTFMetadataError):
    """Raised when an existing CTF metadata file cannot be parsed safely."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clean_text(value: Any, max_len: int = 240) -> str:
    text = str(value or "").replace("\x00", "").strip()
    text = " ".join(text.split())
    return text[:max_len]


def _clean_list(values: Any, max_items: int = MAX_CTF_ITEMS) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        raw_items = [values]
    elif isinstance(values, set):
        raw_items = sorted(values, key=str)
    elif isinstance(values, list | tuple | set):
        raw_items = list(values)
    else:
        raw_items = [values]

    cleaned: list[str] = []
    seen: set[str] = set()
    for value in raw_items:
        item = _clean_text(value, 500)
        if not item or item in seen:
            continue
        cleaned.append(item)
        seen.add(item)
    return cleaned[-max_items:]


def _workspace_path(workspace_dir: str | Path) -> Path:
    return Path(workspace_dir).expanduser()


def _append_unique_bounded(values: list[str], item: str) -> None:
    if item and item not in values:
        values.append(item)
    if len(values) > MAX_CTF_ITEMS:
        del values[:-MAX_CTF_ITEMS]


def _atomic_write_text(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
            tmp_path = Path(handle.name)
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None and tmp_path.exists():
            with suppress(OSError):
                tmp_path.unlink()


@dataclass(slots=True)
class CTFMetadata:
    challenge_name: str = ""
    category: str = ""
    source: str = ""
    artifacts: list[str] = field(default_factory=list)
    remote_targets: list[str] = field(default_factory=list)
    flag_candidates: list[str] = field(default_factory=list)
    status: str = "draft"
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def new(cls, *, challenge_name: str = "", category: str = "", source: str = "") -> CTFMetadata:
        now = _now()
        return cls(
            challenge_name=_clean_text(challenge_name),
            category=_clean_text(category, 80),
            source=_clean_text(source, 500),
            created_at=now,
            updated_at=now,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CTFMetadata:
        return cls(
            challenge_name=_clean_text(data.get("challenge_name")),
            category=_clean_text(data.get("category"), 80),
            source=_clean_text(data.get("source"), 500),
            artifacts=_clean_list(data.get("artifacts")),
            remote_targets=_clean_list(data.get("remote_targets")),
            flag_candidates=_clean_list(data.get("flag_candidates")),
            status=_clean_text(data.get("status") or "draft", 40) or "draft",
            created_at=_clean_text(data.get("created_at"), 40),
            updated_at=_clean_text(data.get("updated_at"), 40),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "challenge_name": self.challenge_name,
            "category": self.category,
            "source": self.source,
            "artifacts": list(self.artifacts),
            "remote_targets": list(self.remote_targets),
            "flag_candidates": list(self.flag_candidates),
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def touch(self) -> None:
        if not self.created_at:
            self.created_at = _now()
        self.updated_at = _now()


def metadata_path(workspace_dir: str | Path) -> Path:
    return _workspace_path(workspace_dir) / CTF_METADATA_FILENAME


def writeup_path(workspace_dir: str | Path) -> Path:
    return _workspace_path(workspace_dir) / CTF_WRITEUP_FILENAME


def load_ctf_metadata(workspace_dir: str | Path, *, strict: bool = False) -> CTFMetadata | None:
    path = metadata_path(workspace_dir)
    if not path.exists():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        if strict:
            raise CTFMetadataReadError(f"Unable to read CTF metadata at {path}: {exc}") from exc
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        if strict:
            raise CTFMetadataReadError(f"Invalid CTF metadata JSON at {path}: {exc}") from exc
        return None
    if not isinstance(data, dict):
        if strict:
            raise CTFMetadataReadError(f"CTF metadata at {path} must contain a JSON object")
        return None
    return CTFMetadata.from_dict(data)


def save_ctf_metadata(workspace_dir: str | Path, metadata: CTFMetadata) -> Path:
    metadata.touch()
    path = metadata_path(workspace_dir)
    payload = json.dumps(metadata.to_dict(), indent=2, ensure_ascii=False) + "\n"
    _atomic_write_text(path, payload)
    return path


def init_ctf_metadata(
    workspace_dir: str | Path,
    *,
    challenge_name: str = "",
    category: str = "",
    source: str = "",
) -> CTFMetadata:
    existing = load_ctf_metadata(workspace_dir, strict=True)
    metadata = existing or CTFMetadata.new()
    if challenge_name:
        metadata.challenge_name = _clean_text(challenge_name)
    if category:
        metadata.category = _clean_text(category, 80)
    if source:
        metadata.source = _clean_text(source, 500)
    metadata.status = metadata.status or "draft"
    save_ctf_metadata(workspace_dir, metadata)
    return metadata


def add_artifact(workspace_dir: str | Path, artifact: str) -> CTFMetadata:
    metadata = load_ctf_metadata(workspace_dir, strict=True) or CTFMetadata.new()
    item = _clean_text(artifact, 500)
    _append_unique_bounded(metadata.artifacts, item)
    save_ctf_metadata(workspace_dir, metadata)
    return metadata


def add_remote_target(workspace_dir: str | Path, target: str) -> CTFMetadata:
    metadata = load_ctf_metadata(workspace_dir, strict=True) or CTFMetadata.new()
    item = _clean_text(target, 500)
    _append_unique_bounded(metadata.remote_targets, item)
    save_ctf_metadata(workspace_dir, metadata)
    return metadata


def add_flag_candidate(workspace_dir: str | Path, flag: str) -> CTFMetadata:
    metadata = load_ctf_metadata(workspace_dir, strict=True) or CTFMetadata.new()
    item = _clean_text(flag, 500)
    _append_unique_bounded(metadata.flag_candidates, item)
    if item:
        metadata.status = "flag-candidate"
    save_ctf_metadata(workspace_dir, metadata)
    return metadata


def confirm_flag_candidate(workspace_dir: str | Path, flag: str = "") -> CTFMetadata:
    metadata = load_ctf_metadata(workspace_dir, strict=True) or CTFMetadata.new()
    item = _clean_text(flag, 500)
    _append_unique_bounded(metadata.flag_candidates, item)
    if not metadata.flag_candidates:
        return metadata
    metadata.status = "solved"
    save_ctf_metadata(workspace_dir, metadata)
    return metadata


def ctf_audit_metadata(workspace_dir: str | Path) -> dict[str, Any] | None:
    metadata = load_ctf_metadata(workspace_dir)
    if metadata is None:
        return None
    payload = {
        "challenge_name": metadata.challenge_name,
        "category": metadata.category,
        "workspace": str(Path(workspace_dir).expanduser()),
        "status": metadata.status,
    }
    if metadata.artifacts:
        payload["artifacts"] = list(metadata.artifacts)
    if metadata.remote_targets:
        payload["remote_targets"] = list(metadata.remote_targets)
    if metadata.flag_candidates:
        payload["flag_candidates"] = list(metadata.flag_candidates)
    return {
        key: value
        for key, value in payload.items()
        if value is not None and value != "" and value != []
    }


def format_ctf_status(metadata: CTFMetadata | None, workspace_dir: str | Path) -> str:
    if metadata is None:
        return (
            "No CTF metadata found.\n"
            f"Workspace: {Path(workspace_dir).expanduser()}\n"
            "Start with: /ctf init <challenge name>"
        )

    def _items(values: list[str]) -> str:
        return ", ".join(values) if values else "-"

    return "\n".join([
        "CTF workspace metadata",
        f"  Challenge : {metadata.challenge_name or '-'}",
        f"  Category  : {metadata.category or '-'}",
        f"  Source    : {metadata.source or '-'}",
        f"  Status    : {metadata.status or '-'}",
        f"  Artifacts : {_items(metadata.artifacts)}",
        f"  Remotes   : {_items(metadata.remote_targets)}",
        f"  Flags     : {_items(metadata.flag_candidates)}",
        f"  Updated   : {metadata.updated_at or '-'}",
    ])


def _redact_line(line: str) -> str:
    if _SECRET_KEY_RE.search(line):
        return "[redacted sensitive line]"
    return line


def _escape_table_cell(value: Any) -> str:
    text = _clean_text(value, 500)
    if not text:
        return "-"
    return text.replace("|", r"\|").replace("`", r"\`")


def _summarize_messages(messages: list[Any], max_items: int = 12) -> list[str]:
    items: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role", "")).strip()
        if role not in {"user", "assistant", "tool"}:
            continue
        content = str(message.get("content") or "").strip()
        if not content:
            continue
        first_line = _redact_line(content.splitlines()[0].strip())
        if len(first_line) > 180:
            first_line = first_line[:177] + "..."
        items.append(f"- {role}: {first_line}")
        if len(items) >= max_items:
            break
    return items


def build_ctf_writeup(
    *,
    metadata: CTFMetadata,
    messages: list[Any],
    session_id: str = "",
) -> str:
    solved = metadata.status == "solved" and bool(metadata.flag_candidates)
    title = metadata.challenge_name or "Untitled CTF Challenge"
    if solved:
        flag_text = metadata.flag_candidates[-1]
    elif metadata.flag_candidates:
        flag_text = f"Unconfirmed flag candidate: {metadata.flag_candidates[-1]}"
    else:
        flag_text = "Draft: no confirmed flag candidate recorded."
    status = "solved" if solved else (metadata.status or "draft")
    evidence = _summarize_messages(messages)
    if not evidence:
        evidence = ["- No conversation evidence recorded yet."]

    artifacts = metadata.artifacts or ["-"]
    remotes = metadata.remote_targets or ["-"]

    lines = [
        f"# {title} Writeup",
        "",
        "| Field | Value |",
        "|------|-------|",
        f"| Challenge | {_escape_table_cell(title)} |",
        f"| Category | {_escape_table_cell(metadata.category)} |",
        f"| Source | {_escape_table_cell(metadata.source)} |",
        f"| Status | {_escape_table_cell(status)} |",
        f"| Session | {_escape_table_cell(session_id)} |",
        "",
        "## Environment",
        "",
        "- Workspace metadata: `ctf.json`",
        f"- Updated: {metadata.updated_at or '-'}",
        "",
        "## Artifacts",
        "",
    ]
    lines.extend(f"- {item}" for item in artifacts)
    lines.extend([
        "",
        "## Remote Targets",
        "",
    ])
    lines.extend(f"- {item}" for item in remotes)
    lines.extend([
        "",
        "## Approach",
        "",
        "Draft notes generated from the recorded PawnLogic session. Review and edit before submission.",
        "",
        "## Evidence",
        "",
    ])
    lines.extend(evidence)
    lines.extend([
        "",
        "## Exploit Or Script",
        "",
        "Add final exploit commands or script snippets here.",
        "",
        "## Flag",
        "",
        flag_text,
        "",
        "## Lessons Learned",
        "",
        "- Add challenge-specific lessons after verification.",
        "",
        "## Attribution",
        "",
        "CTF skill packs, if used, should be attributed according to `THIRD_PARTY_NOTICES.md`.",
        "",
    ])
    return "\n".join(lines)


def export_ctf_writeup(
    workspace_dir: str | Path,
    *,
    messages: list[Any],
    session_id: str = "",
) -> Path:
    metadata = load_ctf_metadata(workspace_dir, strict=True) or CTFMetadata.new()
    save_ctf_metadata(workspace_dir, metadata)
    output = writeup_path(workspace_dir)
    _atomic_write_text(
        output,
        build_ctf_writeup(metadata=metadata, messages=messages, session_id=session_id),
    )
    return output


# ════════════════════════════════════════════════════════
# Challenge directory layout (see AGENT.md, "CTF Challenge Directory Layout").
# ════════════════════════════════════════════════════════

CTF_LAYOUT_DIRS = ("evidence", "scripts")
CTF_README_FILENAME = "README.md"
CTF_MEMORY_FILENAME = "memory.md"
CTF_LAYOUT_FILES = (
    CTF_README_FILENAME,
    CTF_MEMORY_FILENAME,
    CTF_WRITEUP_FILENAME,
    CTF_METADATA_FILENAME,
)
_ACTIVE_MAP_FILENAME = "ctf_active.json"
_NUMBERED_DIR_RE = re.compile(r"^challenge-(\d+)$")
_UNSAFE_DIR_CHARS_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_STATEMENT_STEMS = {
    "challenge",
    "task",
    "description",
    "problem",
    "statement",
    "\u9898\u76ee",
    "\u9898\u9762",
}
_STATEMENT_SUFFIXES = {"", ".txt", ".md", ".markdown"}
_ATTACHMENT_SUFFIXES = {
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar",
    ".bin", ".elf", ".exe", ".pcap", ".pcapng", ".cap", ".apk", ".jar",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".pdf", ".so", ".dll",
    ".wasm", ".img", ".iso", ".raw", ".dmp", ".mem", ".vmem", ".class",
    ".pyc", ".o", ".out",
}
_COMPOUND_SUFFIXES = (".tar.gz", ".tar.bz2", ".tar.xz")


def sanitize_challenge_dirname(name: str) -> str:
    """Turn a challenge title or attachment name into a safe directory name."""
    text = str(name or "").replace("\x00", "").strip()
    text = text.replace("\\", "/").rstrip("/")
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    text = _UNSAFE_DIR_CHARS_RE.sub("-", text)
    text = re.sub(r"\s+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip(" .-_")
    if text in {"", ".", ".."}:
        return ""
    return text[:80].strip(" .-_")


def is_challenge_workspace(path: str | Path) -> bool:
    """Return True when *path* is already a challenge directory of this layout."""
    directory = Path(path).expanduser()
    if not directory.is_dir():
        return False
    if (directory / CTF_METADATA_FILENAME).is_file():
        return True
    return all((directory / name).is_dir() for name in CTF_LAYOUT_DIRS)


def _is_within(path: Path, base: Path) -> bool:
    """Return True when *path* resolves to *base* or a directory under it."""
    try:
        resolved = path.expanduser().resolve()
        base_resolved = base.expanduser().resolve()
    except OSError:
        return False
    return resolved == base_resolved or base_resolved in resolved.parents


def _attachment_stem(filename: str) -> str:
    lowered = filename.lower()
    for suffix in _COMPOUND_SUFFIXES:
        if lowered.endswith(suffix):
            return filename[: -len(suffix)]
    return Path(filename).stem


def _visible_files(directory: Path) -> list[Path]:
    try:
        entries = list(directory.iterdir())
    except OSError:
        return []
    return sorted(
        (
            entry
            for entry in entries
            if not entry.name.startswith(".") and entry.is_file()
        ),
        key=lambda item: item.name,
    )


def _is_statement_file(path: Path) -> bool:
    suffix = path.suffix.lower()
    stem = path.stem.lower() if suffix else path.name.lower()
    return stem in _STATEMENT_STEMS and suffix in _STATEMENT_SUFFIXES


def _title_from_statement(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")[:4096]
    except OSError:
        return ""
    lines = [line.strip() for line in text.splitlines()]
    for line in lines:
        match = re.match(r"^#{1,6}\s+(.+?)\s*#*$", line)
        if match:
            return match.group(1).strip()
    for line in lines:
        match = re.match(r"^(?:title|name|\u9898\u76ee|\u6807\u9898)\s*[:\uff1a]\s*(.+)$", line, re.IGNORECASE)
        if match:
            return match.group(1).strip()
    for line in lines:
        if _is_category_line(line):
            continue
        if line and len(line) <= 80 and not line.startswith(("```", "{", "<")):
            return line
    return ""


_CATEGORY_LINE_RE = re.compile(
    r"^(?:[-*+]\s+)?(?:\*\*|__)?\s*"
    r"(?:category|type|challenge\s+type|\u7c7b\u578b|\u5206\u7c7b|\u9898\u578b|\u9898\u76ee\u7c7b\u578b|\u9898\u76ee\u5206\u7c7b)"
    r"\s*(?:\*\*|__)?\s*[:\uff1a]\s*(?:\*\*|__)?\s*(.+?)\s*(?:\*\*|__)?\s*$",
    re.IGNORECASE,
)
# Recognized CTF types and aliases -> short lowercase directory token.
_CATEGORY_ALIASES: dict[str, str] = {
    "pwn": "pwn", "pwnable": "pwn", "binary": "pwn", "binary exploitation": "pwn",
    "exploitation": "pwn", "\u4e8c\u8fdb\u5236": "pwn", "\u4e8c\u8fdb\u5236\u6f0f\u6d1e": "pwn",
    "\u6f0f\u6d1e\u5229\u7528": "pwn",
    "web": "web", "web security": "web",
    "reverse": "reverse", "reversing": "reverse", "rev": "reverse", "re": "reverse",
    "reverse engineering": "reverse", "\u9006\u5411": "reverse", "\u9006\u5411\u5de5\u7a0b": "reverse",
    "crypto": "crypto", "cryptography": "crypto", "\u5bc6\u7801": "crypto", "\u5bc6\u7801\u5b66": "crypto",
    "\u5bc6\u7801\u5206\u6790": "crypto",
    "misc": "misc", "miscellaneous": "misc", "\u6742\u9879": "misc",
    "forensics": "forensics", "forensic": "forensics", "digital forensics": "forensics",
    "\u53d6\u8bc1": "forensics", "\u6570\u5b57\u53d6\u8bc1": "forensics", "\u7535\u5b50\u53d6\u8bc1": "forensics",
    "osint": "osint", "open source intelligence": "osint", "\u5f00\u6e90\u60c5\u62a5": "osint",
    "malware": "malware", "malware analysis": "malware", "\u6076\u610f\u8f6f\u4ef6": "malware",
    "\u6076\u610f\u4ee3\u7801": "malware", "\u75c5\u6bd2\u5206\u6790": "malware",
}


def normalize_challenge_category(value: str) -> str:
    """Map a category label to pwn/web/reverse/crypto/misc/forensics/osint/malware.

    Returns "" when the label is not a recognized CTF type. Never guesses.
    """
    text = str(value or "").replace("\x00", "").strip().strip("`*_[](){}\"'").strip()
    if not text:
        return ""
    lowered = " ".join(text.lower().split())
    if lowered in _CATEGORY_ALIASES:
        return _CATEGORY_ALIASES[lowered]
    # "pwn/heap", "Web - XSS", "crypto (rsa)": look at the leading label only.
    head = re.split(r"[\s/|,\uff0c\u3001(\uff08:\uff1a\-]+", lowered, maxsplit=1)[0].strip()
    if head and head != lowered and head in _CATEGORY_ALIASES:
        return _CATEGORY_ALIASES[head]
    compact = lowered.replace(" ", "")
    return _CATEGORY_ALIASES.get(compact, "")


def _is_category_line(line: str) -> bool:
    return bool(_CATEGORY_LINE_RE.match(line.strip()))


def _category_from_statement(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")[:8192]
    except OSError:
        return ""
    found: set[str] = set()
    for raw in text.splitlines():
        match = _CATEGORY_LINE_RE.match(raw.strip())
        if match:
            token = normalize_challenge_category(match.group(1))
            if token:
                found.add(token)
    # Conflicting category lines are not reliable.
    return found.pop() if len(found) == 1 else ""


def _single_statement(directory: Path) -> Path | None:
    statements = [item for item in _visible_files(directory) if _is_statement_file(item)]
    return statements[0] if len(statements) == 1 else None


def obvious_challenge_category(directory: str | Path) -> str:
    """Return the normalized type written in the single statement file, else ""."""
    statement = _single_statement(Path(directory).expanduser())
    if statement is None:
        return ""
    return _category_from_statement(statement)


def apply_category_prefix(name: str, category: str) -> str:
    """Return ``<type>-<name>`` unless *name* already carries that type prefix."""
    if not name or not category:
        return name
    lowered = name.lower()
    if lowered.startswith(category + "-") or lowered.startswith(category + "_"):
        return name
    return f"{category}-{name}"


def obvious_challenge_name(directory: str | Path) -> str:
    """Return a challenge name that is obvious from files in *directory*, else ""."""
    base = Path(directory).expanduser()
    files = _visible_files(base)
    statements = [item for item in files if _is_statement_file(item)]
    if len(statements) == 1:
        title = _title_from_statement(statements[0])
        name = sanitize_challenge_dirname(title) if title else ""
        return name or sanitize_challenge_dirname(_attachment_stem(statements[0].name))
    if len(files) == 1:
        return sanitize_challenge_dirname(_attachment_stem(files[0].name))
    attachments = [
        item
        for item in files
        if item.suffix.lower() in _ATTACHMENT_SUFFIXES
        or item.name.lower().endswith(_COMPOUND_SUFFIXES)
    ]
    if len(attachments) == 1:
        return sanitize_challenge_dirname(_attachment_stem(attachments[0].name))
    return ""


def _next_numbered_dirname(parent: Path, prefix: str = "challenge") -> str:
    pattern = _NUMBERED_DIR_RE if prefix == "challenge" else re.compile(
        r"^" + re.escape(prefix) + r"-(\d+)$"
    )
    used: set[int] = set()
    existing: set[str] = set()
    try:
        for entry in parent.iterdir():
            existing.add(entry.name)
            match = pattern.match(entry.name)
            if match:
                used.add(int(match.group(1)))
    except OSError:
        pass
    number = 1
    while number in used or f"{prefix}-{number:02d}" in existing:
        number += 1
    return f"{prefix}-{number:02d}"


def _dir_is_empty(path: Path) -> bool:
    try:
        return not any(path.iterdir())
    except OSError:
        return False


def _child_reusable(parent: Path, candidate: Path) -> bool:
    """Return True when an existing child dir may be reused as the challenge.

    A symlinked child that resolves outside *parent* is never reused:
    adopting it would write the layout (including scripts/) into an
    external directory the operator did not choose.
    """
    if not candidate.is_dir() or not _is_within(candidate, parent):
        return False
    return is_challenge_workspace(candidate) or _dir_is_empty(candidate)


def _available_child(parent: Path, name: str) -> Path:
    """Pick parent/name, reusing it when it is a challenge dir or empty."""
    candidate = parent / name
    if not candidate.exists() and not candidate.is_symlink():
        return candidate
    if _child_reusable(parent, candidate):
        return candidate
    index = 2
    while True:
        alternative = parent / f"{name}-{index}"
        if not alternative.exists() and not alternative.is_symlink():
            return alternative
        if _child_reusable(parent, alternative):
            return alternative
        index += 1


def _active_map_path() -> Path:
    raw = os.environ.get("PAWNLOGIC_HOME")
    home = Path(raw).expanduser() if raw else Path.home() / ".pawnlogic"
    return home / _ACTIVE_MAP_FILENAME


def _load_active_map() -> dict[str, str]:
    path = _active_map_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}


def remember_active_challenge(base_dir: str | Path, challenge_dir: str | Path) -> None:
    """Record which challenge directory was initialized from *base_dir*."""
    mapping = _load_active_map()
    mapping[str(Path(base_dir).expanduser().resolve())] = str(
        Path(challenge_dir).expanduser().resolve()
    )
    path = _active_map_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(path, json.dumps(mapping, indent=2, ensure_ascii=False) + "\n")
    except OSError:
        pass


def active_challenge_for(base_dir: str | Path) -> Path | None:
    base = Path(base_dir).expanduser()
    recorded = _load_active_map().get(str(base.resolve()))
    if not recorded:
        return None
    candidate = Path(recorded)
    # The active map is a hint, not an authority: a stale or tampered record
    # must not redirect challenge writes outside the working directory.
    if candidate.is_dir() and is_challenge_workspace(candidate) and _is_within(candidate, base):
        return candidate
    return None


def _readme_template(name: str, category: str, source: str, status: str) -> str:
    return (
        f"# {name or 'Challenge'}\n\n"
        f"- Category: {category or '-'}\n"
        f"- Target: {source or '-'}\n"
        f"- Status: {status or 'draft'}\n\n"
        "## Statement\n\n"
        "Paste the challenge statement here.\n"
    )


def _memory_template() -> str:
    return (
        "# Memory\n\n"
        "Findings, hypotheses, and next steps while solving this challenge.\n\n"
        "## Findings\n\n"
        "## Hypotheses\n\n"
        "## Next steps\n"
    )


def _writeup_template(name: str) -> str:
    return f"# {name or 'Challenge'} Writeup\n\nWrite the writeup here after solving.\n"


def _create_if_missing(path: Path, content: str) -> bool:
    if path.exists():
        return False
    try:
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(content)
    except FileExistsError:
        return False
    return True


def ensure_challenge_layout(challenge_dir: str | Path, metadata: CTFMetadata) -> list[str]:
    """Create missing layout folders and files. Existing files are never overwritten."""
    directory = Path(challenge_dir).expanduser()
    created: list[str] = []
    directory.mkdir(parents=True, exist_ok=True)
    for name in CTF_LAYOUT_DIRS:
        target = directory / name
        if not target.exists():
            target.mkdir(parents=True, exist_ok=True)
            created.append(name + "/")
    name = metadata.challenge_name or directory.name
    templates = {
        CTF_README_FILENAME: _readme_template(name, metadata.category, metadata.source, metadata.status),
        CTF_MEMORY_FILENAME: _memory_template(),
        CTF_WRITEUP_FILENAME: _writeup_template(name),
    }
    for filename, content in templates.items():
        if _create_if_missing(directory / filename, content):
            created.append(filename)
    return created


def init_challenge_workspace(
    base_dir: str | Path,
    *,
    requested_name: str = "",
    category: str = "",
    source: str = "",
) -> tuple[Path, CTFMetadata, str]:
    """Create or fill the challenge directory for ``/ctf init``.

    Returns (challenge_dir, metadata, naming_reason).
    """
    base = Path(base_dir).expanduser()
    base.mkdir(parents=True, exist_ok=True)
    requested = sanitize_challenge_dirname(requested_name)
    given_category = normalize_challenge_category(category)
    # An explicit --category wins; if it is given but not a recognized type,
    # do not fall back to the statement.
    category_given = bool(str(category or "").strip())
    inferred_category = "" if category_given else obvious_challenge_category(base)
    type_token = given_category or inferred_category

    if is_challenge_workspace(base):
        target = base
        reason = "current directory is the challenge directory"
    elif requested:
        target = _available_child(base, apply_category_prefix(requested, type_token))
        reason = "name given to /ctf init"
        if type_token:
            reason += ", prefixed with the challenge type"
    else:
        active = active_challenge_for(base)
        obvious = obvious_challenge_name(base)
        if active is not None and active.resolve() != base.resolve():
            target = active
            reason = "challenge directory already initialized here"
        elif obvious:
            target = _available_child(base, apply_category_prefix(obvious, type_token))
            reason = "named from the challenge title or attachment"
            if type_token:
                reason += ", prefixed with the challenge type"
        elif type_token:
            target = base / _next_numbered_dirname(base, type_token)
            reason = "numbered automatically with the challenge type"
        else:
            target = base / _next_numbered_dirname(base)
            reason = "numbered automatically"

    existing = load_ctf_metadata(target, strict=True) if target.exists() else None
    display_name = _clean_text(requested_name) if requested else ""
    fallback_name = display_name or (existing.challenge_name if existing else "") or target.name
    # Re-running init on an existing challenge merges into its metadata:
    # fields already recorded (above all challenge_name) are preserved and
    # only gaps are filled from the new invocation.
    metadata = init_ctf_metadata(
        target,
        challenge_name="" if existing and existing.challenge_name else fallback_name,
        category="" if existing and existing.category else category,
        source="" if existing and existing.source else source,
    )
    if inferred_category and not metadata.category:
        metadata.category = inferred_category
        save_ctf_metadata(target, metadata)
    ensure_challenge_layout(target, metadata)
    remember_active_challenge(base, target)
    if target.resolve() != base.resolve():
        remember_active_challenge(target, target)
    return target, metadata, reason


def resolve_challenge_dir(session: Any, base_dir: str | Path | None = None) -> Path:
    """Find the challenge directory later /ctf commands should operate on."""
    if base_dir is None:
        base_dir = getattr(session, "cwd", "") or "."
    base = Path(base_dir).expanduser()
    remembered = getattr(session, "ctf_challenge_dir", "") if session is not None else ""
    if remembered:
        candidate = Path(remembered).expanduser()
        if candidate.is_dir() and is_challenge_workspace(candidate):
            try:
                resolved = candidate.resolve()
                base_resolved = base.resolve()
            except OSError:
                resolved = candidate
                base_resolved = base
            if resolved == base_resolved or base_resolved in resolved.parents:
                return candidate
    if is_challenge_workspace(base):
        return base
    active = active_challenge_for(base)
    if active is not None:
        return active
    if base.is_dir():
        try:
            children = [
                child
                for child in base.iterdir()
                if child.is_dir()
                and not child.name.startswith(".")
                and _is_within(child, base)
                and is_challenge_workspace(child)
            ]
        except OSError:
            children = []
        if len(children) == 1:
            return children[0]
        if len(children) > 1:
            return max(children, key=lambda child: (child / CTF_METADATA_FILENAME).stat().st_mtime if (child / CTF_METADATA_FILENAME).exists() else child.stat().st_mtime)
    return base


def challenge_write_target(cwd: str | Path, path: str) -> Path | None:
    """Map a challenge-layout relative path to the active challenge directory."""
    raw = str(path or "")
    if not raw or Path(raw).is_absolute() or raw.startswith("~"):
        return None
    normalized = raw[2:] if raw.startswith("./") else raw
    parts = Path(normalized).parts
    if not parts or ".." in parts:
        return None
    layout_hit = normalized in {
        CTF_README_FILENAME,
        CTF_MEMORY_FILENAME,
        CTF_WRITEUP_FILENAME,
    } or parts[0] in CTF_LAYOUT_DIRS
    if not layout_hit:
        return None
    base = Path(cwd).expanduser()
    challenge = resolve_challenge_dir(None, base)
    if not is_challenge_workspace(challenge):
        return None
    try:
        return resolve_within_challenge(challenge, normalized)
    except ValueError:
        return None


def challenge_write_target_or_none(cwd: str | Path, path: str) -> Path | None:
    """Best-effort challenge_write_target: any failure means no redirect."""
    try:
        return challenge_write_target(cwd, path)
    except Exception:
        return None


def challenge_write_target_for_active_mode(cwd: str | Path, path: str) -> Path | None:
    """Layout redirect target, only in a challenge-layout mode (ctf preset).

    In pentest mode layout filenames follow the ordinary session-workspace
    fence in the caller, so this returns None there.
    """
    try:
        from config.modes import current_mode_profile

        if current_mode_profile().workspace_layout != "challenge":
            return None
    except Exception:
        return None
    return challenge_write_target_or_none(cwd, path)


def resolve_within_challenge(challenge: Path, relative: str) -> Path:
    root = challenge.expanduser().resolve()
    resolved = (root / relative).resolve()
    resolved.relative_to(root)
    return resolved
