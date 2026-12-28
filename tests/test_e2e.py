"""
Dynamic E2E tests — spawn real PawnLogic process and interact via pexpect.

These tests verify the CLI agent can start, process slash commands, and
exit cleanly without requiring real API keys (PAWNLOGIC_TEST_MODE=true).
"""

import importlib.util
import io
import json
import os
import re
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parent.parent

try:
    import pexpect
except ImportError:
    pytest.skip("pexpect not available (Windows or not installed)", allow_module_level=True)


def _wait_for_prompt(child, timeout=15):
    """Wait for PawnLogic to show main prompt, handling session selection first."""
    try:
        # Try to match session selection screen first
        idx = child.expect([
            "Resume session", "Enter",              # Session selection
            "You >", "You>"                          # Direct prompt (no sessions)
        ], timeout=timeout)
        
        if idx < 2:
            # Got session selection screen, press Enter to create new
            child.sendline("")
            child.expect(["You >", "You>"], timeout=10)
        # else: already at prompt, idx >= 2
    except pexpect.TIMEOUT:
        # Might be stuck, print debug info
        raise


def _seed_e2e_provider(pawnlogic_home: Path) -> None:
    """Seed one user-configured provider in an isolated E2E home (no presets exist)."""
    (pawnlogic_home / "custom_providers.json").write_text(
        json.dumps({
            "providers": {
                "e2e-openai": {
                    "base_url": "https://api.example.com/v1/chat/completions",
                    "api_key_env": "DEEPSEEK_API_KEY",
                    "label": "E2E OpenAI",
                    "api_format": "openai",
                    "active": True,
                },
            },
            "models": {
                "e2e-model": {
                    "id": "e2e-chat",
                    "provider": "e2e-openai",
                    "desc": "E2E test model",
                    "color": "\033[32m",
                    "vision": False,
                },
            },
            "provider_states": {"e2e-openai": True},
        }),
        encoding="utf-8",
    )


def _spawn_pawnlogic_process(tmp_path, *, prompt_toolkit_enabled: bool):
    """Spawn an isolated PawnLogic process for either terminal input mode."""
    test_home = tmp_path / "home"
    pawnlogic_home = test_home / ".pawnlogic"
    pawnlogic_home.mkdir(parents=True)
    _seed_e2e_provider(pawnlogic_home)

    env = os.environ.copy()
    env.update({
        "HOME": str(test_home),
        "PAWNLOGIC_HOME": str(pawnlogic_home),
        "PAWNLOGIC_TEST_MODE": "true",
        "DEEPSEEK_API_KEY": "sk-test-fake-key-for-ci",
        "PAWN_API_KEY": "test-fake-key",
        "ANTHROPIC_API_KEY": "sk-ant-test-fake",
        "TERM": "xterm" if prompt_toolkit_enabled else "dumb",
        "NO_COLOR": "1",
        "MCP_ENABLED": "false",  # Skip MCP for faster E2E startup
    })
    if prompt_toolkit_enabled:
        env.pop("PROMPT_TOOLKIT_ENABLED", None)
    else:
        env["PROMPT_TOOLKIT_ENABLED"] = "0"  # Force simple input() mode

    # Use sys.executable to ensure we use the correct python interpreter
    python_cmd = sys.executable if sys.executable else "python"
    return pexpect.spawn(
        f"{python_cmd} main.py",
        timeout=15,
        encoding="utf-8",
        env=env,
    )


def _spawn_interruptible_pawnlogic_process(tmp_path):
    """Spawn the fallback REPL with a stream that waits for Ctrl+C."""
    test_home = tmp_path / "interrupt-home"
    pawnlogic_home = test_home / ".pawnlogic"
    pawnlogic_home.mkdir(parents=True)
    _seed_e2e_provider(pawnlogic_home)
    trace_path = tmp_path / "stream-starts.log"
    bootstrap_dir = tmp_path / "interrupt-bootstrap"
    bootstrap_dir.mkdir()
    (bootstrap_dir / "sitecustomize.py").write_text(
        """
import os
import json
import time
from pathlib import Path

import core.session
from core.interrupts import raise_if_interrupted

trace_path = Path(os.environ["PAWNLOGIC_INTERRUPT_TRACE"])

def delayed_stream(*_args, **_kwargs):
    messages = _args[0]
    last_user = next(
        (message.get("content", "") for message in reversed(messages)
         if message.get("role") == "user"),
        "",
    )
    with trace_path.open("a", encoding="utf-8") as trace:
        trace.write(json.dumps(last_user) + "\\n")
    while True:
        time.sleep(0.02)
        raise_if_interrupted()
        yield {"choices": [{"delta": {"content": ""}}]}

core.session.stream_request = delayed_stream
""".lstrip(),
        encoding="utf-8",
    )

    env = os.environ.copy()
    env.update({
        "HOME": str(test_home),
        "PAWNLOGIC_HOME": str(pawnlogic_home),
        "PAWNLOGIC_TEST_MODE": "true",
        "DEEPSEEK_API_KEY": "test-key",
        "MCP_ENABLED": "false",
        "PROMPT_TOOLKIT_ENABLED": "0",
        "TERM": "dumb",
        "NO_COLOR": "1",
        "PAWNLOGIC_INTERRUPT_TRACE": str(trace_path),
    })
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT), str(bootstrap_dir), existing_pythonpath) if part
    )
    return pexpect.spawn(
        f"{sys.executable} main.py",
        cwd=str(ROOT),
        timeout=15,
        encoding="utf-8",
        env=env,
    ), trace_path


def _wait_for_stream_count(trace_path: Path, expected: int, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if trace_path.exists():
            starts = trace_path.read_text(encoding="utf-8").splitlines()
            if len(starts) >= expected:
                return starts
        time.sleep(0.05)
    starts = trace_path.read_text(encoding="utf-8").splitlines() if trace_path.exists() else []
    raise AssertionError(f"expected {expected} stream starts, got {starts!r}")


@pytest.fixture
def spawn_pawnlogic(tmp_path):
    """Spawn a PawnLogic process with simple input() for broad CLI coverage."""
    child = _spawn_pawnlogic_process(tmp_path, prompt_toolkit_enabled=False)
    try:
        yield child
    finally:
        if child.isalive():
            child.close(force=True)


@pytest.fixture
def spawn_pawnlogic_tui(tmp_path):
    """Spawn a PawnLogic process with Prompt Toolkit enabled."""
    child = _spawn_pawnlogic_process(tmp_path, prompt_toolkit_enabled=True)
    try:
        yield child
    finally:
        if child.isalive():
            child.close(force=True)


def test_startup_and_prompt(spawn_pawnlogic):
    """Verify PawnLogic starts and shows prompt without crashing."""
    child = spawn_pawnlogic
    try:
        _wait_for_prompt(child)
        assert "Traceback" not in child.before
        assert "ImportError" not in child.before
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT BEFORE TIMEOUT/EOF ===\n{child.before}")
        pytest.fail(f"Startup failed: {e}")


def test_slash_help(spawn_pawnlogic):
    """Send /help and verify output contains command info."""
    child = spawn_pawnlogic
    try:
        _wait_for_prompt(child)
        child.sendline("/help")
        child.expect(["Commands", "commands", "model", "/model"], timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"/help failed: {e}")


def test_slash_fuzzy_planguard(spawn_pawnlogic):
    """A unique slash-command subsequence reaches the registered handler."""
    child = spawn_pawnlogic
    try:
        _wait_for_prompt(child)
        child.sendline("/plg")
        child.expect("Auto-corrected: /plg -> /planguard", timeout=10)
        child.expect("Interactive plan-guard selector is unavailable", timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"/plg fuzzy dispatch failed: {e}")


def test_slash_fuzzy_ultra_sets_150_iteration_limit(spawn_pawnlogic):
    """The unique /ult shorthand selects the 150-iteration Ultra tier."""
    child = spawn_pawnlogic
    try:
        _wait_for_prompt(child)
        child.sendline("/ult")
        child.expect("Auto-corrected: /ult -> /ultra", timeout=10)
        child.expect("iter=150", timeout=10)
        child.expect("max_iter", timeout=10)
        child.expect("150", timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"/ult fuzzy dispatch failed: {e}")


def test_slash_ambiguous_fuzzy_command_lists_candidates(spawn_pawnlogic):
    """Ambiguous fuzzy input stays in the REPL and executes no candidate."""
    child = spawn_pawnlogic
    try:
        _wait_for_prompt(child)
        child.sendline("/qu")
        child.expect("Ambiguous command '/qu'", timeout=10)
        child.expect("/queue, /quit", timeout=10)
        _wait_for_prompt(child)
        child.sendline("/help")
        child.expect(["Commands", "commands", "model", "/model"], timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"Ambiguous fuzzy dispatch failed: {e}")


def test_slash_queue_resume_reports_empty_queue(spawn_pawnlogic):
    """The documented resume subcommand reaches the real queue handler."""
    child = spawn_pawnlogic
    try:
        _wait_for_prompt(child)
        child.sendline("/queue resume")
        child.expect("queue empty", timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"/queue resume failed: {e}")


def test_ctrl_c_retry_and_queue_resume_keep_one_recoverable_message(tmp_path):
    """Ctrl+C preserves one retry, whether the user presses Enter or resumes it.

    0.3.7: the readline fallback's recovery hint is a one-liner that
    no longer mentions the queue count.  The recovered prompt still
    appears at the ``You >`` prompt and the user can still resume via
    ``/queue resume`` (the internal alias for the explicit
    ``ControlAction(kind=RESUME, explicit=True)`` gate).
    """
    child, trace_path = _spawn_interruptible_pawnlogic_process(tmp_path)
    try:
        _wait_for_prompt(child)
        child.sendline("retry once")
        _wait_for_stream_count(trace_path, 1)

        child.sendcontrol("c")
        child.expect("Edit the recovered prompt", timeout=10)
        child.expect(r"You > .*retry once", timeout=10)

        # Pressing Enter consumes the preserved prompt once, rather than adding
        # a duplicate queue entry.
        child.sendline("")
        _wait_for_stream_count(trace_path, 2)
        time.sleep(0.2)
        assert len(trace_path.read_text(encoding="utf-8").splitlines()) == 2

        child.sendcontrol("c")
        child.expect("Edit the recovered prompt", timeout=10)
        child.sendline("/queue")
        child.expect(r"Queued: 1 message\(s\)", timeout=10)

        # The explicit command follows the same recovery path and is
        # interruptible without losing or duplicating the queued input.
        child.sendline("/queue resume")
        _wait_for_stream_count(trace_path, 3)
        time.sleep(0.2)
        assert len(trace_path.read_text(encoding="utf-8").splitlines()) == 3
        child.sendcontrol("c")
        child.expect("Edit the recovered prompt", timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"Ctrl+C recovery flow failed: {e}")
    finally:
        if child.isalive():
            child.close(force=True)


def _spawn_teardown_probe_process(tmp_path):
    """Spawn the live terminal with a probe that records the CLI teardown.

    The probe is a file write, not a log line: loguru's file sink is a daemon
    thread with a queue, so a teardown record can be lost if the process dies
    abruptly.  This is the invariant that matters, so it needs an unlosable
    witness.
    """
    test_home = tmp_path / "teardown-home"
    pawnlogic_home = test_home / ".pawnlogic"
    pawnlogic_home.mkdir(parents=True)
    _seed_e2e_provider(pawnlogic_home)
    bootstrap_dir = tmp_path / "teardown-bootstrap"
    bootstrap_dir.mkdir()
    marker_path = tmp_path / "teardown-ran.txt"
    (bootstrap_dir / "sitecustomize.py").write_text(
        """
import os
from pathlib import Path

import core.live_turn_control
import core.session

_marker = Path(os.environ["PAWNLOGIC_TEARDOWN_MARKER"])
_original = core.live_turn_control.shutdown_session


def _traced(session):
    _marker.write_text("teardown", encoding="utf-8")
    return _original(session)


core.live_turn_control.shutdown_session = _traced
core.session.shutdown_session = _traced
""".lstrip(),
        encoding="utf-8",
    )

    env = os.environ.copy()
    env.update({
        "HOME": str(test_home),
        "PAWNLOGIC_HOME": str(pawnlogic_home),
        "PAWNLOGIC_TEST_MODE": "true",
        "DEEPSEEK_API_KEY": "sk-test-fake-key-for-ci",
        "PAWN_API_KEY": "test-fake-key",
        "TERM": "xterm",
        "NO_COLOR": "1",
        "MCP_ENABLED": "false",
        "PAWNLOGIC_TEARDOWN_MARKER": str(marker_path),
    })
    env.pop("PROMPT_TOOLKIT_ENABLED", None)
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT), str(bootstrap_dir), existing_pythonpath) if part
    )
    child = pexpect.spawn(
        f"{sys.executable} main.py",
        cwd=str(ROOT),
        timeout=15,
        encoding="utf-8",
        env=env,
    )
    return child, marker_path


def test_idle_ctrl_c_exits_cleanly_and_runs_the_teardown(tmp_path):
    """Two idle Ctrl+C presses must exit the live terminal, not wedge it.

    The reported failure was one Ctrl+C at an idle prompt: the handler raised
    ``KeyboardInterrupt`` inside the Application task, which unwound through
    ``asyncio.run`` and skipped the CLI teardown entirely.
    ``session.shutdown()`` -- the only caller of which is that teardown -- is
    what releases the non-daemon Turn worker, so the process then blocked in
    ``threading._shutdown()``; and because the live observer had already
    disarmed SIGINT to ``SIG_IGN``, Ctrl+C could not break that hang either,
    leaving SIGKILL as the only way out.
    """
    child, marker_path = _spawn_teardown_probe_process(tmp_path)
    try:
        _wait_for_prompt(child)

        # First press only arms the confirm, exactly as the readline path does.
        # ``re.escape`` matters: pexpect compiles the pattern, and the bare
        # ``+`` in "Ctrl+C" would otherwise make it unmatchable against the
        # literal notice text.
        child.sendcontrol("c")
        child.expect(re.escape("Press Ctrl+C again"), timeout=15)
        assert child.isalive(), "a single idle Ctrl+C must not exit the REPL"

        child.sendcontrol("c")
        child.expect(pexpect.EOF, timeout=20)
        assert not child.isalive()
        assert marker_path.exists(), (
            "the CLI teardown never ran, so the non-daemon Turn worker was "
            "never released"
        )
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"idle Ctrl+C exit flow failed: {e}")
    finally:
        if child.isalive():
            child.close(force=True)


@pytest.mark.parametrize("replacement", ["edited prompt", "/replacement prompt"])
def test_ctrl_c_edit_replaces_the_preserved_prompt(tmp_path, replacement):
    """Plain and slash-prefixed edits replace the preserved prompt once."""
    child, trace_path = _spawn_interruptible_pawnlogic_process(tmp_path)
    try:
        _wait_for_prompt(child)
        child.sendline("original prompt")
        starts = _wait_for_stream_count(trace_path, 1)
        assert json.loads(starts[-1]) == "original prompt"

        child.sendcontrol("c")
        child.expect("Edit the recovered prompt", timeout=10)
        child.expect(r"You > .*original prompt", timeout=10)

        child.sendline(replacement)
        starts = _wait_for_stream_count(trace_path, 2)
        assert json.loads(starts[-1]) == replacement
        child.sendcontrol("c")
        child.expect("Edit the recovered prompt", timeout=10)
        child.expect(rf"You > .*{re.escape(replacement)}", timeout=10)

        # Enter must retry the edited prompt even when it starts with '/'.
        child.sendline("")
        starts = _wait_for_stream_count(trace_path, 3)
        assert json.loads(starts[-1]) == replacement
        child.sendcontrol("c")
        child.expect("Edit the recovered prompt", timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"Ctrl+C edit recovery failed: {e}")
    finally:
        if child.isalive():
            child.close(force=True)


@pytest.mark.parametrize("control", ["/queue clear"])
def test_ctrl_c_clear_control_discards_the_preserved_prompt(tmp_path, control):
    """Documented clear controls remain available during retry editing.

    0.3.7: the live UI hides ``/queue`` but the readline fallback's
    ``/queue clear`` and ``/abort`` commands are still reachable; the
    preserved prompt's "Saved N queued message" line is replaced by
    the one-liner "Edit the recovered prompt and press Enter...".
    """
    child, trace_path = _spawn_interruptible_pawnlogic_process(tmp_path)
    try:
        _wait_for_prompt(child)
        child.sendline("discard me")
        _wait_for_stream_count(trace_path, 1)

        child.sendcontrol("c")
        child.expect("Edit the recovered prompt", timeout=10)
        child.expect(r"You > .*discard me", timeout=10)

        child.sendline(control)
        child.expect("Cleared 1 queued message", timeout=10)
        child.sendline("/queue")
        child.expect(r"Queued: 0 message\(s\)", timeout=10)
        assert len(trace_path.read_text(encoding="utf-8").splitlines()) == 1
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"Ctrl+C clear-control recovery failed: {e}")
    finally:
        if child.isalive():
            child.close(force=True)


def test_slash_planguard_tui_applies_selected_mode(spawn_pawnlogic_tui):
    """The interactive selector applies the mode chosen after fuzzy dispatch."""
    child = spawn_pawnlogic_tui
    try:
        _wait_for_prompt(child)
        child.sendline("/plg")
        # The auto-correct notice renders in the in-Application transcript
        # (sink.print), not as raw host-PTY bytes, so the PTY sees the
        # selector itself. The notice line is asserted by the in-process
        # regression test for dispatch_live_slash.
        child.expect("Plan Guard Mode", timeout=10)
        child.send("2")
        child.send("\r")
        child.expect("plan_guard_mode=strict", timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"/planguard selector failed: {e}")


def test_slash_keys(spawn_pawnlogic):
    """Send /keys and verify output contains provider/API info."""
    child = spawn_pawnlogic
    try:
        _wait_for_prompt(child)
        child.sendline("/keys")
        child.expect(["Provider", "API", "Key"], timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"/keys failed: {e}")


def test_slash_mode(spawn_pawnlogic):
    """Send /mode and verify output contains user/debug mode info."""
    child = spawn_pawnlogic
    try:
        _wait_for_prompt(child)
        child.sendline("/mode debug")
        child.expect(["Debug mode enabled", "User-friendly mode enabled"], timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"/mode failed: {e}")


def test_slash_limits(spawn_pawnlogic):
    """Send /limits and verify output contains token/ctx info."""
    child = spawn_pawnlogic
    try:
        _wait_for_prompt(child)
        child.sendline("/limits")
        child.expect(["tokens", "token", "ctx", "Context"], timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"/limits failed: {e}")


def test_slash_sessions(spawn_pawnlogic):
    """Send /sessions and verify output contains session info."""
    child = spawn_pawnlogic
    try:
        _wait_for_prompt(child)
        child.sendline("/sessions")
        child.expect(["session", "Session", "No saved", r"\(no"], timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"/sessions failed: {e}")


def test_slash_model_list(spawn_pawnlogic):
    """Send /model and verify output contains model list."""
    child = spawn_pawnlogic
    try:
        _wait_for_prompt(child)
        child.sendline("/model")
        child.expect(["ds-", "claude", "hermes", "model", "Model"], timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"/model failed: {e}")


def test_slash_model_tui_selects_current_model(spawn_pawnlogic_tui):
    """The in-Application model selector applies the picked model alias."""
    child = spawn_pawnlogic_tui
    try:
        _wait_for_prompt(child)
        child.sendline("/model")
        # The selector renders the "Select model" title above the list.
        child.expect("Select model", timeout=10)
        # Pick the first model (digit "1") and confirm with Enter.
        child.send("1")
        child.send("\r")
        child.expect("Switched to", timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"/model TUI selector failed: {e}")


def test_slash_provider_tui_opens_manager(spawn_pawnlogic_tui):
    """The provider TUI panel opens under the live Application."""
    child = spawn_pawnlogic_tui
    try:
        _wait_for_prompt(child)
        child.sendline("/provider")
        # The provider TUI title and one provider row must be visible.
        child.expect("Provider Manager", timeout=10)
        child.expect("e2e-openai", timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"/provider TUI failed: {e}")


def test_slash_skills_tui_opens_picker(spawn_pawnlogic_tui):
    """The skill-pack TUI panel opens under the live Application."""
    child = spawn_pawnlogic_tui
    try:
        _wait_for_prompt(child)
        child.sendline("/skills")
        # The skill TUI renders the totals line and the action bar.
        child.expect("of ", timeout=10)
        child.expect("Save", timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"/skills TUI failed: {e}")


def test_clean_exit(spawn_pawnlogic):
    """Send EOF (ctrl+d) and verify clean exit."""
    child = spawn_pawnlogic
    try:
        _wait_for_prompt(child)
        child.sendeof()
        child.expect(pexpect.EOF, timeout=5)
        child.close()
        assert child.exitstatus != 1, f"Process crashed with exit code {child.exitstatus}"
    except pexpect.TIMEOUT as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"Clean exit failed: process didn't exit in 5s: {e}")


def _require_prompt_toolkit():
    """Skip live-composer tests only when the optional UI dependency is absent."""
    if importlib.util.find_spec("prompt_toolkit") is None:
        pytest.skip("prompt_toolkit is required for live-composer E2E tests")


def _spawn_controlled_turn_process(
    tmp_path,
    *,
    prompt_toolkit_enabled: bool,
    stream_mode: str,
):
    """Spawn a process with a deterministic native stream and blocking tool."""
    test_home = tmp_path / f"controlled-{stream_mode}-home"
    pawnlogic_home = test_home / ".pawnlogic"
    pawnlogic_home.mkdir(parents=True)
    _seed_e2e_provider(pawnlogic_home)
    trace_path = tmp_path / f"{stream_mode}-stream-trace.jsonl"
    tool_started_path = tmp_path / f"{stream_mode}-tool-started"
    tool_invocations_path = tmp_path / f"{stream_mode}-tool-invocations"
    stream_open_path = tmp_path / f"{stream_mode}-stream-open"
    stream_complete_path = tmp_path / f"{stream_mode}-stream-complete"
    cancellation_observed_path = tmp_path / f"{stream_mode}-cancellation-observed"
    recovery_settled_path = tmp_path / f"{stream_mode}-recovery-settled"
    release_path = tmp_path / f"{stream_mode}-release"
    mode_path = tmp_path / f"{stream_mode}-input-mode"
    bootstrap_dir = tmp_path / f"{stream_mode}-bootstrap"
    bootstrap_dir.mkdir()
    (bootstrap_dir / "sitecustomize.py").write_text(
        """
import json
import os
import time
from pathlib import Path

import core.session
from core.turn_cancellation import current_turn_cancellation
import pawnlogic.cli as cli

trace_path = Path(os.environ["PAWNLOGIC_CONTROL_TRACE"])
tool_started_path = Path(os.environ["PAWNLOGIC_CONTROL_TOOL_STARTED"])
tool_invocations_path = Path(os.environ["PAWNLOGIC_CONTROL_TOOL_INVOCATIONS"])
stream_open_path = Path(os.environ["PAWNLOGIC_CONTROL_STREAM_OPEN"])
stream_complete_path = Path(os.environ["PAWNLOGIC_CONTROL_STREAM_COMPLETE"])
cancellation_observed_path = Path(
    os.environ["PAWNLOGIC_CONTROL_CANCELLATION_OBSERVED"]
)
recovery_settled_path = Path(os.environ["PAWNLOGIC_CONTROL_RECOVERY_SETTLED"])
release_path = Path(os.environ["PAWNLOGIC_CONTROL_RELEASE"])
mode_path = Path(os.environ["PAWNLOGIC_CONTROL_MODE_PATH"])

_original_prefill_settled_recovery = cli.prefill_settled_recovery


def observed_prefill_settled_recovery(*args, **kwargs):
    result = _original_prefill_settled_recovery(*args, **kwargs)
    recovery_settled_path.write_text("settled", encoding="utf-8")
    return result


cli.prefill_settled_recovery = observed_prefill_settled_recovery

stream_mode = os.environ["PAWNLOGIC_CONTROL_STREAM_MODE"]
expected_mode = os.environ["PAWNLOGIC_CONTROL_EXPECTED_MODE"]
actual_mode = "prompt_toolkit" if cli._HAS_PROMPT_TOOLKIT else "readline"
if actual_mode != expected_mode:
    raise RuntimeError(
        f"expected {expected_mode} input mode, got {actual_mode}"
    )
mode_path.write_text(actual_mode, encoding="utf-8")

request_count = 0


def _trace_request(messages):
    users = [
        message.get("content", "")
        for message in messages
        if message.get("role") == "user"
    ]
    tool_results = [
        {
            "tool_call_id": message.get("tool_call_id", ""),
            "content": message.get("content", ""),
        }
        for message in messages
        if message.get("role") == "tool"
    ]
    with trace_path.open("a", encoding="utf-8") as trace:
        trace.write(
            json.dumps(
                {
                    "request": request_count,
                    "users": users,
                    "tool_results": tool_results,
                }
            )
            + "\\n"
        )


def controlled_read_file(_args):
    invocation_count = (
        tool_invocations_path.read_text(encoding="utf-8").count("\\n") + 1
        if tool_invocations_path.exists()
        else 1
    )
    with tool_invocations_path.open("a", encoding="utf-8") as invocations:
        invocations.write(f"call-{invocation_count}\\n")
    tool_started_path.write_text("started", encoding="utf-8")
    if invocation_count == 1:
        if stream_mode == "cancel":
            cancellation = current_turn_cancellation()
            while not release_path.exists():
                if cancellation is not None and cancellation.wait(timeout=5):
                    cancellation_observed_path.write_text(
                        "observed", encoding="utf-8"
                    )
                    break
        else:
            while not release_path.exists():
                time.sleep(0.02)
    return "controlled read_file result"


core.session.TOOL_MAP["read_file"] = controlled_read_file

def controlled_stream(messages, *_args, **_kwargs):
    global request_count
    request_count += 1
    _trace_request(messages)

    if stream_mode in {"tool", "multi_tool", "cancel"} and request_count == 1:
        tool_calls = [{
            "index": 0,
            "id": "call_blocking_read",
            "function": {
                "name": "read_file",
                "arguments": "{\\"path\\":\\"controlled\\"}",
            },
        }]
        if stream_mode == "multi_tool":
            tool_calls.append({
                "index": 1,
                "id": "call_skipped_read",
                "function": {
                    "name": "read_file",
                    "arguments": "{\\"path\\":\\"should-not-run\\"}",
                },
            })
        yield {
            "choices": [{
                "delta": {
                    "tool_calls": tool_calls,
                },
            }],
        }
        return

    if stream_mode == "text" and request_count == 1:
        yield {"choices": [{"delta": {"content": "first chunk "}}]}
        stream_open_path.write_text("open", encoding="utf-8")
        while not release_path.exists():
            time.sleep(0.02)
        yield {"choices": [{"delta": {"content": "second chunk"}}]}
        stream_complete_path.write_text("complete", encoding="utf-8")
        return

    users = [
        message.get("content", "")
        for message in messages
        if message.get("role") == "user"
    ]
    if stream_mode in {"tool", "multi_tool", "cancel"} and "steer: switch to plan B" in users:
        content = "steer applied"
    elif stream_mode in {"tool", "multi_tool", "cancel"} and request_count >= 3:
        content = "follow-up done"
    elif stream_mode in {"tool", "multi_tool", "cancel"}:
        content = "first turn done"
    else:
        content = "follow-up done"
    yield {"choices": [{"delta": {"content": content}}]}

core.session.stream_request = controlled_stream
""".lstrip(),
        encoding="utf-8",
    )

    env = os.environ.copy()
    env.update({
        "HOME": str(test_home),
        "PAWNLOGIC_HOME": str(pawnlogic_home),
        "PAWNLOGIC_TEST_MODE": "true",
        "DEEPSEEK_API_KEY": "test-key",
        "MCP_ENABLED": "false",
        "PROMPT_TOOLKIT_ENABLED": "1" if prompt_toolkit_enabled else "0",
        "TERM": "xterm" if prompt_toolkit_enabled else "dumb",
        "NO_COLOR": "1",
        "PAWNLOGIC_CONTROL_TRACE": str(trace_path),
        "PAWNLOGIC_CONTROL_TOOL_STARTED": str(tool_started_path),
        "PAWNLOGIC_CONTROL_TOOL_INVOCATIONS": str(tool_invocations_path),
        "PAWNLOGIC_CONTROL_STREAM_OPEN": str(stream_open_path),
        "PAWNLOGIC_CONTROL_STREAM_COMPLETE": str(stream_complete_path),
        "PAWNLOGIC_CONTROL_CANCELLATION_OBSERVED": str(
            cancellation_observed_path
        ),
        "PAWNLOGIC_CONTROL_RECOVERY_SETTLED": str(recovery_settled_path),
        "PAWNLOGIC_CONTROL_RELEASE": str(release_path),
        "PAWNLOGIC_CONTROL_MODE_PATH": str(mode_path),
        "PAWNLOGIC_CONTROL_STREAM_MODE": stream_mode,
        "PAWNLOGIC_CONTROL_EXPECTED_MODE": (
            "prompt_toolkit" if prompt_toolkit_enabled else "readline"
        ),
    })
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT), str(bootstrap_dir), existing_pythonpath) if part
    )
    child = pexpect.spawn(
        f"{sys.executable} main.py",
        cwd=str(ROOT),
        timeout=15,
        encoding="utf-8",
        env=env,
    )
    return {
        "child": child,
        "trace": trace_path,
        "tool_started": tool_started_path,
        "tool_invocations": tool_invocations_path,
        "stream_open": stream_open_path,
        "stream_complete": stream_complete_path,
        "cancellation_observed": cancellation_observed_path,
        "recovery_settled": recovery_settled_path,
        "release": release_path,
        "mode": mode_path,
    }


def _read_control_trace(trace_path: Path) -> list[dict]:
    if not trace_path.exists():
        return []
    return [
        json.loads(line)
        for line in trace_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _wait_for_control_trace(trace_path: Path, expected: int, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        records = _read_control_trace(trace_path)
        if len(records) >= expected:
            return records
        time.sleep(0.05)
    records = _read_control_trace(trace_path)
    raise AssertionError(f"expected {expected} model requests, got {records!r}")


def _wait_for_control_marker(marker_path: Path, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if marker_path.exists():
            return
        time.sleep(0.05)
    raise AssertionError(f"expected marker {marker_path.name!r}")


def _assert_no_control_trace(trace_path: Path, expected: int, timeout: float = 1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        records = _read_control_trace(trace_path)
        assert len(records) < expected, (
            f"unexpected model request before safe point: {records!r}"
        )
        time.sleep(0.05)


def test_mid_turn_tool_steer_applies_at_tool_safe_point(tmp_path):
    """A Prompt Toolkit steer is consumed after a blocking Tool Call completes."""
    _require_prompt_toolkit()
    process = _spawn_controlled_turn_process(
        tmp_path, prompt_toolkit_enabled=True, stream_mode="tool"
    )
    child = process["child"]
    try:
        _wait_for_prompt(child)
        child.sendline("long running task")
        records = _wait_for_control_trace(process["trace"], 1)
        assert records[0]["users"][-1] == "long running task"
        _wait_for_control_marker(process["mode"])
        assert process["mode"].read_text(encoding="utf-8") == "prompt_toolkit"
        _wait_for_control_marker(process["tool_started"])
        assert not process["release"].exists()

        child.sendline("steer: switch to plan B")
        _assert_no_control_trace(process["trace"], 2)

        process["release"].write_text("release", encoding="utf-8")
        records = _wait_for_control_trace(process["trace"], 2)
        second_users = records[1]["users"]
        assert second_users, f"second request has no user context: {records!r}"
        assert second_users[-1] == "steer: switch to plan B"
        child.expect("steer applied", timeout=10)
    finally:
        child.close(force=True)


def test_mid_turn_tool_steer_skips_unstarted_batch_calls(tmp_path):
    """A steer preserves protocol results without executing later tool calls."""
    _require_prompt_toolkit()
    process = _spawn_controlled_turn_process(
        tmp_path, prompt_toolkit_enabled=True, stream_mode="multi_tool"
    )
    child = process["child"]
    try:
        _wait_for_prompt(child)
        child.sendline("multi tool task")
        _wait_for_control_trace(process["trace"], 1)
        _wait_for_control_marker(process["tool_started"])

        child.sendline("steer: switch to plan B")
        _assert_no_control_trace(process["trace"], 2)

        process["release"].write_text("release", encoding="utf-8")
        records = _wait_for_control_trace(process["trace"], 2)
        assert records[1]["users"][-1] == "steer: switch to plan B"
        skipped = {
            result["tool_call_id"]: result["content"]
            for result in records[1]["tool_results"]
        }
        assert "call_skipped_read" in skipped
        assert skipped["call_skipped_read"].startswith("SKIPPED:")
        assert process["tool_invocations"].read_text(encoding="utf-8").splitlines() == [
            "call-1"
        ]
        child.expect("steer applied", timeout=10)
    finally:
        child.close(force=True)


def test_live_composer_defers_unsafe_slash_commands_but_allows_controls(tmp_path):
    """The live composer keeps queue controls usable during a running Turn."""
    _require_prompt_toolkit()
    process = _spawn_controlled_turn_process(
        tmp_path, prompt_toolkit_enabled=True, stream_mode="tool"
    )
    child = process["child"]
    try:
        _wait_for_prompt(child)
        child.sendline("long running task")
        _wait_for_control_trace(process["trace"], 1)
        _wait_for_control_marker(process["tool_started"])

        child.sendline("/model")
        child.expect("only /abort or /exit", timeout=5)
        _assert_no_control_trace(process["trace"], 2)

        # 0.3.7: ``/queue`` is hidden from the live UI.  Typing it
        # manually is still allowed (internal alias) so the test
        # exercises the explicit-resume path.
        child.sendline("/queue")
        child.expect("Message Queue Status", timeout=5)
        _assert_no_control_trace(process["trace"], 2)
    finally:
        process["release"].write_text("release", encoding="utf-8")
        child.close(force=True)


def test_live_ctrl_c_interrupts_one_turn_and_preserves_recovered_draft(tmp_path):
    """Prompt Toolkit Ctrl+C cancels the active Turn through its own token.

    0.3.7: the live terminal no longer prints ``Response stopped``;
    recovery is silent and the persistent status line briefly shows
    ``⏸ interrupted by user``.  The ``cancellation_observed`` control
    marker is the test-rig acknowledgement of the in-flight cancel,
    so we wait on it instead of scraping the now-removed banner.
    """
    _require_prompt_toolkit()
    process = _spawn_controlled_turn_process(
        tmp_path, prompt_toolkit_enabled=True, stream_mode="cancel"
    )
    child = process["child"]
    try:
        _wait_for_prompt(child)
        child.sendline("cancel this task")
        _wait_for_control_trace(process["trace"], 1)
        _wait_for_control_marker(process["tool_started"])

        child.sendcontrol("c")
        _wait_for_control_marker(process["cancellation_observed"], timeout=10)
        child.sendcontrol("u")  # clear the recovered draft before a slash command
        child.sendline("/queue")
        child.expect("Status: interrupted", timeout=10)
        child.expect(r"Queued: 1 message\(s\)", timeout=10)

        # 0.3.7: ``/abort`` clears the active Turn and the queue in one
        # call; the ``--all`` form is gone.  After the first ``/abort``
        # the queue is already empty, so the second call prints the
        # idle-style "no active Turn" message.
        child.sendline("/abort")
        child.expect("cleared", timeout=10)
        child.sendline("/abort")
        child.expect("no active Turn", timeout=10)
        child.sendline("/queue")
        child.expect(r"Queued: 0 message\(s\)", timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"live Ctrl+C cancellation failed: {e}")
    finally:
        if child.isalive():
            child.close(force=True)


def test_live_bare_escape_interrupts_one_turn_without_another_keypress(tmp_path):
    """A lone Escape reaches the active Turn within the bounded key window.

    0.3.7: the persistent status line shows ``⏸ interrupted by user``
    for 1.5 s after the user's Esc, then returns to ``Idle``.  The
    test rig's ``cancellation_observed`` marker is the in-flight
    acknowledgement; we wait on it instead of scraping the now-silent
    recovery banner.
    """
    _require_prompt_toolkit()
    process = _spawn_controlled_turn_process(
        tmp_path, prompt_toolkit_enabled=True, stream_mode="cancel"
    )
    child = process["child"]
    try:
        _wait_for_prompt(child)
        child.sendline("cancel this task with escape")
        _wait_for_control_trace(process["trace"], 1)
        _wait_for_control_marker(process["tool_started"])

        child.send("\x1b")
        _wait_for_control_marker(process["cancellation_observed"], timeout=1.0)

        # Esc leaves the interrupted prompt in the composer so it can be
        # edited/replaced.  Clear that draft before entering a queue command.
        # The cancellation marker is emitted by the blocking tool before the
        # scheduler's settlement callback can prefill the composer.  The
        # harness marker is written only after that callback returns, so
        # Ctrl-U cannot race the recovery prefill.
        _wait_for_control_marker(process["recovery_settled"], timeout=10)
        child.sendcontrol("u")
        child.sendline("/queue")
        child.expect("Status: interrupted", timeout=10)
        child.expect(r"Queued: 1 message\(s\)", timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"live Escape cancellation failed: {e}")
    finally:
        if child.isalive():
            child.close(force=True)


def test_live_escape_with_queued_steer_starts_fresh_turn(tmp_path):
    """P2-0 contract (ADR 0009 revision): Esc during a Turn with queued
    input is a pure interrupt — the queued head starts as a brand-new Turn
    and the interrupted prompt is not parked as a recovered draft.

    Regression: the previous Esc binding also sent CLAIM_STEER and
    discarded the receipt, popping the queued message out of the steer
    lane and losing it when the interrupted Turn could never resume.
    """
    _require_prompt_toolkit()
    process = _spawn_controlled_turn_process(
        tmp_path, prompt_toolkit_enabled=True, stream_mode="cancel"
    )
    child = process["child"]
    try:
        _wait_for_prompt(child)
        child.sendline("first task")
        _wait_for_control_trace(process["trace"], 1)
        _wait_for_control_marker(process["tool_started"])

        # Queue a steer while the first Turn is blocked inside the tool.
        child.sendline("second task")
        child.expect(r"queued \[", timeout=5)

        child.send("\x1b")
        _wait_for_control_marker(process["cancellation_observed"], timeout=1.0)

        # The queued head must now run as a fresh Turn: request 2 exists and
        # carries the queued message (conversation history persists across
        # turns, so earlier user messages remain in the users list).
        process["release"].write_text("go")
        entries = _wait_for_control_trace(process["trace"], 2)
        assert entries[0]["users"] == ["first task"]
        assert "second task" in entries[1]["users"], entries[1]

        # The fresh Turn runs to completion and its reply reaches the
        # transcript ("first turn done" is the controlled stream's answer
        # to the second request). No "Status: interrupted" lingers — the
        # queue took over, which is the P2-0 point.
        child.expect("first turn done", timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"live Escape steer handoff failed: {e}")
    finally:
        if child.isalive():
            child.close(force=True)


def test_live_escape_prefills_recovered_draft_for_edit_and_replace(tmp_path):
    """Escape stops once and makes the recovered prompt directly editable.

    0.3.7: recovery is silent on the user UI.  The persistent status
    line briefly carries the "edit the draft" hint; the recovered
    text shows up in the composer's prompt region instead of a
    banner.  The test synchronizes on the harness's recovery-settled
    marker and proves the prefill by appending to the draft and
    asserting the submitted text.
    """
    _require_prompt_toolkit()
    process = _spawn_controlled_turn_process(
        tmp_path, prompt_toolkit_enabled=True, stream_mode="cancel"
    )
    child = process["child"]
    try:
        _wait_for_prompt(child)
        child.sendline("original escape prompt")
        _wait_for_control_trace(process["trace"], 1)
        _wait_for_control_marker(process["tool_started"])

        child.send("\x1b")
        _wait_for_control_marker(process["cancellation_observed"], timeout=1.0)
        # Wait for the settlement callback itself, not for the recovered text
        # in the PTY stream: that text was already echoed when the prompt was
        # first submitted, so a text match can return before the prefill runs
        # and let typed keys interleave with it (issue #221).  The callback
        # runs on the Application loop and sets the buffer synchronously, so
        # keys sent after the marker are applied to the prefilled draft.
        _wait_for_control_marker(process["recovery_settled"], timeout=10)

        # The prefilled line is a replacement draft with the cursor at its
        # end.  Appending proves the draft is really in the composer; this
        # Enter must run the edited text exactly once and must not replay the
        # original prompt.
        child.sendline(" (edited)")
        records = _wait_for_control_trace(process["trace"], 2, timeout=10)
        assert records[1]["users"][-1] == "original escape prompt (edited)"
        assert len(records) == 2

        child.sendcontrol("c")
        _wait_for_control_marker(process["cancellation_observed"], timeout=10)
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        print(f"\n=== OUTPUT ===\n{child.before}")
        pytest.fail(f"live Escape recovery edit failed: {e}")
    finally:
        if child.isalive():
            child.close(force=True)


def test_prompt_toolkit_text_stream_is_not_torn_apart(tmp_path):
    """A text-only stream completes before a submitted follow-up is requested."""
    _require_prompt_toolkit()
    process = _spawn_controlled_turn_process(
        tmp_path, prompt_toolkit_enabled=True, stream_mode="text"
    )
    child = process["child"]
    try:
        _wait_for_prompt(child)
        child.sendline("text streaming task")
        _wait_for_control_trace(process["trace"], 1)
        _wait_for_control_marker(process["stream_open"])
        assert process["mode"].read_text(encoding="utf-8") == "prompt_toolkit"

        # Alt+Enter explicitly queues a natural-completion follow-up while a
        # text-only stream is active; plain Enter is reserved for steering.
        child.send("follow-up after text")
        child.send("\x1b\r")
        _assert_no_control_trace(process["trace"], 2)

        process["release"].write_text("release", encoding="utf-8")
        _wait_for_control_marker(process["stream_complete"])
        child.expect("second chunk", timeout=10)
        records = _wait_for_control_trace(process["trace"], 2)
        assert records[1]["users"][-1] == "follow-up after text"
        try:
            child.expect("follow-up done", timeout=10)
        except pexpect.TIMEOUT:
            child.sendline("/queue")
            child.expect(["Queued:", pexpect.TIMEOUT], timeout=3)
            print(f"\n=== CHILD TAIL AT TIMEOUT ===\n{child.before!r}")
            raise
    finally:
        child.close(force=True)


def test_plain_enter_inputs_are_previewed_and_drained_after_text_stream(tmp_path):
    """Rapid Enter submissions execute without START errors.

    0.3.7: the live terminal no longer surfaces a per-row ``queued
    [steer] ...`` preview above the composer; the user's typed text
    is auto-enqueued silently and the scheduler admits it after the
    active Turn completes.  The trace below proves the queue was
    admitted and drained in submission order; the visual
    preview-row assertion was removed because the preview is now
    hidden by design.
    """
    _require_prompt_toolkit()
    process = _spawn_controlled_turn_process(
        tmp_path, prompt_toolkit_enabled=True, stream_mode="text"
    )
    child = process["child"]
    try:
        _wait_for_prompt(child)
        child.sendline("text streaming task")
        _wait_for_control_trace(process["trace"], 1)
        _wait_for_control_marker(process["stream_open"])

        # 0.3.7: plain Enter auto-enqueues without printing a per-row
        # preview.  The user only sees the typed text in the composer
        # (the ``child.sendline`` echoes it) and the persistent status
        # line continues to show "Running" / "Esc to interrupt".
        child.sendline("second queued question")
        child.sendline("third queued question")
        _assert_no_control_trace(process["trace"], 2)

        process["release"].write_text("release", encoding="utf-8")
        records = _wait_for_control_trace(process["trace"], 3, timeout=10)
        assert records[1]["users"][-1] == "second queued question"
        assert records[2]["users"][-1] == "third queued question"
        assert "Internal error" not in child.before

        # A physical terminal encodes Enter as carriage return.  Use the same
        # sequence as Prompt Toolkit's ``enter`` binding instead of pexpect's
        # LF-only ``sendline`` convenience method.
        fourth_input = "fourth question after queue drain\r"
        assert child.send(fourth_input) == len(fourth_input)
        records = _wait_for_control_trace(process["trace"], 4, timeout=10)
        assert records[3]["users"][-1] == "fourth question after queue drain"
    finally:
        child.close(force=True)


def test_readline_fallback_stays_serial_during_blocking_tool(tmp_path):
    """The readline fallback buffers input until the active Turn completes."""
    process = _spawn_controlled_turn_process(
        tmp_path, prompt_toolkit_enabled=False, stream_mode="tool"
    )
    child = process["child"]
    try:
        _wait_for_prompt(child)
        child.sendline("serial task")
        records = _wait_for_control_trace(process["trace"], 1)
        assert records[0]["users"][-1] == "serial task"
        _wait_for_control_marker(process["tool_started"])
        assert process["mode"].read_text(encoding="utf-8") == "readline"

        child.sendline("buffered follow-up")
        _assert_no_control_trace(process["trace"], 2)

        process["release"].write_text("release", encoding="utf-8")
        records = _wait_for_control_trace(process["trace"], 2)
        assert records[1]["users"][-1] == "serial task"
        child.expect("first turn done", timeout=10)

        records = _wait_for_control_trace(process["trace"], 3)
        assert records[2]["users"][-1] == "buffered follow-up"
        try:
            child.expect("follow-up done", timeout=10)
        except pexpect.TIMEOUT:
            child.sendline("/queue")
            child.expect(["Queued:", pexpect.TIMEOUT], timeout=3)
            print(f"\n=== CHILD TAIL AT TIMEOUT ===\n{child.before!r}")
            raise
    finally:
        child.close(force=True)


def test_live_terminal_never_enters_alternate_screen_or_mouse_capture(tmp_path):
    """ADR 0010 byte-level contract: native scrolling and copy/paste are
    sacred. The live terminal must never emit the alternate-screen mode or
    mouse-tracking mode sequences — those are what silently break the
    terminal's own scrollback, text selection, and wheel scrolling."""
    _require_prompt_toolkit()
    child = _spawn_pawnlogic_process(tmp_path, prompt_toolkit_enabled=True)
    stream = io.StringIO()
    child.logfile_read = stream
    try:
        # Startup + composer render is where the terminal modes would be
        # set; no command interaction is needed to detect them. The live
        # composer ignores bare EOF, so exit via the quit command.
        _wait_for_prompt(child, timeout=30)
        child.sendline("/quit")
        child.expect(pexpect.EOF, timeout=15)
    finally:
        if child.isalive():
            child.close(force=True)
    raw = stream.getvalue()
    forbidden = (
        "\x1b[?1049h", "\x1b[?1049l",          # alternate screen
        "\x1b[?1000h", "\x1b[?1000l",          # mouse tracking
        "\x1b[?1002h", "\x1b[?1002l",
        "\x1b[?1003h", "\x1b[?1003l",
        "\x1b[?1006h", "\x1b[?1006l",
    )
    for sequence in forbidden:
        assert sequence not in raw, (
            f"forbidden mode sequence {sequence!r} found in the live stream; "
            "native scrolling/copy would break (ADR 0010)"
        )
