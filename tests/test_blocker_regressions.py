"""Regression tests for the PR #240 deep-review blockers.

Covers: legacy preset migration, unknown-alias resolution consistency,
host/container egress authorization separation, mixed-DNS special-address
denial, permission_mode snapshot handling, and CTF write-path trust bounds.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import pytest

import config.providers as provider_config
from tests.test_memory_reliability import isolated_memory  # noqa: F401

LEGACY_ENVS = ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")


@pytest.fixture
def isolated_providers(tmp_path, monkeypatch):
    """Point the provider store at a tmp home with empty live tables."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(
        provider_config, "CUSTOM_PROVIDERS_PATH", home / "custom_providers.json"
    )
    monkeypatch.setattr(provider_config, "PROVIDERS", {})
    monkeypatch.setattr(provider_config, "MODELS", {})
    monkeypatch.setattr(provider_config, "_providers_initialized", True)
    for env in LEGACY_ENVS:
        # setenv (not delenv) so monkeypatch records the prior state even
        # when the variable was absent: load_dotenv during a test must not
        # leak a legacy key into later tests.
        monkeypatch.setenv(env, "")
    return home


# ── 1. Legacy preset migration ──────────────────────────────────────


def test_legacy_deepseek_key_only_install_migrates(isolated_providers, monkeypatch):
    home = isolated_providers
    (home / ".env").write_text("DEEPSEEK_API_KEY=sk-legacy\n", encoding="utf-8")

    provider_config.load_custom_providers()

    assert "deepseek" in provider_config.PROVIDERS
    assert provider_config.is_provider_active("deepseek")
    model = provider_config.MODELS["ds-v4-flash"]
    assert model["id"] == "deepseek-flash"
    assert model["reasoning"] is True
    assert model["effort"]["high"] == "high"
    url, key = provider_config.get_api_config("ds-v4-flash")
    assert url == "https://api.deepseek.com/v1/chat/completions"
    assert key == "sk-legacy"
    assert provider_config.validate_api_key("ds-v4-flash") == (True, "")

    written = json.loads((home / "custom_providers.json").read_text(encoding="utf-8"))
    assert written["legacy_preset_migration"]["migrated"] == ["deepseek"]
    # Idempotent: a second load does not rewrite the file.
    before = (home / "custom_providers.json").read_text(encoding="utf-8")
    provider_config.load_custom_providers()
    assert (home / "custom_providers.json").read_text(encoding="utf-8") == before


def test_legacy_anthropic_key_migrates_vision_metadata(isolated_providers, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-legacy")

    provider_config.load_custom_providers()

    assert provider_config.MODELS["claude-sonnet"]["vision"] is True
    assert provider_config.get_api_format("claude-sonnet") == "anthropic"
    assert "deepseek" not in provider_config.PROVIDERS


def test_existing_custom_config_is_not_migrated_or_touched(
    isolated_providers, monkeypatch
):
    home = isolated_providers
    config_path = home / "custom_providers.json"
    original = json.dumps(
        {
            "providers": {
                "relay": {
                    "base_url": "https://relay.example/v1",
                    "api_key_env": "RELAY_API_KEY",
                    "label": "Relay",
                    "api_format": "openai",
                    "active": True,
                }
            },
            "models": {
                "relay-chat": {"id": "relay-chat", "provider": "relay"},
            },
        }
    )
    config_path.write_text(original, encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-legacy")

    provider_config.load_custom_providers()

    assert "deepseek" not in provider_config.PROVIDERS
    assert "relay" in provider_config.PROVIDERS
    assert config_path.read_text(encoding="utf-8") == original


def test_fresh_install_without_legacy_key_gets_no_presets(isolated_providers):
    provider_config.load_custom_providers()

    assert provider_config.PROVIDERS == {}
    assert provider_config.MODELS == {}
    assert not (isolated_providers / "custom_providers.json").exists()


def test_placeholder_legacy_key_does_not_migrate(isolated_providers, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "YOUR_API_KEY_HERE")

    provider_config.load_custom_providers()

    assert provider_config.PROVIDERS == {}
    assert not (isolated_providers / "custom_providers.json").exists()


# ── 2. Unknown-alias resolution consistency ─────────────────────────


def test_unknown_alias_falls_back_completely_to_default_model(
    isolated_providers, monkeypatch
):
    monkeypatch.setattr(
        provider_config,
        "PROVIDERS",
        {
            "myrelay": {
                "base_url": "https://relay.example/v1/chat/completions",
                "api_key_env": "RELAY_API_KEY",
                "api_format": "openai",
                "active": True,
            }
        },
    )
    monkeypatch.setattr(
        provider_config,
        "MODELS",
        {"my-model": {"id": "relay-model-1", "provider": "myrelay"}},
    )
    monkeypatch.setenv("RELAY_API_KEY", "sk-relay")

    resolved = provider_config.resolve_model_alias("ds-v4-flash")
    assert resolved == "my-model"
    # Endpoint, key, and wire model id all come from the resolved model.
    assert provider_config.get_api_config("ds-v4-flash") == (
        "https://relay.example/v1/chat/completions",
        "sk-relay",
    )
    assert provider_config.MODELS[resolved]["id"] == "relay-model-1"
    assert provider_config.validate_api_key("ds-v4-flash") == (True, "")


def test_model_with_unconfigured_provider_never_borrows_another_endpoint(
    isolated_providers, monkeypatch
):
    monkeypatch.setattr(
        provider_config,
        "PROVIDERS",
        {
            "other": {
                "base_url": "https://other.example/v1/chat/completions",
                "api_key_env": "OTHER_API_KEY",
                "api_format": "openai",
                "active": True,
            }
        },
    )
    monkeypatch.setattr(
        provider_config,
        "MODELS",
        {"orphan": {"id": "orphan-1", "provider": "ghost"}},
    )
    monkeypatch.setenv("OTHER_API_KEY", "sk-other")

    assert provider_config.get_api_config("orphan") == ("", "")
    assert provider_config.validate_api_key("orphan") == (False, "")


# ── 3. Egress authorization separation + mixed DNS ──────────────────


def test_docker_egress_allow_does_not_authorize_host_fetch(monkeypatch):
    from core.network_policy import NetworkAction
    from tools.network_adapter import evaluate_network_url

    monkeypatch.delenv("PAWNLOGIC_CTF_TARGETS", raising=False)
    monkeypatch.setenv("PAWNLOGIC_DOCKER_EGRESS_ALLOW", "10.0.0.0/8")

    decision = evaluate_network_url(
        "http://10.1.2.3/", confirmation_available=False
    )
    assert decision.action is NetworkAction.DENY


def test_docker_egress_loopback_does_not_leak_into_host_scope(monkeypatch):
    from core.network_policy import NetworkAction
    from tools.network_adapter import evaluate_network_url

    monkeypatch.setenv("PAWNLOGIC_CTF_TARGETS", "example.com")
    monkeypatch.setenv("PAWNLOGIC_DOCKER_EGRESS_ALLOW", "127.0.0.1")

    decision = evaluate_network_url(
        "http://127.0.0.1:8080/", confirmation_available=False
    )
    assert decision.action is NetworkAction.DENY


def test_explicit_ctf_loopback_target_still_authorized(monkeypatch):
    from core.network_policy import NetworkAction
    from tools.network_adapter import evaluate_network_url

    monkeypatch.setenv("PAWNLOGIC_CTF_TARGETS", "127.0.0.1")
    monkeypatch.delenv("PAWNLOGIC_DOCKER_EGRESS_ALLOW", raising=False)

    decision = evaluate_network_url(
        "http://127.0.0.1:8080/", confirmation_available=False
    )
    assert decision.action is NetworkAction.ALLOW


@pytest.mark.parametrize(
    "addresses",
    [("127.0.0.1", "169.254.1.1"), ("169.254.1.1", "127.0.0.1")],
)
def test_mixed_dns_loopback_does_not_mask_link_local(addresses):
    from core.network_policy import (
        NetworkAction,
        NetworkOperation,
        NetworkPolicy,
    )

    policy = NetworkPolicy(resolver=lambda host: addresses)
    decision = policy.evaluate(
        NetworkOperation(
            url="http://challenge.example/",
            interactive=False,
            explicit_authorization=True,
            authorized_targets=("127.0.0.1",),
            allow_loopback=True,
        )
    )
    assert decision.action is NetworkAction.DENY
    assert decision.rule == "link_local"


# ── 4. permission_mode is not persisted ─────────────────────────────


@dataclass
class _FakeSession:
    session_id: str
    model_alias: str = "ds-v4-flash"
    cwd: str = ""
    workspace_dir: str = ""
    messages: list = field(default_factory=list)
    reset_called: bool = False
    _turn_scheduler: object | None = None

    def _reset_system_prompt(self):
        self.reset_called = True


def test_permission_mode_auto_is_not_saved_or_restored(
    isolated_memory, monkeypatch, tmp_path
):
    from core import persistence
    from core.operation_policy import (
        PermissionMode,
        get_permission_mode,
        set_permission_mode,
    )

    monkeypatch.delenv("PAWNLOGIC_PERMISSION_MODE", raising=False)
    # Keep provider initialization away from the real runtime home.
    for env in LEGACY_ENVS:
        monkeypatch.setenv(env, "")
    monkeypatch.setattr(
        provider_config, "CUSTOM_PROVIDERS_PATH", tmp_path / "custom_providers.json"
    )
    monkeypatch.setattr(provider_config, "_providers_initialized", True)
    monkeypatch.setattr(persistence, "init_db", isolated_memory.init_db)
    previous = get_permission_mode()
    try:
        set_permission_mode("auto")
        source = _FakeSession(
            session_id="session-permission",
            cwd=str(tmp_path),
            workspace_dir=str(tmp_path / "workspace"),
            messages=[{"role": "user", "content": "hi"}],
        )
        persistence.session_save(source, "Permission")

        row = isolated_memory.get_session("session-permission")
        assert "permission_mode" not in json.loads(row["config"])

        # Even a legacy snapshot that still carries the field, loaded while
        # the current session is in auto, must land on the default mode.
        isolated_memory.upsert_session(
            session_id="session-permission",
            name="Permission",
            model="ds-v4-flash",
            cwd=str(tmp_path),
            config_dict={"permission_mode": "auto"},
            workspace_dir=str(tmp_path / "workspace"),
        )
        set_permission_mode("auto")
        target = _FakeSession(session_id="empty")
        result = persistence.session_load(target, "Permission")
        assert result.startswith("OK: loaded")
        assert get_permission_mode() is PermissionMode.CTF
    finally:
        set_permission_mode(previous)


# ── 5. CTF write-path trust bounds ──────────────────────────────────


def test_active_map_outside_cwd_is_ignored(tmp_path, monkeypatch):
    from core.ctf_workspace import challenge_write_target, resolve_challenge_dir

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("PAWNLOGIC_HOME", str(home))
    base = tmp_path / "work"
    base.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "ctf.json").write_text("{}", encoding="utf-8")
    (home / "ctf_active.json").write_text(
        json.dumps({str(base.resolve()): str(outside.resolve())}),
        encoding="utf-8",
    )

    assert resolve_challenge_dir(None, base) == base
    assert challenge_write_target(base, "scripts/x.py") is None


def test_symlinked_challenge_child_is_not_adopted(tmp_path, monkeypatch):
    from core.ctf_workspace import init_challenge_workspace, resolve_challenge_dir

    monkeypatch.setenv("PAWNLOGIC_HOME", str(tmp_path / "home"))
    base = tmp_path / "work"
    base.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "ctf.json").write_text("{}", encoding="utf-8")
    (base / "web-foo").symlink_to(outside, target_is_directory=True)

    # Heuristic discovery must not adopt the escaping symlink either.
    assert resolve_challenge_dir(None, base) == base

    target, _metadata, _reason = init_challenge_workspace(
        base, requested_name="foo", category="web"
    )
    assert target.resolve() != outside.resolve()
    assert target.parent == base
    assert not (outside / "README.md").exists()
    assert not (outside / "scripts").exists()
    assert (target / "ctf.json").is_file()


def test_reinit_preserves_existing_challenge_name(tmp_path, monkeypatch):
    from core.ctf_workspace import init_challenge_workspace, load_ctf_metadata

    monkeypatch.setenv("PAWNLOGIC_HOME", str(tmp_path / "home"))
    base = tmp_path / "work"
    base.mkdir()

    target, metadata, _ = init_challenge_workspace(
        base, requested_name="original", category="web"
    )
    assert metadata.challenge_name == "original"

    _target2, metadata2, _ = init_challenge_workspace(
        target, requested_name="renamed", category="pwn"
    )
    assert metadata2.challenge_name == "original"
    assert metadata2.category == "web"
    assert load_ctf_metadata(target).challenge_name == "original"
