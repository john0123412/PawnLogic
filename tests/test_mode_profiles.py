"""Tests for mode profiles (ctf / pentest presets and switching)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from config import modes
from config.modes import (
    BUILTIN_MODE_PROFILES,
    SHARED_SKILL_PACKS,
    ModeConfigError,
    current_mode_name,
    get_mode_profile,
    load_mode_profiles,
    persist_mode,
    preferred_configured_alias,
    resolve_mode_name,
    set_current_mode,
    switch_mode,
)
from core.commands import CommandContext, dispatch
from core.operation_policy import get_permission_mode, set_permission_mode
from core.skill_manager import SkillScanner
from core.state import state as runtime_state, set_output_mode

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = REPO_ROOT / "skills"


class CaptureSink:
    def __init__(self):
        self.output: list[str] = []

    def print(self, text: str = "") -> None:
        self.output.append(text)

    def write(self, text: str) -> None:
        self.output.append(text)

    @property
    def text(self) -> str:
        return "\n".join(self.output)


@pytest.fixture(autouse=True)
def isolated_mode_state(tmp_path, monkeypatch):
    monkeypatch.setenv("PAWNLOGIC_HOME", str(tmp_path / "pawn-home"))
    monkeypatch.delenv("PAWNLOGIC_MODE", raising=False)
    modes.reset_current_mode_for_tests()
    original_debug = runtime_state.debug_mode
    yield tmp_path / "pawn-home"
    modes.reset_current_mode_for_tests()
    set_output_mode(debug_mode=original_debug)
    set_permission_mode("ctf")


def _session(cwd: Path) -> SimpleNamespace:
    return SimpleNamespace(
        workspace_dir=str(cwd / "session-scratch"),
        cwd=str(cwd),
        messages=[],
        session_id="sid",
        current_phase="RECON",
        model_alias="test-model",
    )


def _run_mode(session, arg: str = "") -> CaptureSink:
    sink = CaptureSink()
    asyncio.run(dispatch(CommandContext(
        verb="/mode", arg=arg, arg2="", session=session, sink=sink,
    )))
    return sink


# ── Preset registry ──────────────────────────────────────────


def test_builtin_presets_exist_with_expected_defaults():
    ctf = BUILTIN_MODE_PROFILES["ctf"]
    pentest = BUILTIN_MODE_PROFILES["pentest"]
    assert ctf.permission_mode == "ctf"
    assert ctf.workspace_layout == "challenge"
    assert ctf.network_env == "PAWNLOGIC_CTF_TARGETS"
    assert pentest.permission_mode == "strict"
    assert pentest.workspace_layout == "engagement"
    assert "WEB_PEN" in pentest.phases
    assert "scope.md" in pentest.prompt_overlay
    assert "Mode: ctf" in ctf.prompt_overlay


def test_preset_skill_sets_match_repository_packs():
    on_disk = {
        path.name for path in SKILLS_DIR.iterdir() if path.is_dir()
    }
    ctf = BUILTIN_MODE_PROFILES["ctf"].skill_packs
    pentest = BUILTIN_MODE_PROFILES["pentest"].skill_packs
    # Every preset pack exists in the checkout, and together the presets
    # cover every checked-in pack exactly (shared packs in both).
    assert ctf <= on_disk
    assert pentest <= on_disk
    assert ctf | pentest == on_disk
    assert ctf & pentest == SHARED_SKILL_PACKS
    # The restored penetration-testing set is 41 packs plus the shared demo.
    assert len(pentest - {"demo_stack_overflow"}) == 41
    assert len(ctf - SHARED_SKILL_PACKS) == 12


def test_restored_packs_and_notices_are_consistent():
    attributes = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    pentest = BUILTIN_MODE_PROFILES["pentest"].skill_packs
    for pack in pentest - {"demo_stack_overflow"}:
        assert f"skills/{pack} export-ignore" in attributes
        assert f"`skills/{pack}`" in notices
    assert "zhaoxuya520/reverse-skill" in notices


def test_unknown_mode_errors_with_available_list():
    with pytest.raises(ModeConfigError, match="available modes: ctf, pentest"):
        get_mode_profile("bogus")


def test_preferred_alias_only_when_configured():
    profile = get_mode_profile("ctf")
    assert preferred_configured_alias(profile, ["anything"]) is None
    custom = modes.ModeProfile(
        name="x", description="", skill_packs=frozenset(),
        preferred_model_aliases=("missing", "mine"),
    )
    assert preferred_configured_alias(custom, ["mine"]) == "mine"
    assert preferred_configured_alias(custom, ["other"]) is None


# ── Resolution order and persistence ─────────────────────────


def test_resolution_order_cli_env_persisted_default(isolated_mode_state):
    home = isolated_mode_state
    assert resolve_mode_name(home=home, env={}) == ("ctf", "default")

    persist_mode("pentest", home=home)
    assert resolve_mode_name(home=home, env={}) == ("pentest", "persisted")
    assert resolve_mode_name(
        home=home, env={"PAWNLOGIC_MODE": "ctf"}
    ) == ("ctf", "PAWNLOGIC_MODE")
    assert resolve_mode_name(
        "pentest", home=home, env={"PAWNLOGIC_MODE": "ctf"}
    ) == ("pentest", "--mode")


def test_resolution_rejects_unknown_values(isolated_mode_state):
    with pytest.raises(ModeConfigError, match="Unknown mode"):
        resolve_mode_name("bogus", home=isolated_mode_state, env={})
    with pytest.raises(ModeConfigError, match="Unknown mode"):
        resolve_mode_name(
            home=isolated_mode_state, env={"PAWNLOGIC_MODE": "bogus"}
        )


def test_switch_persists_and_restores(isolated_mode_state):
    profile = switch_mode("pentest")
    assert profile.name == "pentest"
    assert current_mode_name() == "pentest"
    state_file = isolated_mode_state / "mode.json"
    assert json.loads(state_file.read_text(encoding="utf-8")) == {
        "mode": "pentest"
    }
    modes.reset_current_mode_for_tests()
    assert resolve_mode_name(home=isolated_mode_state, env={})[0] == "pentest"


def test_mode_not_in_session_dynamic_config_snapshot():
    from core.state import dynamic_config_snapshot

    switch_mode("pentest")
    snapshot = dynamic_config_snapshot()
    assert "mode" not in snapshot
    assert "mode_profile" not in snapshot
    # Restoring a snapshot cannot change the active mode: it is process
    # state, not dynamic config.
    set_current_mode("ctf")
    assert current_mode_name() == "ctf"


# ── User overrides ───────────────────────────────────────────


def _write_mode_file(home: Path, name: str, payload) -> Path:
    modes_dir = home / "modes"
    modes_dir.mkdir(parents=True, exist_ok=True)
    path = modes_dir / f"{name}.json"
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_user_override_and_custom_mode(isolated_mode_state):
    home = isolated_mode_state
    _write_mode_file(home, "ctf", {"permission_mode": "strict"})
    _write_mode_file(home, "lab", {
        "description": "Lab mode.",
        "skill_packs": ["ctf_web"],
        "permission_mode": "ctf",
        "workspace_layout": "challenge",
        "phases": ["general"],
        "preferred_model_aliases": ["mine"],
    })
    profiles = load_mode_profiles(home)
    assert profiles["ctf"].permission_mode == "strict"
    # Untouched fields keep the built-in values.
    assert profiles["ctf"].workspace_layout == "challenge"
    assert profiles["lab"].phases == ("GENERAL",)
    assert profiles["lab"].preferred_model_aliases == ("mine",)


def test_user_override_errors_are_explicit(isolated_mode_state):
    home = isolated_mode_state
    _write_mode_file(home, "lab", {"bogus_field": 1})
    with pytest.raises(ModeConfigError, match="unknown field"):
        load_mode_profiles(home)

    _write_mode_file(home, "lab", {"permission_mode": "auto"})
    with pytest.raises(ModeConfigError, match="auto"):
        load_mode_profiles(home)

    _write_mode_file(home, "lab", "{not json")
    with pytest.raises(ModeConfigError, match="Cannot load mode profile"):
        load_mode_profiles(home)


# ── /mode command ────────────────────────────────────────────


def test_mode_command_show_list_and_switch(tmp_path):
    session = _session(tmp_path)
    sink = _run_mode(session)
    assert "mode: ctf" in sink.text
    assert "usage: /mode <name>" in sink.text

    sink = _run_mode(session, "list")
    assert "* ctf:" in sink.text
    assert "pentest:" in sink.text

    sink = _run_mode(session, "pentest")
    assert "Mode switched to pentest" in sink.text
    assert current_mode_name() == "pentest"
    assert session.current_phase == "WEB_PEN"

    sink = _run_mode(session, "bogus")
    assert "Unknown mode" in sink.text
    assert current_mode_name() == "pentest"


def test_mode_switch_resets_permission_never_carries_auto(tmp_path):
    session = _session(tmp_path)
    set_permission_mode("auto")
    _run_mode(session, "pentest")
    assert get_permission_mode().value == "strict"

    set_permission_mode("auto")
    _run_mode(session, "ctf")
    assert get_permission_mode().value == "ctf"
    assert session.current_phase == "RECON"


def test_mode_debug_user_output_switch_still_works(tmp_path):
    session = _session(tmp_path)
    sink = _run_mode(session, "debug")
    assert "Debug mode enabled" in sink.text
    assert runtime_state.debug_mode is True
    sink = _run_mode(session, "user")
    assert "User-friendly mode enabled" in sink.text
    assert runtime_state.debug_mode is False
    # Output switching does not change the mode profile.
    assert current_mode_name() == "ctf"


# ── Skill filtering ──────────────────────────────────────────


def _make_pack(skills_dir: Path, folder: str) -> None:
    pack = skills_dir / folder
    pack.mkdir(parents=True)
    (pack / "skill.md").write_text(f"# {folder}\n\nGuide.\n", encoding="utf-8")
    (pack / "manifest.json").write_text(
        json.dumps({"name": folder, "keywords": ["zebra"]}),
        encoding="utf-8",
    )


def _scanner(tmp_path: Path, enabled=None) -> SkillScanner:
    skills_dir = tmp_path / "skills"
    for folder in ("pentest-tools", "ctf_web", "field-journal", "my-pack"):
        _make_pack(skills_dir, folder)
    enabled_path = None
    if enabled is not None:
        enabled_path = tmp_path / "skills_enabled.json"
        enabled_path.write_text(json.dumps(enabled), encoding="utf-8")
    return SkillScanner(skills_dir, enabled_path=enabled_path)


def _matched_folders(scanner: SkillScanner, profile_name: str) -> set[str]:
    packs = scanner.match(
        "zebra", top_k=10, mode_profile=get_mode_profile(profile_name)
    )
    return {pack["_folder"] for pack in packs}


def test_skill_match_is_mode_scoped(tmp_path):
    scanner = _scanner(tmp_path)
    # Shared and user-installed packs are visible in both modes; the other
    # mode's known packs never surface.
    assert _matched_folders(scanner, "ctf") == {
        "ctf_web", "field-journal", "my-pack",
    }
    assert _matched_folders(scanner, "pentest") == {
        "pentest-tools", "field-journal", "my-pack",
    }


def test_user_disabled_pack_stays_disabled_in_mode(tmp_path):
    scanner = _scanner(
        tmp_path, enabled=["pentest-tools", "field-journal", "my-pack"]
    )
    assert "ctf_web" not in _matched_folders(scanner, "ctf")


def test_search_skills_tool_is_mode_scoped(tmp_path, monkeypatch):
    from core import session as session_module

    scanner = _scanner(tmp_path)
    monkeypatch.setattr(session_module, "_skill_scanner", scanner)
    set_current_mode("ctf")
    result = session_module.tool_search_skills({"query": "zebra", "top_k": 10})
    assert "ctf_web" in result
    assert "pentest-tools" not in result

    set_current_mode("pentest")
    result = session_module.tool_search_skills({"query": "zebra", "top_k": 10})
    assert "pentest-tools" in result
    assert "ctf_web" not in result


# ── Prompt overlay ───────────────────────────────────────────


def _build_prompt(profile_name: str) -> str:
    from core.prompt_builder import build_session_prompt

    scanner = MagicMock()
    scanner.match.return_value = []
    scanner.format_for_prompt.return_value = ""
    result = build_session_prompt(
        cfg={"effort_level": "high", "max_tokens": 2048, "max_iter": 9,
             "tool_max_chars": 16000},
        cwd="/tmp/project",
        current_phase="RECON",
        model_alias="test-model",
        model={"id": "provider/model-id"},
        urgent_mode=False,
        knowledge_query="",
        version="test",
        global_skills_path=Path("/tmp/global_skills.md"),
        agent_phases={"RECON": ["list_dir"]},
        load_state_md=MagicMock(return_value=""),
        load_skills_toc=MagicMock(return_value=""),
        search_knowledge=MagicMock(return_value=[]),
        format_knowledge_for_prompt=MagicMock(return_value=""),
        load_relevant_skills=MagicMock(return_value=("", "")),
        skill_scanner=scanner,
        mode_profile=get_mode_profile(profile_name),
    )
    return result.prompt


def test_prompt_overlay_per_mode():
    ctf_prompt = _build_prompt("ctf")
    assert "=== Mode: ctf ===" in ctf_prompt
    assert "=== CTF Challenge Directory ===" in ctf_prompt

    pentest_prompt = _build_prompt("pentest")
    assert "=== Mode: pentest ===" in pentest_prompt
    assert "scope.md" in pentest_prompt
    assert "=== CTF Challenge Directory ===" not in pentest_prompt


# ── file_ops layout redirect ─────────────────────────────────


def test_challenge_layout_redirect_only_in_ctf_mode(tmp_path, monkeypatch):
    from core.ctf_workspace import init_challenge_workspace
    from tools import file_ops

    base = tmp_path / "base"
    challenge_dir, _metadata, _reason = init_challenge_workspace(
        base, requested_name="babyheap", category="pwn"
    )
    session_workspace = tmp_path / "session-workspace"
    session_workspace.mkdir()
    monkeypatch.setattr(file_ops, "_active_runtime_context", lambda: None)
    monkeypatch.setattr(file_ops, "_session_cwd", [str(base)])
    monkeypatch.setattr(
        file_ops, "_session_workspace_dir", [str(session_workspace)]
    )

    set_current_mode("ctf")
    resolved, error = file_ops._resolve_write_path("memory.md")
    assert error == ""
    assert Path(resolved) == challenge_dir / "memory.md"

    set_current_mode("pentest")
    resolved, error = file_ops._resolve_write_path("memory.md")
    assert error == ""
    assert Path(resolved) == session_workspace / "memory.md"


# ── CLI --mode ───────────────────────────────────────────────


def _run_cli(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PAWNLOGIC_HOME"] = str(tmp_path / "pawn-home")
    env["PYTHONPATH"] = str(REPO_ROOT)
    env.pop("PAWNLOGIC_MODE", None)
    return subprocess.run(
        [sys.executable, "-m", "pawnlogic", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_cli_help_shows_mode_flag(tmp_path):
    result = _run_cli(tmp_path, "--help")
    assert result.returncode == 0
    assert "--mode NAME" in result.stdout


def test_cli_unknown_mode_fails_fast(tmp_path):
    result = _run_cli(tmp_path, "--mode", "bogus", "--eval", "hi")
    assert result.returncode == 2
    assert "Unknown mode" in result.stdout + result.stderr
    assert "ctf, pentest" in result.stdout + result.stderr


def test_mode_completion_items():
    from pawnlogic.completion_sources import (
        merge_completion_sources,
        mode_completion_items,
    )

    items = mode_completion_items()
    assert set(items) >= {"ctf", "pentest"}
    words, meta = merge_completion_sources(
        ["/mode"], {}, mode_provider=lambda: items
    )
    assert "/mode ctf" in words
    assert "/mode pentest" in words
    assert meta["/mode pentest"]
