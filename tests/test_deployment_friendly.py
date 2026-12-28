"""Deployment-friendly startup regression tests."""

from __future__ import annotations

import asyncio
import io
import importlib.util
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest


ROOT = Path(__file__).resolve().parent.parent


def _load_pyproject() -> dict:
    try:
        import tomllib
    except ModuleNotFoundError:  # pragma: no cover - Python 3.10 compatibility
        import tomli as tomllib

    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


_BUILD_COPY_IGNORE = shutil.ignore_patterns(
    ".git", ".venv", "venv", "build", "dist", "target", "node_modules",
    "__pycache__", "*.egg-info", ".pytest_cache", ".ruff_cache",
    ".mypy_cache", ".pawnlogic_index",
)


def _worktree_build_copy(tmp_path: Path) -> Path:
    """Copy the worktree so packaging builds never dirty the checkout.

    ``python -m build`` and ``pip install <dir>`` drive setuptools with the
    source directory as cwd, which writes ``build/`` and ``*.egg-info/``
    into it. Building from a throwaway copy keeps the real checkout clean.
    """
    source_copy = tmp_path / "source"
    shutil.copytree(
        ROOT,
        source_copy,
        ignore=_BUILD_COPY_IGNORE,
        ignore_dangling_symlinks=True,
    )
    return source_copy


def _clean_runtime_env(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "HOME": str(tmp_path / "home"),
        "PAWNLOGIC_HOME": str(tmp_path / "home" / ".pawnlogic"),
        "MCP_ENABLED": "false",
        "PROMPT_TOOLKIT_ENABLED": "0",
        "PAWNLOGIC_TEST_MODE": "false",
        "TERM": "dumb",
        "NO_COLOR": "1",
    })
    for key in [
        "DEEPSEEK_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "PAWN_API_KEY",
    ]:
        env.pop(key, None)
    return env


def test_paths_fall_back_when_home_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.delenv("PAWNLOGIC_HOME", raising=False)
    monkeypatch.setenv("TMPDIR", str(tmp_path))

    spec = importlib.util.spec_from_file_location(
        "paths_under_no_home_test",
        ROOT / "config" / "paths.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader

    with patch("pathlib.Path.home", side_effect=RuntimeError("no home")):
        spec.loader.exec_module(module)

    assert module.PAWNLOGIC_HOME == tmp_path / ".pawnlogic"


def test_pawn_sh_uses_detected_dot_venv_python(tmp_path):
    shutil.copy(ROOT / "pawn.sh", tmp_path / "pawn.sh")
    (tmp_path / "pawnlogic").mkdir()
    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "activate").write_text("export VIRTUAL_ENV=dotvenv\n", encoding="utf-8")
    fake_python = venv_bin / "python3"
    fake_python.write_text("#!/bin/sh\necho DOTVENV \"$@\"\n", encoding="utf-8")
    fake_python.chmod(fake_python.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "pawn.sh").chmod(0o755)

    result = subprocess.run(
        [str(tmp_path / "pawn.sh"), "--help"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )

    assert result.stdout.startswith("DOTVENV ")
    assert "-m pawnlogic --help" in result.stdout


def test_pawn_sh_is_executable_in_checkout():
    mode = ROOT.joinpath("pawn.sh").stat().st_mode
    assert mode & stat.S_IXUSR


def test_install_sh_is_executable_in_checkout():
    mode = ROOT.joinpath("install.sh").stat().st_mode
    assert mode & stat.S_IXUSR


@pytest.mark.slow
@pytest.mark.packaging
def test_install_sh_installs_package_launcher_with_venv(tmp_path):
    install_dir = tmp_path / "app"
    bin_dir = tmp_path / "bin"
    env = os.environ.copy()
    env.update({
        "PAWNLOGIC_INSTALL_DIR": str(install_dir),
        "PAWNLOGIC_BIN_DIR": str(bin_dir),
        "PAWNLOGIC_PACKAGE_SPEC": str(_worktree_build_copy(tmp_path)),
        "PYTHON": sys.executable,
    })

    result = subprocess.run(
        [str(ROOT / "install.sh")],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
        timeout=120,
    )

    assert result.returncode == 0, result.stdout + result.stderr

    launcher = bin_dir / "pawn"
    assert launcher.exists()
    assert stat.S_IMODE(launcher.stat().st_mode) == 0o755
    assert (install_dir / "venv" / "bin" / "pawn").exists()

    help_result = subprocess.run(
        [str(launcher), "--help"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={
            **env,
            "PAWNLOGIC_HOME": str(tmp_path / "home" / ".pawnlogic"),
            "PAWNLOGIC_TEST_MODE": "true",
            "MCP_ENABLED": "false",
            "PROMPT_TOOLKIT_ENABLED": "0",
        },
        check=False,
        timeout=30,
    )

    assert help_result.returncode == 0, help_result.stdout + help_result.stderr
    assert "PawnLogic" in help_result.stdout


def test_source_and_module_help_use_same_runtime(tmp_path):
    env = _clean_runtime_env(tmp_path)
    env["PAWNLOGIC_TEST_MODE"] = "true"

    main_result = subprocess.run(
        [sys.executable, str(ROOT / "main.py"), "--help"],
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=15,
    )
    module_result = subprocess.run(
        [sys.executable, "-m", "pawnlogic", "--help"],
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=15,
    )

    assert main_result.returncode == 0, main_result.stdout + main_result.stderr
    assert module_result.returncode == 0, module_result.stdout + module_result.stderr
    assert main_result.stdout == module_result.stdout
    assert "PawnLogic" in main_result.stdout
    assert "--debug" in main_result.stdout
    assert "--quiet" not in main_result.stdout


def test_source_help_entry_points_do_not_write_runtime_state_to_checkout(tmp_path):
    env = _clean_runtime_env(tmp_path)
    env["PAWNLOGIC_TEST_MODE"] = "true"

    entry_points = [
        [sys.executable, str(ROOT / "main.py"), "--help"],
        [sys.executable, "-m", "pawnlogic", "--help"],
        [str(ROOT / "pawn.sh"), "--help"],
    ]

    for command in entry_points:
        result = subprocess.run(
            command,
            cwd=ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=15,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "PawnLogic" in result.stdout

    assert not (ROOT / ".pawnlogic").exists()
    for runtime_file in [
        "pawn.db",
        "custom_providers.json",
        "mcp_configs.json",
        ".env",
    ]:
        assert not (ROOT / runtime_file).exists()


def test_package_metadata_version_matches_runtime_version_source():
    from config.paths import VERSION

    pyproject = _load_pyproject()

    assert pyproject["project"]["name"] == "pawnlogic"
    assert "version" in pyproject["project"]["dynamic"]
    assert (
        pyproject["tool"]["setuptools"]["dynamic"]["version"]["attr"]
        == "config.paths.VERSION"
    )
    assert isinstance(VERSION, str) and VERSION.count(".") == 2


def test_fresh_install_pawn_contract_is_documented_and_discoverable():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    pyproject = _load_pyproject()

    assert "pip install pawnlogic" in readme
    assert "pawn" in readme
    assert pyproject["project"]["scripts"]["pawn"] == "pawnlogic.cli:run"


def test_default_cli_suppresses_internal_terminal_logs():
    source = (ROOT / "pawnlogic" / "cli.py").read_text(encoding="utf-8")

    assert 'if (_runtime_state.debug_mode and not args.json)' in source
    assert 'else "CRITICAL"' in source
    assert '"INFO"' in source


@pytest.mark.slow
@pytest.mark.packaging
def test_fresh_venv_pip_install_exposes_pawn_command(tmp_path):
    install_venv = tmp_path / "install-venv"
    subprocess.run(
        [sys.executable, "-m", "venv", str(install_venv)],
        check=True,
        timeout=60,
    )

    py = install_venv / "bin" / "python"
    pawn = install_venv / "bin" / "pawn"
    install = subprocess.run(
        [str(py), "-m", "pip", "install", "--upgrade",
         str(_worktree_build_copy(tmp_path))],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=120,
    )
    assert install.returncode == 0, install.stdout + install.stderr

    extension_metadata = subprocess.run(
        [
            str(py),
            "-c",
            (
                "import json\n"
                "from importlib import metadata\n"
                "entry_points = metadata.entry_points("
                "group='pawnlogic.extensions')\n"
                "print(json.dumps([entry_point.name "
                "for entry_point in entry_points]))"
            ),
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=15,
    )
    assert extension_metadata.returncode == 0, (
        extension_metadata.stdout + extension_metadata.stderr
    )
    assert json.loads(extension_metadata.stdout) == []

    result = subprocess.run(
        [str(pawn), "--help"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={
            **_clean_runtime_env(tmp_path),
            "PAWNLOGIC_TEST_MODE": "true",
        },
        check=False,
        timeout=30,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "PawnLogic" in result.stdout


@pytest.mark.slow
@pytest.mark.packaging
def test_fresh_install_generates_runtime_config_templates(tmp_path):
    install_venv = tmp_path / "install-venv"
    runtime_home = tmp_path / "home" / ".pawnlogic"
    subprocess.run(
        [sys.executable, "-m", "venv", str(install_venv)],
        check=True,
        timeout=60,
    )

    py = install_venv / "bin" / "python"
    pawn = install_venv / "bin" / "pawn"
    subprocess.run(
        [str(py), "-m", "pip", "install", "--upgrade",
         str(_worktree_build_copy(tmp_path))],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        timeout=120,
    )

    result = subprocess.run(
        [str(pawn), "--json", "--eval", "ping"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={
            **_clean_runtime_env(tmp_path),
            "PAWNLOGIC_HOME": str(runtime_home),
            "PAWNLOGIC_TEST_MODE": "true",
        },
        check=False,
        timeout=30,
    )

    # No API key is configured in this isolated env, so the eval turn fails
    # fast with the api_key error event (exit 2). A fresh install must still
    # generate every runtime config template before that failure.
    assert result.returncode == 2, result.stdout + result.stderr
    error_payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert error_payload["type"] == "json"
    assert error_payload["data"]["type"] == "error"
    assert error_payload["data"]["stage"] == "api_key"
    env_template = runtime_home / "env.example"
    mcp_template = runtime_home / "mcp_configs.example.json"
    assert env_template.exists()
    assert "PawnLogic .env template" in env_template.read_text(encoding="utf-8")
    assert mcp_template.exists()
    mcp_data = json.loads(mcp_template.read_text(encoding="utf-8"))
    assert mcp_data["mcpServers"]["fetch"]["enabled"] is False
    assert not (runtime_home / ".env").exists()
    assert not (runtime_home / "mcp_configs.json").exists()


def test_pawn_symlink_launcher_executes_checkout_script(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    shutil.copy(ROOT / "pawn.sh", project / "pawn.sh")
    (project / "pawnlogic").mkdir()
    (project / "pawn.sh").chmod(0o755)

    venv_bin = project / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "activate").write_text("export VIRTUAL_ENV=venv\n", encoding="utf-8")
    fake_python = venv_bin / "python3"
    fake_python.write_text("#!/bin/sh\necho SYMLINK_PAWN \"$@\"\n", encoding="utf-8")
    fake_python.chmod(fake_python.stat().st_mode | stat.S_IXUSR)

    local_bin = tmp_path / "user_bin"
    local_bin.mkdir(parents=True)
    (local_bin / "pawn").symlink_to(project / "pawn.sh")

    result = subprocess.run(
        [str(local_bin / "pawn"), "--help"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )

    assert result.stdout.startswith("SYMLINK_PAWN ")
    assert "-m pawnlogic --help" in result.stdout


@pytest.mark.packaging
def test_packaging_entry_point_uses_package_cli():
    pyproject = _load_pyproject()

    assert pyproject["project"]["scripts"]["pawn"] == "pawnlogic.cli:run"


@pytest.mark.slow
@pytest.mark.packaging
def test_built_wheel_does_not_ship_top_level_main_module(tmp_path):
    subprocess.run(
        [sys.executable, "-m", "build", "--wheel", "--outdir", str(tmp_path)],
        cwd=_worktree_build_copy(tmp_path),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        timeout=120,
    )
    wheels = sorted(tmp_path.glob("pawnlogic-*.whl"))
    assert wheels

    with zipfile.ZipFile(wheels[-1]) as wheel:
        names = set(wheel.namelist())
        metadata_name = next(
            name for name in names if name.endswith(".dist-info/METADATA")
        )
        entry_points_name = next(
            name for name in names if name.endswith(".dist-info/entry_points.txt")
        )
        metadata_text = wheel.read(metadata_name).decode("utf-8")
        entry_points_text = wheel.read(entry_points_name).decode("utf-8")

    skill_file_count = sum(name.startswith("skills/") for name in names)

    assert "main.py" not in names
    assert "pawnlogic/cli.py" in names
    assert "pawnlogic/__main__.py" in names
    assert "pawnlogic_security.py" not in names
    assert not any(name.startswith("pawnlogic_security/") for name in names)
    assert "pawnlogic-security" not in metadata_text.lower()
    assert "pawnlogic.extensions" not in entry_points_text
    assert "pawn-security" not in entry_points_text
    assert skill_file_count == 0


@pytest.mark.slow
@pytest.mark.packaging
def test_built_sdist_does_not_ship_top_level_skills(tmp_path):
    subprocess.run(
        [sys.executable, "-m", "build", "--sdist", "--outdir", str(tmp_path)],
        cwd=_worktree_build_copy(tmp_path),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        timeout=120,
    )
    sdists = sorted(tmp_path.glob("pawnlogic-*.tar.gz"))
    assert sdists

    with tarfile.open(sdists[-1], "r:gz") as archive:
        names = set(archive.getnames())

    assert not any("/skills/" in name or name.endswith("/skills") for name in names)


@pytest.mark.packaging
def test_release_archive_excludes_unreviewed_ctf_skill_packs():
    result = subprocess.run(
        ["git", "archive", "--format=tar", "--worktree-attributes", "HEAD"],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        timeout=120,
    )

    with tarfile.open(fileobj=io.BytesIO(result.stdout), mode="r:") as archive:
        names = set(archive.getnames())

    blocked_prefixes = [
        "skills/ctf_app_system/",
        "skills/ctf_automation/",
        "skills/ctf_crypto/",
        "skills/ctf_forensics/",
        "skills/ctf_malware/",
        "skills/ctf_misc/",
        "skills/ctf_osint/",
        "skills/ctf_pwn/",
        "skills/ctf_reverse/",
        "skills/ctf_web/",
        "skills/solve_challenge/",
        "skills/heap_exploit/",
    ]
    assert not any(
        name.startswith(prefix)
        for name in names
        for prefix in blocked_prefixes
    )


def test_json_first_run_exits_with_clean_json_error(tmp_path):
    result = subprocess.run(
        [sys.executable, str(ROOT / "main.py"), "--json", "--eval", "hello"],
        cwd=ROOT,
        env=_clean_runtime_env(tmp_path),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=10,
    )

    assert result.returncode == 2
    lines = result.stdout.strip().splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["type"] == "json"
    assert payload["data"]["type"] == "error"
    assert payload["data"]["stage"] == "startup"


def test_first_run_gate_accepts_process_env_key_without_dot_env_file(tmp_path):
    """Regression: gate must not require ~/.pawnlogic/.env to exist when the
    API key is already in process env (Docker / CI / K8s scenario).

    Pre-fix, _first_run_required short-circuited on `not _ENV_PATH.exists()`,
    falsely blocking users who inject keys via env vars without writing a file.
    """
    env = _clean_runtime_env(tmp_path)
    # No .env file is created; key only lives in process env.
    env["DEEPSEEK_API_KEY"] = "sk-test-fake-key-for-gate-regression"

    result = subprocess.run(
        [sys.executable, str(ROOT / "main.py"), "--json", "--eval", "x"],
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=15,
    )

    # The gate's user-facing signature is the wizard prompt; any sign of it
    # in stdout means the regression has returned.
    assert "First run requires API setup" not in result.stdout, (
        "first_run gate fired even though DEEPSEEK_API_KEY was in process env "
        "— regression of pre-0.0.6 bug. stdout: " + result.stdout[:500]
    )


def test_first_run_gate_treats_custom_provider_keys_uniformly(tmp_path):
    """Regression: gate must treat custom providers (loaded from
    custom_providers.json) the same as built-in providers — no name is
    hardcoded.

    Setup: only XIAOMI_API_KEY in env (a custom provider), no built-in
    provider key. Pre-fix, the gate ignored custom providers because
    _has_any_api_key() iterated PROVIDERS before custom_providers were merged.
    Post-fix the merge happens at config.providers import time, so the gate
    accepts the custom key.
    """
    pawn_home = Path(tmp_path) / "home" / ".pawnlogic"
    pawn_home.mkdir(parents=True, exist_ok=True)
    # Minimal custom_providers.json registering one provider with key env name.
    (pawn_home / "custom_providers.json").write_text(
        json.dumps({
            "providers": {
                "xiaomi": {
                    "base_url": "https://example.invalid/v1",
                    "api_key_env": "XIAOMI_API_KEY",
                    "label": "Custom (xiaomi)",
                    "api_format": "openai",
                }
            },
            "models": {}
        }),
        encoding="utf-8",
    )

    env = _clean_runtime_env(tmp_path)
    env.pop("XIAOMI_API_KEY", None)  # ensure clean baseline
    env["XIAOMI_API_KEY"] = "tp-test-fake-key-for-custom-provider-regression"

    result = subprocess.run(
        [sys.executable, str(ROOT / "main.py"), "--json", "--eval", "x"],
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=15,
    )

    assert "First run requires API setup" not in result.stdout, (
        "first_run gate fired with only a custom-provider key set — "
        "custom providers should be treated like built-ins. stdout: "
        + result.stdout[:500]
    )


def test_first_run_wizard_sets_selected_model_and_secures_env(tmp_path):
    env = _clean_runtime_env(tmp_path)
    # 1=OpenAI Chat Completions, provider=myapi, base_url, model_id, alias, api_key, then /exit
    result = subprocess.run(
        [sys.executable, str(ROOT / "main.py")],
        cwd=ROOT,
        env=env,
        input="1\nmyapi\nhttps://api.example.com/v1\ncustom-model\nmy-alias\nsk-test-custom\n/exit\n",
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=10,
    )

    assert result.returncode == 0
    assert "model=my-alias" in result.stdout

    env_path = Path(env["PAWNLOGIC_HOME"]) / ".env"
    assert env_path.read_text(encoding="utf-8").strip().endswith("MYAPI_API_KEY=sk-test-custom")
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600


def test_quiet_flag_is_removed(tmp_path):
    env = _clean_runtime_env(tmp_path)
    env["PAWNLOGIC_TEST_MODE"] = "true"

    result = subprocess.run(
        [sys.executable, str(ROOT / "main.py"), "--quiet"],
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=15,
    )

    assert result.returncode != 0
    assert "unrecognized arguments: --quiet" in result.stderr


def test_idle_ctrl_c_does_not_rollback_session_turns():
    source = (ROOT / "pawnlogic" / "cli.py").read_text(encoding="utf-8")
    marker = "# Idle input state: Ctrl+C only arms the double-press exit flow."
    idle_branch = source[source.index(marker):source.index("        except EOFError:", source.index(marker))]

    assert "session.undo" not in idle_branch
    assert "session._autosave" not in idle_branch
    assert "Press Ctrl+C again within 5s to exit" in idle_branch
    assert "Current input is unchanged" in idle_branch


def test_ctrl_z_restores_last_input_cache_binding():
    source = (ROOT / "pawnlogic" / "cli.py").read_text(encoding="utf-8")
    live_source = (ROOT / "pawnlogic" / "live_repl.py").read_text(encoding="utf-8")

    assert '".last_input"' in source
    assert '@bindings.add("c-z")' in live_source
    assert "restore_last_input_buffer(" in live_source
    assert "_write_text_cache(_last_input_path, raw)" in source


def test_ctrl_z_restore_preserves_unsent_buffer():
    from pawnlogic import cli as cli_mod

    class Buffer:
        text = "draft command"
        cursor_position = 0

    state = {}
    buffer = Buffer()

    assert cli_mod._restore_last_input_buffer(buffer, "previous command", state) is True
    assert buffer.text == "previous command"
    assert buffer.cursor_position == len("previous command")

    assert cli_mod._restore_last_input_buffer(buffer, "previous command", state) is True
    assert buffer.text == "draft command"
    assert buffer.cursor_position == len("draft command")


def test_terminal_notice_uses_prompt_toolkit_safe_channel(monkeypatch):
    from pawnlogic import cli as cli_mod

    events = []

    async def fake_run_in_terminal(callback):
        events.append("run_in_terminal")
        callback()

    def fake_print(text):
        events.append(("print", text))

    monkeypatch.setattr(cli_mod, "_HAS_PROMPT_TOOLKIT", True)
    monkeypatch.setattr(cli_mod, "_pt_run_in_terminal", fake_run_in_terminal)
    monkeypatch.setattr("builtins.print", fake_print)

    asyncio.run(cli_mod._terminal_notice("hello"))

    assert events == ["run_in_terminal", ("print", "hello")]


def test_idle_ctrl_c_notice_uses_plain_text():
    source = (ROOT / "pawnlogic" / "cli.py").read_text(encoding="utf-8")
    marker = "# Idle input state: Ctrl+C only arms the double-press exit flow."
    idle_branch = source[source.index(marker):source.index("        except EOFError:", source.index(marker))]

    assert "await _terminal_notice(" in idle_branch
    assert "c(YELLOW" not in idle_branch
    assert "c(CYAN" not in idle_branch
    assert "\\x1b[" not in idle_branch


def test_no_preset_providers_and_three_supported_formats():
    from config.providers import MODELS, PROVIDERS
    from core.provider_formats import VALID_API_FORMATS

    assert PROVIDERS == {}
    assert MODELS == {}
    assert VALID_API_FORMATS == {"openai", "anthropic", "responses"}

    for doc in ["README.md", "README_zh-CN.md"]:
        text = (ROOT / doc).read_text(encoding="utf-8")
        assert "claude-opus-4-8" not in text
        assert "ds-v4-flash" not in text


def test_pwn_debug_disables_user_gdbinit_by_default(tmp_path, monkeypatch):
    cached = sys.modules.get("tools.pwn_chain")
    cached_file = getattr(cached, "__file__", "") if cached is not None else ""
    if cached is not None and str(ROOT) not in cached_file:
        del sys.modules["tools.pwn_chain"]
        tools_pkg = sys.modules.get("tools")
        if tools_pkg is not None and hasattr(tools_pkg, "pwn_chain"):
            delattr(tools_pkg, "pwn_chain")

    from tools import pwn_chain

    binary = tmp_path / "target' name"
    binary.write_text("not really an elf", encoding="utf-8")
    binary.chmod(0o755)
    captured = {}

    monkeypatch.setattr(pwn_chain, "_check_read", lambda path: (True, ""))
    monkeypatch.setattr(pwn_chain.shutil, "which", lambda name: "/usr/bin/gdb")

    def fake_run(cmd, timeout=30, cwd=None):
        captured["cmd"] = cmd
        return "Breakpoint 1, main ()\nrip 0x401000\n"

    monkeypatch.setattr(pwn_chain, "_run", fake_run)

    out = pwn_chain.tool_pwn_debug({
        "path": str(binary),
        "breakpoints": ["main"],
        "commands": ["info registers rip"],
    })

    assert "gdb -nx -batch" in captured["cmd"]
    assert str(binary) in shlex.split(captured["cmd"])
    assert "Breakpoint" in out


def test_pwn_chain_quotes_binary_paths_and_filters(tmp_path, monkeypatch):
    cached = sys.modules.get("tools.pwn_chain")
    cached_file = getattr(cached, "__file__", "") if cached is not None else ""
    if cached is not None and str(ROOT) not in cached_file:
        del sys.modules["tools.pwn_chain"]
        tools_pkg = sys.modules.get("tools")
        if tools_pkg is not None and hasattr(tools_pkg, "pwn_chain"):
            delattr(tools_pkg, "pwn_chain")

    from tools import pwn_chain

    binary = tmp_path / "bin' ; touch owned ; 'x"
    binary.write_bytes(b"\x7fELF")
    commands: list[str] = []

    monkeypatch.setattr(pwn_chain, "_check_read", lambda path: (True, ""))
    monkeypatch.setattr(pwn_chain, "_run", lambda cmd, *a, **kw: commands.append(cmd) or "")
    pwn_chain._ELF_CACHE.clear()

    pwn_chain.tool_inspect_binary({
        "path": str(binary),
        "strings_grep": "needle' ; echo owned ; 'x",
    })

    split_file_cmd = shlex.split(commands[0])
    assert split_file_cmd == ["file", str(binary)]

    split_strings_cmd = shlex.split(next(cmd for cmd in commands if cmd.startswith("strings ")))
    assert str(binary) in split_strings_cmd
    assert "needle' ; echo owned ; 'x" in split_strings_cmd
