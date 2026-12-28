"""config/modes.py - mode profile presets (ctf / pentest) and resolution.

A mode profile is a declarative preset: which skill packs are visible to
retrieval, the default shell permission mode, a system-prompt overlay, the
workspace layout convention, network authorization guidance, preferred agent
phases, and optional preferred model aliases.

Built-in presets live here. Users may override a built-in preset or add a
new one with a JSON file at ``~/.pawnlogic/modes/<name>.json``; fields map
one-to-one onto :class:`ModeProfile` and unknown fields are an error, never
silently ignored. The active mode is resolved in this order:

    --mode flag > PAWNLOGIC_MODE env > persisted ~/.pawnlogic/mode.json > ctf

The active mode is process state, deliberately kept out of the session
dynamic-config snapshot: loading a saved session never switches the mode.
Only an explicit ``/mode <name>`` switch persists the choice.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

DEFAULT_MODE = "ctf"
MODE_ENV_VAR = "PAWNLOGIC_MODE"
MODE_STATE_FILENAME = "mode.json"
MODES_DIRNAME = "modes"

# Permission values a preset may default to. "auto" is deliberately excluded:
# switching modes must never land the user in auto-approve; it stays an
# explicit per-session /permission choice.
_PRESET_PERMISSION_MODES = frozenset({"strict", "ctf"})

# Skill packs usable in every mode: generic reporting/documentation helpers
# plus the project-local demo pack. Everything else belongs to exactly one
# built-in mode; packs in neither set are user-installed and stay visible in
# all modes (the mode filter only partitions the known bundled packs).
SHARED_SKILL_PACKS: frozenset[str] = frozenset({
    "case-review",
    "demo_stack_overflow",
    "diagram-generator",
    "docs-generator",
    "field-journal",
})

_CTF_SKILL_PACKS: frozenset[str] = frozenset({
    "ctf_app_system",
    "ctf_automation",
    "ctf_crypto",
    "ctf_forensics",
    "ctf_malware",
    "ctf_misc",
    "ctf_osint",
    "ctf_pwn",
    "ctf_reverse",
    "ctf_web",
    "heap_exploit",
    "solve_challenge",
})

_PENTEST_SKILL_PACKS: frozenset[str] = frozenset({
    "api-security",
    "apk-reverse",
    "attack-chain",
    "binary-diff",
    "browser-automation",
    "browser-extension-reverse",
    "case-review",
    "cloud-k8s",
    "code-audit",
    "database-security",
    "diagram-generator",
    "digital-forensics",
    "docs-generator",
    "dotnet-reverse",
    "edr-bypass-re",
    "email-security",
    "field-journal",
    "firmware-pentest",
    "ghidra-reverse",
    "go-rust-reverse",
    "hardware-security",
    "ida-reverse",
    "identity-federation",
    "js-reverse",
    "llm-security",
    "macos-reverse",
    "malware-analysis",
    "mobile-reverse",
    "ot-ics",
    "patch-diff-exploit",
    "pentest-tools",
    "protocol-reverse",
    "pwn-chain",
    "radare2",
    "radio-sdr",
    "reverse-engineering",
    "supply-chain-security",
    "thick-client",
    "threat-hunting",
    "wifi-wireless",
    "windows-ad",
})


class ModeConfigError(ValueError):
    """Raised for unknown mode names and invalid mode profile files."""


def _canonical_pack_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", str(value).strip()).lower()


@dataclass(frozen=True)
class ModeProfile:
    """One mode preset. ``skill_packs`` holds exact skills/ folder names."""

    name: str
    description: str
    skill_packs: frozenset[str]
    permission_mode: str = "strict"
    prompt_overlay: str = ""
    workspace_layout: str = "custom"
    network_env: str = ""
    network_guidance: str = ""
    phases: tuple[str, ...] = ("GENERAL",)
    preferred_model_aliases: tuple[str, ...] = ()

    def allows_skill_pack(self, folder_name: str) -> bool:
        """Whether retrieval may surface ``folder_name`` in this mode.

        Shared packs and packs unknown to every built-in preset
        (user-installed) are always allowed; known packs of another mode
        are not.
        """
        canonical = _canonical_pack_name(folder_name)
        if canonical in {_canonical_pack_name(p) for p in self.skill_packs}:
            return True
        if canonical in {_canonical_pack_name(p) for p in SHARED_SKILL_PACKS}:
            return True
        known = _CTF_SKILL_PACKS | _PENTEST_SKILL_PACKS | SHARED_SKILL_PACKS
        return canonical not in {_canonical_pack_name(p) for p in known}

    def summary_lines(self) -> list[str]:
        lines = [
            f"mode: {self.name} - {self.description}",
            f"  permission default: {self.permission_mode}",
            f"  workspace layout: {self.workspace_layout}",
            f"  skill packs: {len(self.skill_packs)} "
            f"(including {len(SHARED_SKILL_PACKS)} shared)",
            f"  preferred phases: {', '.join(self.phases)}",
        ]
        if self.network_env:
            lines.append(f"  network authorization env: {self.network_env}")
        if self.preferred_model_aliases:
            lines.append(
                "  preferred model aliases: "
                + ", ".join(self.preferred_model_aliases)
            )
        return lines


_CTF_OVERLAY = (
    "=== Mode: ctf ===\n"
    "You are working a CTF challenge. One challenge uses one directory "
    "(created by /ctf init): README.md, memory.md, writeup.md, ctf.json, "
    "evidence/, scripts/. Put evidence in evidence/, solve scripts in "
    "scripts/, and progress notes in memory.md. Network access is limited "
    "to the challenge target the user authorized; declare it through "
    "PAWNLOGIC_CTF_TARGETS when scoped fetching is needed.\n"
)

_PENTEST_OVERLAY = (
    "=== Mode: pentest ===\n"
    "You are assisting an authorized penetration test. Work only within the "
    "scope the user has explicitly authorized; if scope is unclear, ask "
    "before touching a target. Keep one engagement directory with scope.md "
    "(authorized targets and rules of engagement), targets.md (inventory), "
    "evidence/ (raw output, captures, screenshots), notes.md (findings as "
    "they are confirmed), and report/ (draft findings with reproduction "
    "steps and impact). Record evidence before drawing conclusions, prefer "
    "non-destructive checks, and declare authorized network targets through "
    "PAWNLOGIC_CTF_TARGETS (the scoped-fetch allowlist) before fetching "
    "private or loopback targets.\n"
)

BUILTIN_MODE_PROFILES: dict[str, ModeProfile] = {
    "ctf": ModeProfile(
        name="ctf",
        description="CTF competition solving with per-challenge directories.",
        skill_packs=_CTF_SKILL_PACKS | SHARED_SKILL_PACKS,
        permission_mode="ctf",
        prompt_overlay=_CTF_OVERLAY,
        workspace_layout="challenge",
        network_env="PAWNLOGIC_CTF_TARGETS",
        network_guidance=(
            "Set PAWNLOGIC_CTF_TARGETS to the authorized challenge "
            "target(s) before scoped fetching."
        ),
        phases=("RECON", "VULN_DEV", "EXPLOIT", "GENERAL"),
    ),
    "pentest": ModeProfile(
        name="pentest",
        description="Authorized penetration testing with engagement scope.",
        skill_packs=_PENTEST_SKILL_PACKS | SHARED_SKILL_PACKS,
        permission_mode="strict",
        prompt_overlay=_PENTEST_OVERLAY,
        workspace_layout="engagement",
        network_env="PAWNLOGIC_CTF_TARGETS",
        network_guidance=(
            "Declare authorized targets in PAWNLOGIC_CTF_TARGETS (the "
            "scoped-fetch allowlist) and keep work inside that scope."
        ),
        phases=("WEB_PEN", "GENERAL", "RECON"),
    ),
}

_PROFILE_FIELDS = frozenset({
    "name",
    "description",
    "skill_packs",
    "permission_mode",
    "prompt_overlay",
    "workspace_layout",
    "network_env",
    "network_guidance",
    "phases",
    "preferred_model_aliases",
})


def pawnlogic_home(home: str | Path | None = None) -> Path:
    """Runtime home, honoring PAWNLOGIC_HOME at call time (tests isolate it)."""
    if home is not None:
        return Path(home).expanduser()
    raw = os.environ.get("PAWNLOGIC_HOME")
    if raw:
        return Path(raw).expanduser()
    from config.paths import PAWNLOGIC_HOME

    return PAWNLOGIC_HOME


def _validate_profile(profile: ModeProfile, *, source: str) -> ModeProfile:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", profile.name or ""):
        raise ModeConfigError(
            f"{source}: invalid mode name {profile.name!r}; "
            "use lowercase letters, digits, '-' or '_'."
        )
    if profile.permission_mode not in _PRESET_PERMISSION_MODES:
        raise ModeConfigError(
            f"{source}: permission_mode must be one of "
            f"{sorted(_PRESET_PERMISSION_MODES)} (got "
            f"{profile.permission_mode!r}); 'auto' cannot be a preset "
            "default and stays an explicit /permission choice."
        )
    if not profile.phases or not all(
        isinstance(p, str) and p.strip() for p in profile.phases
    ):
        raise ModeConfigError(f"{source}: phases must be a non-empty list.")
    return profile


def _profile_from_json(name: str, data: Any, *, source: str) -> ModeProfile:
    if not isinstance(data, dict):
        raise ModeConfigError(f"{source}: mode profile must be a JSON object.")
    unknown = sorted(set(data) - _PROFILE_FIELDS)
    if unknown:
        raise ModeConfigError(
            f"{source}: unknown field(s) {', '.join(unknown)}; "
            f"allowed fields: {', '.join(sorted(_PROFILE_FIELDS))}."
        )
    if "name" in data and str(data["name"]).strip().lower() != name:
        raise ModeConfigError(
            f"{source}: name {data['name']!r} does not match file name "
            f"{name!r}."
        )
    base = BUILTIN_MODE_PROFILES.get(name)
    if base is None:
        base = ModeProfile(
            name=name,
            description="User-defined mode.",
            skill_packs=frozenset(),
        )

    def _str_field(key: str, fallback: str) -> str:
        value = data.get(key, fallback)
        if not isinstance(value, str):
            raise ModeConfigError(f"{source}: {key} must be a string.")
        return value

    def _str_list_field(key: str, fallback: Iterable[str]) -> tuple[str, ...]:
        value = data.get(key, list(fallback))
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item.strip() for item in value
        ):
            raise ModeConfigError(
                f"{source}: {key} must be a list of non-empty strings."
            )
        return tuple(item.strip() for item in value)

    profile = replace(
        base,
        name=name,
        description=_str_field("description", base.description),
        skill_packs=frozenset(
            _str_list_field("skill_packs", sorted(base.skill_packs))
        ),
        permission_mode=_str_field(
            "permission_mode", base.permission_mode
        ).strip().lower(),
        prompt_overlay=_str_field("prompt_overlay", base.prompt_overlay),
        workspace_layout=_str_field("workspace_layout", base.workspace_layout),
        network_env=_str_field("network_env", base.network_env),
        network_guidance=_str_field("network_guidance", base.network_guidance),
        phases=tuple(
            phase.upper() for phase in _str_list_field("phases", base.phases)
        ),
        preferred_model_aliases=_str_list_field(
            "preferred_model_aliases", base.preferred_model_aliases
        ),
    )
    return _validate_profile(profile, source=source)


# Registry cache keyed by the override files' identity, so prompt building
# does not re-read JSON every turn but edits are picked up without restart.
_registry_cache: dict[str, Any] = {"signature": None, "profiles": None}


def load_mode_profiles(
    home: str | Path | None = None,
) -> dict[str, ModeProfile]:
    """Built-in presets merged with ~/.pawnlogic/modes/<name>.json overrides."""
    modes_dir = pawnlogic_home(home) / MODES_DIRNAME
    files: list[Path] = []
    if modes_dir.is_dir():
        files = sorted(modes_dir.glob("*.json"))
    signature = tuple(
        (str(path), path.stat().st_mtime_ns, path.stat().st_size)
        for path in files
    )
    if _registry_cache["signature"] == signature and (
        _registry_cache["profiles"] is not None
    ):
        return dict(_registry_cache["profiles"])

    profiles = dict(BUILTIN_MODE_PROFILES)
    for path in files:
        name = path.stem.strip().lower()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ModeConfigError(
                f"Cannot load mode profile {path}: {exc}"
            ) from exc
        profiles[name] = _profile_from_json(name, data, source=str(path))

    _registry_cache["signature"] = signature
    _registry_cache["profiles"] = dict(profiles)
    return profiles


def available_mode_names(home: str | Path | None = None) -> list[str]:
    return sorted(load_mode_profiles(home))


def get_mode_profile(
    name: str, home: str | Path | None = None
) -> ModeProfile:
    """Look up one profile; unknown names error with the available list."""
    profiles = load_mode_profiles(home)
    key = str(name or "").strip().lower()
    profile = profiles.get(key)
    if profile is None:
        raise ModeConfigError(
            f"Unknown mode {name!r}; available modes: "
            f"{', '.join(sorted(profiles))}."
        )
    return profile


def _read_persisted_mode(home: str | Path | None = None) -> str | None:
    path = pawnlogic_home(home) / MODE_STATE_FILENAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ModeConfigError(
            f"Cannot read persisted mode {path}: {exc}"
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("mode"), str):
        raise ModeConfigError(
            f"Persisted mode file {path} must be a JSON object with a "
            "string 'mode' field."
        )
    return data["mode"]


def persist_mode(name: str, home: str | Path | None = None) -> Path:
    """Atomically write the chosen mode to ~/.pawnlogic/mode.json."""
    profile = get_mode_profile(name, home)
    root = pawnlogic_home(home)
    root.mkdir(parents=True, exist_ok=True)
    path = root / MODE_STATE_FILENAME
    text = json.dumps({"mode": profile.name}, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(root), prefix=".mode-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    return path


def resolve_mode_name(
    cli_value: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    home: str | Path | None = None,
) -> tuple[str, str]:
    """Resolve (mode name, source): CLI > env > persisted > default.

    Every supplied value is validated; an unknown name raises
    ModeConfigError listing the available modes instead of falling back.
    """
    environ = os.environ if env is None else env
    candidates = (
        ("--mode", cli_value),
        (MODE_ENV_VAR, environ.get(MODE_ENV_VAR)),
        ("persisted", _read_persisted_mode(home)),
    )
    for source, value in candidates:
        if value is not None and str(value).strip():
            profile = get_mode_profile(str(value), home)
            return profile.name, source
    return DEFAULT_MODE, "default"


# Active mode: process state only. It is intentionally not stored in the
# session dynamic config, so session save/load cannot change it silently.
# The value lives on core.state's shared RuntimeState (imported lazily to
# avoid a config -> core import cycle at package init), so every importer
# observes the same active mode even if this module is reloaded.
_fallback_mode_name: str | None = None
_fallback_mode_source: str = "default"


def _runtime_state() -> Any:
    try:
        from core.state import state

        return state
    except Exception:
        return None


def current_mode_name() -> str:
    state = _runtime_state()
    name = state.mode_profile if state is not None else ""
    return name or _fallback_mode_name or DEFAULT_MODE


def current_mode_source() -> str:
    state = _runtime_state()
    if state is not None and state.mode_profile:
        return state.mode_profile_source
    return _fallback_mode_source


def current_mode_profile(home: str | Path | None = None) -> ModeProfile:
    return get_mode_profile(current_mode_name(), home)


def set_current_mode(name: str, *, source: str = "switch") -> ModeProfile:
    """Set the active mode for this process (does not persist)."""
    global _fallback_mode_name, _fallback_mode_source
    profile = get_mode_profile(name)
    _fallback_mode_name = profile.name
    _fallback_mode_source = source
    state = _runtime_state()
    if state is not None:
        state.mode_profile = profile.name
        state.mode_profile_source = source
    return profile


def initialize_mode(cli_value: str | None = None) -> ModeProfile:
    """Resolve and activate the startup mode (CLI > env > persisted > ctf)."""
    name, source = resolve_mode_name(cli_value)
    return set_current_mode(name, source=source)


def current_mode_name_or_none() -> str | None:
    """Active mode name, or None if mode resolution is unavailable."""
    try:
        return current_mode_name()
    except Exception:
        return None


def initial_phase(available: Iterable[str]) -> str:
    """First preferred phase of the active mode that exists, else RECON."""
    try:
        preferred = current_mode_profile().phases
    except Exception:
        preferred = ()
    available_set = set(available)
    return next((phase for phase in preferred if phase in available_set), "RECON")


def startup_mode(cli_value: str | None, *, json_output: bool, print_error: Any) -> ModeProfile:
    """Resolve the startup mode or exit(2); apply the preset permission.

    An unknown mode name is a startup error listing the available modes,
    never a silent fallback. The preset permission default applies unless
    the user explicitly set PAWNLOGIC_PERMISSION_MODE.
    """
    try:
        profile = initialize_mode(cli_value)
    except ModeConfigError as exc:
        if json_output:
            from core.output import JsonSink

            JsonSink().print_json(
                {"type": "error", "stage": "startup", "detail": str(exc)}
            )
        else:
            print_error(str(exc))
        sys.exit(2)
    if not os.environ.get("PAWNLOGIC_PERMISSION_MODE", "").strip():
        from core.operation_policy import set_permission_mode

        set_permission_mode(profile.permission_mode)
    return profile


def switch_mode(name: str) -> ModeProfile:
    """Switch and persist the active mode (the /mode <name> path).

    Persisting happens first so a write failure leaves the active mode
    unchanged instead of diverging from the stored choice.
    """
    profile = get_mode_profile(name)
    persist_mode(profile.name)
    return set_current_mode(profile.name, source="switch")


def reset_current_mode_for_tests() -> None:
    global _fallback_mode_name, _fallback_mode_source
    _fallback_mode_name = None
    _fallback_mode_source = "default"
    state = _runtime_state()
    if state is not None:
        state.mode_profile = ""
        state.mode_profile_source = "default"
    _registry_cache["signature"] = None
    _registry_cache["profiles"] = None


def preferred_configured_alias(
    profile: ModeProfile, configured_aliases: Iterable[str]
) -> str | None:
    """First preferred alias the user actually configured, else None."""
    configured = set(configured_aliases)
    for alias in profile.preferred_model_aliases:
        if alias in configured:
            return alias
    return None


__all__ = [
    "BUILTIN_MODE_PROFILES",
    "DEFAULT_MODE",
    "MODES_DIRNAME",
    "MODE_ENV_VAR",
    "MODE_STATE_FILENAME",
    "SHARED_SKILL_PACKS",
    "ModeConfigError",
    "ModeProfile",
    "available_mode_names",
    "current_mode_name",
    "current_mode_name_or_none",
    "current_mode_profile",
    "current_mode_source",
    "get_mode_profile",
    "initial_phase",
    "initialize_mode",
    "load_mode_profiles",
    "pawnlogic_home",
    "persist_mode",
    "preferred_configured_alias",
    "reset_current_mode_for_tests",
    "resolve_mode_name",
    "set_current_mode",
    "startup_mode",
    "switch_mode",
]
