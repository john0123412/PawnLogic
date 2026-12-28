#!/usr/bin/env python3
"""
PawnLogic CLI.

Multi-provider runtime, vision support, SQLite persistence, CoT guidance,
GSA skill archive, spec-driven execution, and GSD project state.
"""
import os, sys, shutil, argparse, asyncio, signal
from typing import Any
from pawnlogic.repl import (
    ReplSignalState,
    read_text_cache as _read_text_cache,
    restore_last_input_buffer as _restore_last_input_buffer,
    safe_write_history,
    terminal_notice,
    write_text_cache as _write_text_cache,
)
from pawnlogic.extension_host import ExtensionHost
from pawnlogic.headless import _run_eval_mode
from pawnlogic.completion_sources import (
    FallbackCompletion,
    builtin_command_completion_words as _builtin_command_completion_words,
    matching_command_words as _matching_command_words,
    merge_completion_sources,
    mode_completion_items as _mode_completion_items,
    pawn_fuzzy_match as _pawn_fuzzy_match,
    readline_command_candidates as _readline_command_candidates,
)
from pawnlogic.startup import (
    default_pawnlogic_home as _default_pawnlogic_home,
    ensure_runtime_dir_writable,
    has_any_api_key,
    install_proxy as _install_proxy,
    manual_load_env as _manual_load_env,
    redact_proxy_url as _redact_proxy_url,
)
from pawnlogic.live_repl import (
    build_bottom_toolbar,
    build_live_style,
    build_prompt_toolkit_bindings,
    build_queue_preview,
    dispatch_live_input,
    dispatch_live_slash,
    install_live_interrupt_handler,
    is_interrupted_recovery_control as _is_interrupted_recovery_control,
    prefill_settled_recovery,
    restore_interrupted_repl_input as _restore_interrupted_repl_input,
)
from pawnlogic.restart_recovery import (
    parse_cli_arguments,
    prepare_cli_recovery,
)

if sys.version_info < (3, 10):
    print(
        "PawnLogic requires Python 3.10+. Current version: "
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        file=sys.stderr,
    )
    raise SystemExit(1)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _fatal_startup_import_error(exc: ImportError) -> None:
    print(
        "PawnLogic failed to start: dependencies are missing or a config module could not be imported.\n"
        f"Error: {exc}\n"
        "For a source checkout, run: pip install -e .\n"
        "For a pip installation, run: pip install --upgrade pawnlogic",
        file=sys.stderr,
    )
    raise SystemExit(1)

# Exit sentinel returned by handle_slash when the user asks to exit.
# Re-exported from core.commands._common; the new system.py /exit handler
# returns the same sentinel object so identity comparison still works.
try:
    from core.commands._common import EXIT_SENTINEL as _EXIT_SENTINEL
    from core.context_window import resolve_context_budget
    from core.turn_scheduler import SchedulerError

    # Deferred render queue. /load and /resume set it; the main loop consumes
    # it before prompt_async. State lives in core/commands/_common.py.
    from core.commands._common import set_deferred_history, take_deferred_history

    # Provider/key helpers used by main()'s startup wizard. Their canonical
    # definitions live in core/commands/provider.py (loaded eagerly by
    # core.commands.__init__).
    from core.commands.provider import _visible_models
except ImportError as _startup_import_error:
    _fatal_startup_import_error(_startup_import_error)

try:
    import readline  # noqa - not available on native Windows; tab completion is in main().
except ImportError:
    readline = None
from pathlib import Path

# P2 CLI UX: prompt_toolkit / rich availability detection.
# PROMPT_TOOLKIT_ENABLED=0/false forces the fallback path for E2E tests.
_FORCE_DISABLE_PT = os.getenv("PROMPT_TOOLKIT_ENABLED", "1").lower() in ("0", "false")

_HAS_PROMPT_TOOLKIT = False
_HAS_RICH = False
_PT_IMPORT_ERROR = None
_RICH_IMPORT_ERROR = None
try:
    if _FORCE_DISABLE_PT:
        raise ImportError("Prompt toolkit disabled by PROMPT_TOOLKIT_ENABLED=0")
    from prompt_toolkit.completion import Completer, Completion
    from prompt_toolkit.formatted_text import StyleAndTextTuples
    from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
    from prompt_toolkit.history import FileHistory
    from prompt_toolkit.styles import Style as _PTStyle
    from prompt_toolkit.formatted_text import HTML
    from prompt_toolkit.application import run_in_terminal as _pt_run_in_terminal
    from pawnlogic.terminal_frames import create_live_output as _create_live_output
    _HAS_PROMPT_TOOLKIT = True
except Exception as _e:
    _PT_IMPORT_ERROR = str(_e)
    _pt_run_in_terminal = None
    _create_live_output = None
    # Define dummy classes to prevent NameError in class definitions below
    class Completer:
        pass

    Completion = FallbackCompletion

    class AutoSuggestFromHistory:
        pass


async def _terminal_notice(text: str) -> None:
    """Print a REPL notice without being erased by prompt_toolkit repainting."""
    runner = _pt_run_in_terminal if _HAS_PROMPT_TOOLKIT else None
    await terminal_notice(text, runner)

try:
    from rich.console import Console as _RichConsole
    from rich.markdown import Markdown as _RichMarkdown
    from rich.theme import Theme
    _pawn_rich_theme = Theme({
        "markdown.code": "dim cyan",
        "markdown.code_block": "dim cyan",
        "markdown.link": "underline cyan",
        "markdown.link_url": "dim blue",
    })
    _rich_console = _RichConsole(
        force_terminal=True,
        highlight=True,
        theme=_pawn_rich_theme,
        soft_wrap=True,
    )
    _HAS_RICH = True
except Exception as _e:
    _RICH_IMPORT_ERROR = str(_e)
    _rich_console = None

# Load .env at startup before importing config.
_PAWNLOGIC_DIR = _default_pawnlogic_home()
_ENV_PATH = _PAWNLOGIC_DIR / ".env"

try:
    from dotenv import load_dotenv
    if _ENV_PATH.exists():
        load_dotenv(dotenv_path=_ENV_PATH)
except ImportError:
    if _ENV_PATH.exists():
        print(
            "\033[93m  ⚠ Warning: python-dotenv is not installed; using the built-in .env parser.\033[0m",
            file=sys.stderr,
        )
        _manual_load_env(_ENV_PATH)

ENV_TEMPLATE = """# PawnLogic .env template.
#
# No preset providers are bundled. Copy this file to ~/.pawnlogic/.env only if
# you want to fill it yourself, or run `pawn` and use the first-run wizard,
# or add a provider later with `/provider add`.
# This file stores secrets only. MCP server declarations belong in
# mcp_configs.json.
#
# Security: never commit .env files.
#
# Supported API formats (you fill in the endpoint, model, and key):
#   - openai     (OpenAI Chat Completions: /chat/completions)
#   - anthropic  (Anthropic Messages: /messages)
#   - responses  (OpenAI Responses: /responses)
#
# The key variable name is the one you choose when adding the provider.
# Example:
# MYAPI_API_KEY=
#
# Optional runtime settings.
# PAWNLOGIC_LOG_LEVEL=INFO
"""

MCP_CONFIG_TEMPLATE = """{
  "mcpServers": {
    "tavily": {
      "command": "npx",
      "args": ["-y", "tavily-mcp"],
      "env": {
        "TAVILY_API_KEY": "${TAVILY_API_KEY}"
      }
    },
    "playwright": {
      "command": "npx",
      "args": ["-y", "@playwright/mcp"]
    },
    "filesystem": {
      "command": "npx",
      "args": [
        "-y",
        "@modelcontextprotocol/server-filesystem",
        "/tmp"
      ]
    },
    "fetch": {
      "enabled": false,
      "command": "uvx",
      "args": ["mcp-server-fetch"],
      "allow_network_install": false
    }
  }
}
"""


def _ensure_runtime_templates(runtime_dir: Path) -> None:
    """Create user-editable config templates without enabling optional tools."""
    templates = {
        "env.example": ENV_TEMPLATE,
        "mcp_configs.example.json": MCP_CONFIG_TEMPLATE,
    }
    for name, content in templates.items():
        path = runtime_dir / name
        if not path.exists():
            path.write_text(content, encoding="utf-8")


# Redacted for display: the raw proxy URL may carry credentials (userinfo).
PROXY_STATUS = _redact_proxy_url(_install_proxy())

try:
    import config  # kept for backward-compat attribute access
    from core.state import state as _runtime_state, set_output_mode
    from config import (
        VERSION, DYNAMIC_CONFIG,
        MODELS, DB_PATH, PROVIDERS,
        validate_api_key, list_vision_models,
    )
    from utils.ansi       import c, cp, rl_wrap, strip_ansi, BOLD, GRAY, CYAN, GREEN, YELLOW, RED, MAGENTA
    from core.session     import (
        AgentSession, STATE_FILENAME,
        attach_external_mcp_tools, detach_external_mcp_tools,
        TurnInterrupted, extension_tool_registry,
    )
    from core.interrupts import turn_interrupt_handler
    from core.memory import init_db
    from core.persistence import (
        session_continue,
        session_load,
        _display_session_history,
    )
    # loguru logging module
    from core.logger import logger, setup_logger
except ImportError as _startup_import_error:
    _fatal_startup_import_error(_startup_import_error)


_EXTENSION_HOST = ExtensionHost()

# ════════════════════════════════════════════════════════
# Interactive API key setup wizard.
# ════════════════════════════════════════════════════════





# ════════════════════════════════════════════════════════
# Help text.
# ════════════════════════════════════════════════════════

HELP_TEXT = f"""
{c(BOLD+CYAN, f"PawnLogic {VERSION} — Commands")}

{c(BOLD, "Conversation")}
  {c(YELLOW, "/mode [name|list]")}  Show/switch mode profile (ctf/pentest); /mode debug|user for output
  {c(YELLOW, "/model [alias]")}   Switch model; only active providers with keys are shown
  {c(YELLOW, "/clear")}           Clear context while keeping pinned messages
  {c(YELLOW, "/context")}         Show context size and token estimate
  {c(YELLOW, "/pin [n]")}         Pin the last n messages
  {c(YELLOW, "/unpin")}           Clear all pinned messages
  {c(YELLOW, "/history")}         Show indexed message history
  {c(YELLOW, "/undo [n]")}        Undo recent turns
  {c(YELLOW, "/abort")}           Interrupt active Turn and clear all queued input
  {c(YELLOW, "/compact")}         Summarize and compact context
  {c(YELLOW, "/think <prompt>")}  Run one deeper reasoning turn
  {c(YELLOW, "/cd <path>")}       Change working directory
  {c(YELLOW, "/file <path>")}     Add a file to context

{c(BOLD, "API & Models")}
  {c(CYAN, "/setkey")}            Run API key setup again
  {c(CYAN, "/keys")}              Show configured key status
  {c(CYAN, "/provider")}          Open provider management panel
  {c(CYAN, "/provider list")}     List provider status
  {c(CYAN, "/provider add")}      Add a custom provider
  {c(CYAN, "/provider fetch <name>")} Fetch and select provider models
  {c(CYAN, "/provider update <name>")} Re-fetch provider models
  {c(CYAN, "/provider activate <name>")} Show selected provider models
  {c(CYAN, "/provider deactivate <name>")} Hide provider models
  {c(CYAN, "/provider test <model>")} Test provider connectivity
  {c(CYAN, "/provider effort <name> on|off")} Send reasoning_effort for a custom provider
  {c(CYAN, "/provider plan <name> [on|off]")} Ask a custom provider's models for a <plan> (default on)
  {c(CYAN, "/provider remove <name>")} Remove a custom provider

{c(BOLD, "Sessions & Memory")}
  {c(CYAN, "/save [name]")}       Save current session
  {c(CYAN, "/load <name|n>")}     Load a saved session
  {c(CYAN, "/sessions")}          List sessions
  {c(CYAN, "/resume [n]")}        Resume and display history
  {c(CYAN, "/rename <n|name> <new>")} Rename a saved session
  {c(CYAN, "/del <name|n>")}      Delete a saved session
  {c(MAGENTA, "/memorize [topic]")} Save a summary to knowledge base
  {c(MAGENTA, "/knowledge [query]")} Search knowledge entries
  {c(MAGENTA, "/forget <id>")}      Delete a knowledge entry
  {c(MAGENTA, "/memo <text>")}      Archive a skill note manually

{c(BOLD, "Delegated Agents")}
  {c(CYAN, "/worker [alias|auto]")} Select the preferred visible worker model
  {c(CYAN, "/agent policy show")} Show delegated-agent routing policy
  {c(CYAN, "/agent run <role> <objective>")} Prepare a safe delegation request

{c(BOLD, "Extensions")}
  {c(CYAN, "/extension list")}        List installed Extensions
  {c(CYAN, "/extension status [name]")} Show Extension state
  {c(CYAN, "/extension enable <name>")} Enable an installed Extension
  {c(CYAN, "/extension disable <name>")} Disable an Extension

{c(BOLD, "Runtime")}
  {c(YELLOW, "/effort [level]")} Reasoning effort: off/low/medium/high/xhigh/max; no arg opens a selector
  {c(YELLOW, "/limits")} Show current limits
  {c(GREEN, "/low")}   Alias for effort low
  {c(YELLOW, "/mid")}  Alias for effort medium
  {c(MAGENTA, "/deep")} Alias for effort high
  {c(RED, "/max")}     Alias for effort xhigh
  {c(BOLD + CYAN, "/ultra")} Alias for effort max (150 iterations)
  {c(YELLOW, "/planguard [mode]")} Select plan-guard mode; no arg opens a selector
  {c(YELLOW, "/tokens /ctx /iter <n>")} Set max_tokens, context limit, or max iterations
  {c(YELLOW, "/toolsize /fetchsize <n>")} Set tool or web-fetch output truncation
  {c(YELLOW, "/time [seconds]")} Show or set the time budget
  {c(YELLOW, "/stats /ping /failures")} Token usage, cache keepalive, failure records
  {c(YELLOW, "/webstatus /browserstatus /docker /pwnenv")} Tool status

{c(BOLD, "Projects & History")}
  {c(YELLOW, "/init_project [desc]")} Create .pawn_state.md
  {c(YELLOW, "/state")}               Show .pawn_state.md
  {c(YELLOW, "/ctf init [name]")}       Create a CTF challenge directory (name optional)
  {c(YELLOW, "/ctf status")}           Show CTF workspace metadata
  {c(YELLOW, "/ctf solved [flag]")}    Mark a confirmed flag as solved
  {c(YELLOW, "/ctf writeup")}          Export CTF writeup draft
  {c(CYAN, "/chat list [n]")}         List recent sessions
  {c(CYAN, "/chat find <keyword>")}   Search all sessions
  {c(CYAN, "/workspace status")}      Show workspace status
  {c(CYAN, "/skills")}                 Manage skill packs
  {c(CYAN, "/skills install <repo_url>")} Install a git-backed skill pack

{c(YELLOW, "/help")} Show this list   {c(YELLOW, "/exit")} Exit
"""


# ════════════════════════════════════════════════════════
# /init_project command implementation.
# ════════════════════════════════════════════════════════





# ════════════════════════════════════════════════════════
# GSA helper: /memo archive logic.
# ════════════════════════════════════════════════════════







# ════════════════════════════════════════════════════════
# /provider command handling.
# ════════════════════════════════════════════════════════




















# ════════════════════════════════════════════════════════
# Slash commands.
# ════════════════════════════════════════════════════════

async def handle_slash(cmd: str, session: AgentSession):
    """Thin entry shell. Parses the raw line into a CommandContext and
    forwards to the dispatcher in core.commands.

    When the live terminal is running, ``handle_slash`` attaches the
    current :class:`PersistentTerminalController` to the context so
    selectors can run through ``controller.run_selector`` instead of
    spawning their own ``Application`` (ADR 0010).
    """
    from core.commands import CommandContext, dispatch
    parts = cmd.strip().split(None, 2)
    controller = _get_live_terminal_controller()
    ctx = CommandContext(
        verb = parts[0].lower(),
        arg  = parts[1].strip() if len(parts) > 1 else "",
        arg2 = parts[2].strip() if len(parts) > 2 else "",
        session = session,
        terminal_controller=controller,
    )
    return await dispatch(ctx)


# ── Live-terminal controller holder ────────────────────────────────────────
# ``run()`` publishes the active PersistentTerminalController here so
# ``handle_slash`` (defined at module scope) can attach it to the
# CommandContext.  The holder is reset to ``None`` on every entry to
# ``run()`` so that stale controllers from a previous invocation cannot
# leak into the next session.

_LIVE_TERMINAL_CONTROLLER_HOLDER: dict[str, Any] = {}


def _publish_live_terminal_controller(controller: Any) -> None:
    """Publish or clear the controller that ``handle_slash`` will attach.

    Also registers the confirmation seam in ``core.operation_policy``:
    while the live terminal is up, a live event loop and controller are
    published so high-risk tool confirmations render as the
    in-Application yes/no modal instead of a raw ``input()`` that
    races the composer for stdin. Clearing the controller also clears
    the loop, restoring the synchronous confirmation path.
    """
    _LIVE_TERMINAL_CONTROLLER_HOLDER["controller"] = controller
    try:
        from core.operation_policy import (
            register_confirmation_controller,
            register_confirmation_loop,
        )

        register_confirmation_controller(controller)
        register_confirmation_loop(
            controller.terminal._loop if controller is not None else None
        )
    except Exception:
        # Best-effort seam: if registration fails, the tool path falls
        # back to its non-interactive denial.
        pass


def _get_live_terminal_controller() -> Any:
    """Return the controller ``run()`` published, or ``None``."""
    return _LIVE_TERMINAL_CONTROLLER_HOLDER.get("controller")





# ════════════════════════════════════════════════════════
# main
# ════════════════════════════════════════════════════════

def _safe_write_history(path: str) -> None:
    """Write the readline history file without surfacing non-critical errors."""
    safe_write_history(readline, path)


# ════════════════════════════════════════════════════════
# P2.6: Claude Code style inline model selector.
# ════════════════════════════════════════════════════════



# ════════════════════════════════════════════════════════
# P2: rich Markdown renderer used by session.py.
# ════════════════════════════════════════════════════════

def render_agent_output(text: str) -> None:
    """
    Render agent text output.
    - With rich: detect Markdown structures and render them.
    - Without rich: print directly.

    Model text is stripped of ANSI escapes first: this path reaches the real
    terminal in the readline fallback and in ``pawn --eval`` human mode, where
    nothing else filters control sequences.
    """
    text = strip_ansi(text)
    if not _HAS_RICH or not text.strip():
        print(text)
        return

    # Detect common Markdown structures.
    _md_indicators = ("```", "**", "| ", "## ", "- ", "1. ", "> ", "---", "===", "~~")
    has_md = any(indicator in text for indicator in _md_indicators)

    if has_md:
        try:
            _rich_console.print(_RichMarkdown(text, code_theme="monokai"))
            return
        except Exception:
            pass  # Fall back when rendering fails.

    print(text)


# ════════════════════════════════════════════════════════
# P2.6.4: PawnCompleter with built-in fuzzy matching.
#
# Root fix: FuzzyCompleter uses get_word_before_cursor() as its pattern. Since
# "/" is a non-word character, deleting back to "/" returns an empty string and
# recomputes start_position=0. That conflicts with the inner -N start_position
# and makes the menu disappear. This completer owns fuzzy matching and display
# highlighting directly.
# ════════════════════════════════════════════════════════

class PawnCompleter(Completer):
    """
    PawnLogic completer with built-in fuzzy matching.

    - Activates for any input starting with /, including a single slash.
    - Matches examples such as /mdl -> /model and /model d -> /model ds-v4-flash.
    - Always replaces the whole slash command line with start_position=-len(text).
    - Highlights matched characters and keeps metadata on the right.
    """

    def __init__(
        self,
        words: list[str],
        meta_dict: dict[str, str] | None = None,
        dynamic_command_provider=None,
        dynamic_model_provider=None,
        dynamic_extension_provider=None,
        dynamic_mode_provider=None,
    ):
        self.words    = words
        self.meta_dict = meta_dict or {}
        self.dynamic_command_provider = dynamic_command_provider
        self.dynamic_model_provider = dynamic_model_provider
        self.dynamic_extension_provider = dynamic_extension_provider
        self.dynamic_mode_provider = dynamic_mode_provider

    def _completion_words(self) -> tuple[list[str], dict[str, str]]:
        return merge_completion_sources(
            self.words,
            self.meta_dict,
            command_provider=self.dynamic_command_provider,
            model_provider=self.dynamic_model_provider,
            extension_provider=self.dynamic_extension_provider,
            mode_provider=self.dynamic_mode_provider,
        )

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor

        # Only command input starts completion; regular text is ignored.
        if not text.startswith("/"):
            return

        results: list[tuple[bool, list[int], str]] = []  # (exact_prefix, indices, word)

        words, meta = self._completion_words()

        for word in words:
            matched, indices = _pawn_fuzzy_match(text, word)
            if not matched:
                continue
            # Exact prefixes are ranked first.
            exact = word.startswith(text)
            results.append((exact, indices, word))

        # Exact prefixes, then fuzzy matches, with lexical order inside each group.
        results.sort(key=lambda t: (not t[0], t[2]))

        for _, indices, word in results:
            # Build highlighted display fragments for matched characters.
            index_set = set(indices)
            display: StyleAndTextTuples = [
                (
                    "class:completion-menu.completion.character-match" if i in index_set else "",
                    ch,
                )
                for i, ch in enumerate(word)
            ]

            yield Completion(
                word,
                start_position=-len(text),   # replace the whole slash-command line
                display=display,
                display_meta=meta.get(word, ""),
            )


# ════════════════════════════════════════════════════════
# First-run wizard.
# ════════════════════════════════════════════════════════

def _has_any_api_key() -> bool:
    """Return whether at least one provider API key is present in process env.

    PROVIDERS is merged with custom_providers.json by explicit init_providers()
    during startup, so built-in and custom providers are handled uniformly
    without provider-name special cases.
    """
    return has_any_api_key(PROVIDERS)




def first_run_wizard() -> str | None:
    """
    First-run configuration wizard.
    No preset providers are bundled; guides the user to configure their own
    endpoint using one of the three supported API formats:
      1. OpenAI Chat Completions (/chat/completions)
      2. Anthropic Messages (/messages)
      3. OpenAI Responses (/responses)
    """
    print("\n" + "═" * 56)
    print("  Welcome to PawnLogic. No API provider is configured yet.")
    print("  Configure your own endpoint using one of the 3 mainstream formats.")
    print("═" * 56 + "\n")

    formats = {
        "1": ("openai", "OpenAI Chat Completions (/chat/completions)"),
        "2": ("anthropic", "Anthropic Messages (/messages)"),
        "3": ("responses", "OpenAI Responses (/responses)"),
    }

    print("Step 1: Choose API format")
    print("  1. OpenAI Chat Completions (/chat/completions)")
    print("  2. Anthropic Messages (/messages)")
    print("  3. OpenAI Responses (/responses)")
    print("  0. Skip for now (configure later with /provider add)\n")

    while True:
        selection = input("Enter 1-3, or 0 to skip (default 1): ").strip().lower() or "1"
        if selection in ("0", "q", "quit", "skip"):
            print("  Skipped first-run setup. Use /provider add at any time.\n")
            return None
        if selection in formats:
            break
        print("  Enter 1, 2, 3, or 0 to skip.")

    api_format, format_label = formats[selection]
    print(f"\nStep 2: Enter endpoint details ({format_label})")

    provider_name = ""
    while not provider_name:
        raw_name = input("  Provider name (e.g. myapi): ").strip()
        if raw_name.lower() in ("q", "quit"):
            return None
        provider_name = raw_name.lower().replace(" ", "-")
        if not provider_name:
            print("  Provider name cannot be empty.")

    base_url = ""
    while not base_url:
        base_url = input("  API Base URL (e.g. https://api.example.com/v1): ").strip()
        if base_url.lower() in ("q", "quit"):
            return None
        if not base_url:
            print("  Base URL cannot be empty.")

    model_id = ""
    while not model_id:
        model_id = input("  Model ID (the model name from your endpoint): ").strip()
        if model_id.lower() in ("q", "quit"):
            return None
        if not model_id:
            print("  Model ID cannot be empty.")

    alias = input(f"  Model alias (press Enter to use '{model_id}'): ").strip() or model_id

    api_key = ""
    while not api_key:
        api_key = input("  API Key (required): ").strip()
        if not api_key:
            print("  API key cannot be empty.")

    env_key = f"{provider_name.upper().replace('-', '_').replace(' ', '_')}_API_KEY"

    env_path = _ENV_PATH
    _PAWNLOGIC_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(_PAWNLOGIC_DIR, 0o700)
    except OSError:
        pass
    with open(env_path, "a", encoding="utf-8") as f:
        f.write(f"\n# Generated by the PawnLogic first-run wizard\n{env_key}={api_key}\n")
    os.chmod(env_path, 0o600)

    from core.provider_runtime import save_provider_with_rollback
    ok, save_err = save_provider_with_rollback(
        name=provider_name,
        prov_cfg={
            "base_url": base_url,
            "api_key_env": env_key,
            "label": provider_name,
            "api_format": api_format,
            "active": True,
        },
        models_cfg={
            alias: {
                "id": model_id,
                "provider": provider_name,
                "desc": f"User configured ({api_format})",
                "color": "\033[37m",
                "vision": False,
            }
        },
    )
    if not ok:
        print(f"\n✗ Failed to save provider config: {save_err}")
        return None

    try:
        from dotenv import load_dotenv
        load_dotenv(env_path, override=True)
    except ImportError:
        os.environ[env_key] = api_key

    print("\n✓ Configuration complete.")
    print(f"  Provider    : {provider_name} [{api_format}]")
    print(f"  Model alias : {alias}")
    print(f"  Automatically switched to /model {alias}\n")
    print("═" * 56 + "\n")
    return alias


def _prompt_startup_resume(session: AgentSession) -> bool:
    """Prompt for recent-session resume during interactive startup."""
    try:
        from core.memory import list_sessions as _list_sessions_startup
        recent_sessions = _list_sessions_startup(5)
        if not recent_sessions:
            return False
        print(c(BOLD, "\n  Recent sessions:"))
        for idx, row in enumerate(recent_sessions):
            name = row["name"] or "(untitled)"
            ts = str(row["updated_at"])[:16] if row["updated_at"] else ""
            msgs = row["msg_count"] if row["msg_count"] else 0
            model = row["model"] if row["model"] else ""
            print(
                c(GRAY, f"  [{idx+1}] ") +
                c(CYAN, name) +
                c(GRAY, f"  {ts}  {msgs} msgs  model={model}")
            )
        print(c(GRAY, "  [Enter] Start a new session"))
        try:
            resume_choice = input(cp(BOLD, "  Resume session [1-5/Enter]: ")).strip()
            if resume_choice.isdigit():
                idx = int(resume_choice) - 1
                if 0 <= idx < len(recent_sessions):
                    result = session_load(session, str(idx + 1))
                    if result.startswith("OK"):
                        print(c(GREEN, f"  ✓ {result}"))
                        set_deferred_history(session.messages)
                        return True
                    print(c(RED, f"  ✗ {result}"))
                else:
                    print(c(YELLOW, "  Selection out of range; starting a new session."))
            # Enter or any other input starts a new session.
        except (EOFError, KeyboardInterrupt):
            return False
    except Exception as exc:
        logger.warning("Startup session resume failed: {!r}", exc)
        if _runtime_state.user_mode:
            print(c(YELLOW, "  Could not load recent sessions; starting a new session."))
    return False


def _ensure_runtime_dir_writable(path: Path) -> None:
    ensure_runtime_dir_writable(path)
    _ensure_runtime_templates(path)


def _run_repl_turn(session: AgentSession, raw: str, *, retry_interrupted: bool) -> None:
    """Run a REPL turn, replacing rather than duplicating an interrupted prompt."""
    with turn_interrupt_handler():
        if retry_interrupted:
            session.retry_interrupted_turn(raw)
        else:
            session.run_turn(raw)


async def _main_impl():
    # Reset the controller holder so a previous ``run()`` cannot leak a
    # stale PersistentTerminalController into the next session.
    _publish_live_terminal_controller(None)
    prompt_toolkit_enabled = _HAS_PROMPT_TOOLKIT
    # CLI argument parsing.
    parser = argparse.ArgumentParser(
        prog="pawn",
        description="PawnLogic — AI Agent Terminal",
        add_help=True,
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        default=False,
        help="Show detailed logs, tool calls, parser diagnostics, and reasoning streams.",
    )
    parser.add_argument(
        "--mode",
        metavar="NAME",
        default=None,
        help=(
            "Start in a mode profile (ctf or pentest; user profiles under "
            "~/.pawnlogic/modes/). Overrides PAWNLOGIC_MODE and the "
            "persisted mode for this run; use /mode <name> to persist."
        ),
    )
    parser.add_argument(
        "--model", "-m",
        metavar="ALIAS",
        default=None,
        help="Start with a specific configured model alias (e.g. --model my-model).",
    )
    parser.add_argument(
        "--eval", "-e",
        metavar="PROMPT",
        help="Run a single prompt and exit (non-interactive).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output results as JSON (use with --eval or query commands).",
    )
    parser.add_argument(
        "--session", "-s",
        metavar="ID",
        help="Resume a specific session by ID (use with --eval).",
    )
    args = parse_cli_arguments(parser)
    set_output_mode(debug_mode=bool(args.debug), quiet_mode=False)

    # Mode profile resolution: --mode > PAWNLOGIC_MODE > persisted > ctf.
    from config.modes import startup_mode

    _mode_profile = startup_mode(
        args.mode,
        json_output=args.json,
        print_error=lambda msg: print(c(RED, f"  \u2717 {msg}")),
    )

    # Output sink stage-2 integration point. Select human or JSON output and
    # register the process-level singleton for dispatch() fallback injection.
    from core.output import HumanSink, JsonSink
    from core.commands._common import set_active_sink
    sink = JsonSink() if args.json else HumanSink()
    set_active_sink(sink)

    _is_test_mode = os.environ.get("PAWNLOGIC_TEST_MODE", "").lower() in ("1", "true", "yes")
    # Only check whether a usable key exists. _has_any_api_key covers built-in
    # and custom providers. Do not require ~/.pawnlogic/.env, because Docker,
    # CI, and Kubernetes commonly inject keys through process env only.
    _first_run_required = not _is_test_mode and not _has_any_api_key()

    if _first_run_required and (args.json or args.eval or args.command == "serve"):
        detail = (
            "No API provider is configured. Run `pawn` interactively to add a "
            "provider (OpenAI Chat Completions, Anthropic Messages, or OpenAI "
            "Responses), or configure ~/.pawnlogic/custom_providers.json and ~/.pawnlogic/.env."
        )
        if args.json:
            sink.print_json({
                "type": "error",
                "stage": "startup",
                "detail": detail,
            })
        else:
            print(c(RED, f"  ✗ {detail}"))
        sys.exit(2)

    try:
        _ensure_runtime_dir_writable(_PAWNLOGIC_DIR)
    except Exception as exc:
        detail = (
            f"Cannot write to runtime directory {_PAWNLOGIC_DIR}: {exc}\n"
            "Check HOME/PAWNLOGIC_HOME, directory permissions, or disk space."
        )
        if args.json:
            sink.print_json({"type": "error", "stage": "startup", "detail": detail})
        else:
            print(c(RED, f"  ✗ {detail}"))
        sys.exit(1)

    # Initialize loguru dual output. Default user mode and --json suppress
    # internal terminal logs; user-actionable failures are printed explicitly.
    # --debug shows INFO-level diagnostics on the terminal.
    setup_logger(
        stderr_level=(
            "INFO"
            if (_runtime_state.debug_mode and not args.json)
            else "CRITICAL"
        ),
        file_level="DEBUG",
    )
    logger.info(
        "PawnLogic {} starting | model={} debug={}",
        config.VERSION,
        args.model or config.DEFAULT_MODEL,
        _runtime_state.debug_mode,
    )

    try:
        init_db()
    except Exception as exc:
        detail = (
            f"Database initialization failed: {exc}\n"
            f"Ensure {_PAWNLOGIC_DIR} is writable, or set PAWNLOGIC_HOME to a writable directory."
        )
        logger.exception("init_db failed")
        if args.json:
            sink.print_json({"type": "error", "stage": "init_db", "detail": detail})
        else:
            print(c(RED, f"  ✗ {detail}"))
        sys.exit(1)

    # Discover and reactivate persisted Extensions after the database is
    # ready, but before MCP tools are attached. Extension failures are
    # isolated so core startup remains usable.
    try:
        _EXTENSION_HOST.start(
            runtime_home=_PAWNLOGIC_DIR,
            tool_registry=extension_tool_registry(),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Extension startup integration failed: {}", exc)
    attach_external_mcp_tools()
    from config.providers import init_providers
    init_providers(force=True)

    # First-run wizard (interactive TTY only; never run a second duplicate wizard).
    first_run_model_alias = None
    if _first_run_required:
        from core.state import state as _st
        _st.is_first_run = True
        try:
            first_run_model_alias = first_run_wizard()
        except (EOFError, KeyboardInterrupt):
            print(c(YELLOW, "\n  First-run setup cancelled. Use /provider add after startup to configure an endpoint.\n"))
        from config.providers import init_providers
        init_providers(force=True)

    # Prompt Toolkit owns a live composer on the main thread.  The readline
    # fallback and --eval deliberately keep the historical synchronous path,
    # and so does `serve`: its wire is serial and must observe the whole
    # turn synchronously (a live worker would publish after unsubscribe).
    live_turns_enabled = (
        prompt_toolkit_enabled
        and not args.eval
        and not args.json
        and args.command != "serve"
    )
    session = AgentSession(live_turns=live_turns_enabled)
    _EXTENSION_HOST.mount(session)
    if first_run_model_alias and first_run_model_alias in MODELS:
        session.model_alias = first_run_model_alias

    # Mode-preferred model alias applies only when the user configured
    # that alias and did not pass --model explicitly.
    if not args.model:
        from config.modes import preferred_configured_alias

        _preferred_alias = preferred_configured_alias(_mode_profile, MODELS)
        if _preferred_alias is not None:
            session.model_alias = _preferred_alias

    # Apply --model startup flag
    if args.model:
        if args.model in MODELS:
            session.model_alias = args.model
        else:
            print(c(YELLOW, f"  ⚠ Unknown --model '{args.model}'; using the default model."))

    # Headless NDJSON protocol server (ADR 0011). Intercepted before the
    # recovery loader so `serve` is never mistaken for a session query.
    if args.command == "serve":
        from pawnlogic.headless import run_serve
        sys.exit(run_serve(session))

    # Explicit restart recovery loads history and leaves the recovered prompt
    # in the editor; it never calls run_turn automatically.  ``--eval`` keeps
    # its existing --session behavior and is handled below.
    _requested_recovery, recovery_result, _recovery_draft = prepare_cli_recovery(
        session,
        latest=bool(args.continue_session),
        query=args.command_arg if args.command else None,
        latest_loader=session_continue,
        query_loader=session_load,
        set_history=set_deferred_history,
    )
    if _requested_recovery and not recovery_result.startswith("OK"):
        print(c(RED, f"  ✗ {recovery_result}"))
        detach_external_mcp_tools()
        sys.exit(2)

    # --eval / --session single-shot mode. Intercept before decorative output so
    # JSON mode remains clean.
    if args.eval:
        await _run_eval_mode(session, args, sink)
        return


    # Startup tool availability check. CTF tools are shown only when at least
    # one exists, so regular users do not read optional tooling as a failure.
    CORE_TOOLS = ["gcc","g++","gdb","node","pandoc"]
    CTF_TOOLS = ["ROPgadget","checksec","objdump"]
    tool_tags = [c(GREEN, t) if shutil.which(t) else c(GRAY, f"{t}?") for t in CORE_TOOLS]
    ctf_tags = [c(GREEN, t) if shutil.which(t) else c(GRAY, f"{t}?") for t in CTF_TOOLS]
    if any(shutil.which(t) for t in CTF_TOOLS):
        tool_tags.append(c(GRAY, "ctf:") + " " + "  ".join(ctf_tags))

    proxy_line = (c(GREEN, f"  proxy : {PROXY_STATUS}") if PROXY_STATUS
                  else c(GRAY, "  proxy : not set"))

    key_ok, key_env = validate_api_key(session.model_alias)
    key_line = (c(GREEN,  f"  key   : {key_env} ✓")
                if key_ok else c(RED, f"  key   : {key_env} not configured  <- configure with /provider add"))

    state_exists = (Path(session.cwd) / STATE_FILENAME).exists()
    state_line   = (c(GREEN, f"  state : {STATE_FILENAME} detected; goal injected ✓")
                    if state_exists else
                    c(GRAY,  f"  state : no {STATE_FILENAME} (create with /init_project)"))

    vision_models = list_vision_models()
    vision_line   = c(
        GREEN if any(validate_api_key(m)[0] for m in vision_models) else GRAY,
        f"  vision: {', '.join(vision_models)}"
        + (" ✓" if any(validate_api_key(m)[0] for m in vision_models) else "  (key required)")
    )

    if _runtime_state.debug_mode:
        print(f"""
{c(BOLD+CYAN,"╔══════════════════════════════════════════════════════╗")}
{c(BOLD+CYAN,"║")}  {c(BOLD,f"PawnLogic {VERSION}")}  {c(GRAY,"· Plan · Vision · GSD · SQLite")}   {c(BOLD+CYAN,"║")}
{c(BOLD+CYAN,"║")}  {c(GRAY,"Multimodal · Spec-driven · Atomic commits · State.md · RAG")}  {c(BOLD+CYAN,"║")}
{c(BOLD+CYAN,"╚══════════════════════════════════════════════════════╝")}
  model : {c(MODELS[session.model_alias]['color'],session.model_alias)}  {c(GRAY,MODELS[session.model_alias]['desc'])}
  cwd   : {c(GRAY,session.cwd)}
  effort: {c(YELLOW,"[" + str(DYNAMIC_CONFIG.get('effort_level','medium')) + "]")}  tokens={DYNAMIC_CONFIG['max_tokens']}  ctx={resolve_context_budget(DYNAMIC_CONFIG)[0]//1000}k tokens  iter={DYNAMIC_CONFIG['max_iter']}
  tools : {"  ".join(tool_tags)}
  DB    : {c(GRAY,str(DB_PATH))}
{key_line}
{vision_line}
{state_line}
{proxy_line}
  {c(YELLOW,'/help')} commands  {c(GREEN,'/low')} {c(YELLOW,'/mid')} {c(MAGENTA,'/deep')} {c(RED,'/max')} {c(BOLD+CYAN,'/ultra')}  {c(CYAN,'/save /load')}  {c(MAGENTA,'/memorize')}  {c(YELLOW,'/init_project')}
""")
    else:
        key_sym = "✓" if key_ok else "✗"
        prx_sym = f" proxy={PROXY_STATUS}" if PROXY_STATUS else ""
        print(c(GRAY, f"PawnLogic {VERSION}  model={session.model_alias}  key{key_sym}{prx_sym}  /help  /mode debug"))

    # ════════════════════════════════════════════════════════
    # Startup session resume prompt.
    # ════════════════════════════════════════════════════════
    _startup_resume_done = (
        True if _requested_recovery else _prompt_startup_resume(session)
    )

    # ════════════════════════════════════════════════════════
    # P2: CLI UX — FuzzyCompleter + WordCompleter + Bottom Toolbar
    # ════════════════════════════════════════════════════════

    # Flat command list with gray descriptions on the right.
    _all_cmd_words = _builtin_command_completion_words()

    from config.tiers import effort_alias_hint

    _cmd_meta = {
        "/mode":          "Show/switch mode profile (/mode ctf|pentest|list, /mode debug|user)",
        "/model":         "Switch AI model (/model <alias>)",
        "/permission":    "Show or set shell permission mode (strict|ctf|auto)",
        "/clear":         "Clear context while keeping pinned messages",
        "/context":       "Show context size and token estimate",
        "/pin":           "Pin recent messages (/pin msg 5 by index)",
        "/unpin":         "Clear all pinned messages",
        "/undo":          "Undo recent turns (default 1)",
        "/abort":         "Interrupt active Turn and clear all queued input",
        "/compact":       "Compact context with a lightweight summary",
        "/think":         "Single-turn reasoning mode (/think <prompt>)",
        "/ping":          "Keepalive request to refresh cache TTL",
        "/cd":            "Change working directory",
        "/file":          "Load a file into context",
        "/history":       "Show indexed message history",
        "/setkey":        "Run API key setup wizard again",
        "/keys":          "Show provider key status",
        "/save":          "Save current session to SQLite",
        "/load":          "Load a saved session",
        "/resume":        "Resume a recent session interactively or with /resume n",
        "/sessions":      "List saved sessions",
        "/del":           "Delete a session",
        "/memorize":      "Summarize conversation and save to knowledge base",
        "/knowledge":     "Search or list knowledge entries",
        "/forget":        "Delete a knowledge entry",
        "/init_project":  "Initialize .pawn_state.md project state",
        "/state":         "Show current project .pawn_state.md",
        "/effort":        "Reasoning effort; no arg opens a selector",
        "/low":           effort_alias_hint("low"),
        "/mid":           effort_alias_hint("medium") + " <- default",
        "/deep":          effort_alias_hint("high"),
        "/max":           effort_alias_hint("xhigh"),
        "/ultra":         effort_alias_hint("max"),
        "/normal":        "Alias for effort medium",
        "/limits":        "Show all runtime limits",
        "/tokens":        "Set max_tokens",
        "/ctx":           "Set context limit",
        "/iter":          "Set max iterations",
        "/toolsize":      "Set tool output truncation size",
        "/fetchsize":     "Set web fetch truncation size",
        "/planguard":     "Open or configure the plan-guard mode selector",
        "/webstatus":     "Jina / Pandoc / Lynx tool status",
        "/browserstatus": "Scrapling browser tool status",
        "/pwnenv":        "CTF/Pwn toolchain integrity check",
        "/stats":         "Token usage for this session",
        "/time":          "Time budget (/time 300 = 5 minutes)",
        "/docker":        "Docker container management (status/images/ps/pull)",
        "/agent":         "Delegated-agent model policy and run guidance",
        "/worker":        "Worker model selection",
        "/failures":      "View or clear failure records",
        "/memo":          "Manually archive a skill to GSA",
        "/skills":        "Skill pack management TUI (toggle/sync/rescan)",
        "/ctf":           "Track CTF metadata and export writeup drafts",
        "/chat":          "Session browser (list/view/find/tag/link)",
        "/extension":     "Manage installed Extensions",
        "/workspace":     "Workspace maintenance tools (status/cleanup)",
        "/help":          "Show help",
        "/exit":          "Exit PawnLogic",
    }

    # Merge top-level commands and subcommands. Model aliases are read live from
    # active providers with configured keys.
    _all_words = list(_all_cmd_words)
    _all_meta  = dict(_cmd_meta)
    # Common subcommands.
    for _sub in ("list", "view", "export", "find", "tag", "untag",
                 "bytag", "link", "unlink", "related"):
        _w = f"/chat {_sub}"
        _all_words.append(_w)
        _all_meta[_w] = f"Session {_sub}"
    for _sub in ("clear", "list"):
        _w = f"/failures {_sub}"
        _all_words.append(_w)
        _all_meta[_w] = f"Failure records {_sub}"
    _all_words.extend(["/agent policy show",
                       "/agent policy model allow", "/agent policy model deny",
                       "/agent policy default", "/agent policy max-cost",
                       "/agent policy max-concurrency", "/agent run",
                       "/worker auto", "/skills view", "/skills path", "/skills install",
                       "/ctf init", "/ctf status", "/ctf artifact", "/ctf remote",
                       "/ctf flag", "/ctf solved", "/ctf confirm", "/ctf writeup",
                       "/workspace status", "/workspace cleanup",
                       "/workspace cleanup plan", "/workspace cleanup execute",
                       "/workspace cleanup restore"])
    _all_meta["/agent policy show"] = "Show delegated-agent model policy"
    _all_meta["/agent policy model allow"] = "Allow a visible worker model"
    _all_meta["/agent policy model deny"] = "Deny a visible worker model"
    _all_meta["/agent policy default"] = "Set default delegated-agent routing"
    _all_meta["/agent policy max-cost"] = "Set delegated-agent cost ceiling"
    _all_meta["/agent policy max-concurrency"] = "Set concurrency policy ceiling"
    _all_meta["/agent run"] = "Prepare a delegated-agent request"
    _all_meta["/worker auto"] = "Restore automatic worker routing"
    _all_meta["/skills view"] = "Show full skill file"
    _all_meta["/skills path"] = "Show skill file path"
    _all_meta["/skills install"] = "Install a skill pack from a remote git repository"
    _all_meta["/ctf init"] = "Initialize CTF workspace metadata"
    _all_meta["/ctf status"] = "Show CTF workspace metadata"
    _all_meta["/ctf artifact"] = "Record a CTF artifact"
    _all_meta["/ctf remote"] = "Record a CTF remote target"
    _all_meta["/ctf flag"] = "Record a CTF flag candidate"
    _all_meta["/ctf solved"] = "Mark a confirmed CTF flag as solved"
    _all_meta["/ctf confirm"] = "Alias for /ctf solved"
    _all_meta["/ctf writeup"] = "Export a CTF writeup draft"
    _all_meta["/workspace status"]            = "Show workspace overview"
    _all_meta["/workspace cleanup"]           = "Generate a cleanup plan"
    _all_meta["/workspace cleanup plan"]      = "Phase 0+1: backup and scan, then output a plan"
    _all_meta["/workspace cleanup execute"]   = "Phase 2+3: archive by plan and sync DB"
    _all_meta["/workspace cleanup restore"]   = "Restore workspace from the latest tar backup"
    # Docker subcommands.
    for _sub, _desc in [
        ("status", "Show Docker connection status"),
        ("images", "List local Docker images"),
        ("ps",     "Show currently running sandbox containers"),
        ("pull",   "Pull preset Pwn/environment images from the registry"),
        ("clean",  "Clean stopped containers and dangling images"),
    ]:
        _w = f"/docker {_sub}"
        _all_words.append(_w)
        _all_meta[_w] = _desc

    for _sub, _desc in [
        ("list", "List installed Extensions"),
        ("status", "Show Extension status"),
        ("enable", "Enable an Extension"),
        ("disable", "Disable an Extension"),
    ]:
        _w = f"/extension {_sub}"
        _all_words.append(_w)
        _all_meta[_w] = _desc
    # Mode profile subcommands (user profiles complete dynamically).
    for _sub, _desc in [
        ("ctf",    "Switch to the ctf mode profile"),
        ("pentest", "Switch to the pentest mode profile"),
        ("list",   "List mode profiles"),
        ("debug",  "Enable debug output"),
        ("user",   "Enable user-friendly output"),
    ]:
        _w = f"/mode {_sub}"
        _all_words.append(_w)
        _all_meta[_w] = _desc
    # Provider subcommands.
    for _sub, _desc in [
        ("list",   "List all provider status"),
        ("add",    "Register a custom provider interactively, or add <alias> <url> <KEY> [format] [auth] "
                  "(format: openai|anthropic|responses; auth: auto|bearer|x_api_key|both)"),
        ("fetch",  "Fetch usable models and register selections"),
        ("update", "Re-fetch and update registered provider models"),
        ("activate", "Show this provider's selected models"),
        ("deactivate", "Hide this provider's models"),
        ("remove", "Delete a custom provider"),
        ("test",   "Test provider connectivity"),
        ("effort", "Send reasoning_effort for a custom provider's models (on|off)"),
        ("plan",   "Ask a custom provider's models for a <plan> before tool calls (on|off)"),
    ]:
        _w = f"/provider {_sub}"
        _all_words.append(_w)
        _all_meta[_w] = _desc

    # readline history file path and last-submitted prompt cache.
    _history_path = str(_PAWNLOGIC_DIR / ".input_history")
    _last_input_path = _PAWNLOGIC_DIR / ".last_input"

    _live_terminal = None
    _live_terminal_died = False
    _live_terminal_controller = None
    if prompt_toolkit_enabled:
        # Use PawnCompleter directly. It has built-in fuzzy matching.
        _pawn_completer = PawnCompleter(
            _all_words,
            meta_dict=_all_meta,
            dynamic_command_provider=_builtin_command_completion_words,
            dynamic_model_provider=_visible_models,
            dynamic_extension_provider=_EXTENSION_HOST.completion_items,
            dynamic_mode_provider=_mode_completion_items,
        )

        try:
            _pt_history = FileHistory(_history_path)
        except Exception:
            from prompt_toolkit.history import InMemoryHistory
            _pt_history = InMemoryHistory()

        # Bottom toolbar: model / tier / directory / token count / context percent.
        _bottom_toolbar = build_bottom_toolbar(session, DYNAMIC_CONFIG, HTML)

        _pawn_style = build_live_style(_PTStyle)

        # Intercept editing and submit keys at the live-composer seam.
        from prompt_toolkit.key_binding import KeyBindings

        def _on_live_interrupt_settled() -> None:
            """Show the recovered prompt as an editable replacement draft."""
            prefill_settled_recovery(session, _live_terminal, _submission_state)

        async def _on_live_idle_interrupt() -> None:
            """Run the double-press exit confirm for an idle Ctrl+C.

            The live path used to exit the Application with
            ``exception=KeyboardInterrupt()``.  That ``BaseException``
            unwound through ``asyncio.run`` and skipped the teardown at
            the bottom of this function, so the non-daemon Turn worker
            was never released and the interpreter blocked forever in
            ``threading._shutdown()`` with SIGINT already ignored —
            the reported "cannot exit, ^C does nothing" hang.  Closing
            the terminal instead lets the loop reach that teardown
            through its normal path.
            """
            if _signal_state.interrupt_requests_exit():
                if _live_terminal is not None:
                    _live_terminal.close()
                return
            await _terminal_notice(
                "\n  [confirm] Press Ctrl+C again within 5s to exit."
                " Current input is unchanged."
            )

        _kb, _submission_state = build_prompt_toolkit_bindings(
            KeyBindings,
            session=session,
            read_text_cache=_read_text_cache,
            restore_last_input_buffer=_restore_last_input_buffer,
            last_input_path=_last_input_path,
            on_interrupt_settled=_on_live_interrupt_settled,
            on_idle_interrupt=_on_live_idle_interrupt,
        )

        # ──────────────────────────────────────────────────────────

        from pawnlogic.live_terminal import LiveTerminalApp, PersistentTerminalController

        def _build_live_status_text() -> str:
            """Delegate to the terminal's status state machine; "" when absent."""
            try:
                return _live_terminal._build_status()  # type: ignore[union-attr]
            except Exception:
                return ""

        _live_terminal = LiveTerminalApp(
            initial_text=_recovery_draft, completer=_pawn_completer,
            key_bindings=_kb, submission_kind=_submission_state.consume,
            auto_suggest=AutoSuggestFromHistory(), history=_pt_history,
            toolbar=_bottom_toolbar,
            queue_preview=build_queue_preview(session),
            live_status=_build_live_status_text,
            style=_pawn_style,
            output=_create_live_output(sys.stdout),
        )
        # The status line reads scheduler state through ``self._session``;
        # attaching the session after construction keeps the live terminal
        # decoupled from the session lifecycle (tests can render without one).
        _live_terminal.set_session(session)
        _live_terminal_controller = PersistentTerminalController(
            _live_terminal, session, set_active_sink, sink
        )
        _publish_live_terminal_controller(_live_terminal_controller)

        if _runtime_state.debug_mode:
            print(c(GRAY, "  🐚 Tab completion enabled (advanced mode)"))
            if _HAS_RICH:
                print(c(GRAY, "  📝 Markdown rendering and code highlighting enabled"))
            elif _RICH_IMPORT_ERROR:
                print(c(YELLOW, f"  ⚠ rich failed to load: {_RICH_IMPORT_ERROR}"))
    else:
        # readline fallback mode.
        print(c(
            GRAY,
            "  [info] Live turn input requires Prompt Toolkit; readline mode remains serial.",
        ))
        _ALL_COMMANDS = sorted(_all_words)

        def _completer_rl(text: str, state: int):
            line = readline.get_line_buffer()
            if line.startswith("/"):
                matches = _matching_command_words(
                    line, _readline_command_candidates(_ALL_COMMANDS)
                )
            else:
                import glob
                matches = glob.glob(text + "*") if text else glob.glob("*")
                matches = [os.path.expanduser(m) + ("/" if os.path.isdir(m) else "") for m in matches]
            return matches[state] if state < len(matches) else None

        if readline is not None:
            readline.set_completer(_completer_rl)
            readline.set_completer_delims(" \t")
            readline.parse_and_bind("tab: complete")
            try:
                readline.read_history_file(_history_path)
            except FileNotFoundError:
                pass
            import atexit
            atexit.register(lambda: _safe_write_history(_history_path))

        if _runtime_state.debug_mode:
            print(c(GRAY, "  🐚 Tab completion enabled (basic mode)"))
            if _PT_IMPORT_ERROR:
                print(c(YELLOW, f"  ⚠ prompt_toolkit failed to load: {_PT_IMPORT_ERROR}"))
                print(c(YELLOW, f"     Python: {sys.executable}"))
                print(c(YELLOW, "     Fix: run pip install prompt_toolkit rich inside the venv"))
                print(c(YELLOW, "     Or reinstall with: pip install -e ."))

    # Main loop.
    _re_edit_default = _recovery_draft  # recovered work starts as an editable draft
    _signal_state = ReplSignalState()

    def _restore_last_input_on_sigtstp(_signum, _frame):
        _signal_state.request_last_input_restore()

    _previous_sigtstp = None
    try:
        _previous_sigtstp = signal.getsignal(signal.SIGTSTP)
        signal.signal(signal.SIGTSTP, _restore_last_input_on_sigtstp)
    except Exception:
        _previous_sigtstp = None

    _restore_live_sigint = None
    if live_turns_enabled:
        _settled_callback = _on_live_interrupt_settled if _live_terminal is not None else None
        _idle_callback = _on_live_idle_interrupt if _live_terminal is not None else None
        _restore_live_sigint = install_live_interrupt_handler(
            session,
            on_interrupt_settled=_settled_callback,
            on_idle_interrupt=_idle_callback,
        )

    try:
        if _live_terminal_controller is not None:
            await _live_terminal_controller.start()
            sink = _live_terminal.sink
            # The terminal's event loop only exists after start(); publish it
            # so tool threads can marshal confirmation modals onto it.
            try:
                from core.operation_policy import register_confirmation_loop

                register_confirmation_loop(_live_terminal_controller.terminal._loop)
            except Exception:
                pass

        while True:
            try:
                if (pending_recall := getattr(session, "_pending_recall_draft", "")):
                    _re_edit_default = pending_recall
                    session._pending_recall_draft = ""
                    session._recall_prefill = True
                if _signal_state.consume_last_input_restore():
                    _cached_input = _read_text_cache(_last_input_path)
                    if _cached_input:
                        _re_edit_default = _cached_input

                # ════════════════════════════════════════════════════════
                # Invisible-history fix: pre-render before any prompt_toolkit API:
                #   [1] _display_session_history prints ANSI output and flushes.
                #   [2] sys.stdout.flush() forces the physical write.
                #   [3] print("\n") reserves a blank line so prompt_async takes over
                #       below history content instead of repainting over it.
                # ════════════════════════════════════════════════════════
                if (_hist_msgs := take_deferred_history()) is not None:
                    logger.debug("pre-render history: {} msgs", len(_hist_msgs))
                    _display_session_history(_hist_msgs, show_recent=len(_hist_msgs))
                    print("─" * 20 + " history context above " + "─" * 20)
                    sys.stdout.flush()
                    print("\n")  # reserve one physical line

                if _live_terminal is not None:
                    if _re_edit_default:
                        _live_terminal.set_default(_re_edit_default)
                    accepted = await _live_terminal.next_submission()
                    if accepted is None:
                        # Distinguish "the user asked to quit" from "the live
                        # Application died".  The second case used to be a
                        # silent stall the user could only escape by force-quit.
                        # Remember it here and report after the output proxy is
                        # restored below: printing now would write into the dead
                        # terminal's sink and never reach the user.
                        _live_terminal_died = _live_terminal.failed
                        break
                    raw = accepted.text.strip()
                    submitted_kind = accepted.kind
                    accepted_recovery = bool(getattr(accepted, "recovery", False))
                    if _submission_state is not None:
                        _submission_state.consume_recovery_draft()
                else:
                    _label = _re_edit_default if _re_edit_default else ""
                    raw = input(cp(BOLD+GREEN, "▶ ") + cp(BOLD, "You > ") + rl_wrap(_label)).strip()
                    submitted_kind = None
                    accepted_recovery = False

                _interrupted_default = _re_edit_default
                _retry_interrupted = accepted_recovery or (
                    bool(_interrupted_default) and not bool(
                    getattr(session, "_recall_prefill", False)
                    )
                )
                if not raw and _retry_interrupted:
                    # readline cannot place a default value in the editable buffer;
                    # Enter therefore means retry the preserved prompt.
                    raw = _interrupted_default

                _re_edit_default = ""    # clear after consuming it
                session._recall_prefill = False
                _signal_state.submitted()
                if not raw:
                    continue
                _is_recovery_control = (
                    _retry_interrupted
                    and _is_interrupted_recovery_control(raw)
                )
                if raw.startswith("/") and (
                    not _retry_interrupted or _is_recovery_control
                ):
                    try:
                        result = await dispatch_live_slash(
                            raw,
                            session,
                            live_enabled=live_turns_enabled,
                            terminal_controller=_live_terminal_controller,
                            command_words=_builtin_command_completion_words,
                            matching_words=_matching_command_words,
                            dispatcher=handle_slash,
                            terminal_notice=_terminal_notice,
                            sink=sink,
                            exit_sentinel=_EXIT_SENTINEL,
                        )
                    except TurnInterrupted:
                        _re_edit_default = _restore_interrupted_repl_input(session, raw)
                        _signal_state.submitted()
                        continue
                    if result is _EXIT_SENTINEL:
                        break
                    continue
                _write_text_cache(_last_input_path, raw)
                try:
                    dispatch_live_input(
                        session,
                        raw,
                        live_enabled=live_turns_enabled,
                        retry_interrupted=_retry_interrupted,
                        kind=submitted_kind,
                        serial_runner=_run_repl_turn,
                    )
                except TurnInterrupted:
                    _re_edit_default = _restore_interrupted_repl_input(session, raw)
                    _signal_state.submitted()
                except SchedulerError as _submission_exc:
                    await _terminal_notice(f"\n  ⚠ Input was not queued: {_submission_exc}")
                finally:
                    if _live_terminal is not None:
                        _live_terminal.refresh()

            except KeyboardInterrupt:
                # Idle input state: Ctrl+C only arms the double-press exit flow.
                # Turn rollback is handled exclusively by the in-flight
                # TurnInterrupted branch around session.run_turn().
                if _signal_state.interrupt_requests_exit():
                    break
                await _terminal_notice("\n  [confirm] Press Ctrl+C again within 5s to exit. Current input is unchanged.")
                continue
            except EOFError:
                # Ctrl+D exits immediately.
                break
            except Exception as _loop_exc:
                logger.error("Main loop error: {!r}", _loop_exc)
                print(c(RED, f"  ✗ Internal error; details were written to logs: {config.LOG_DIR}"))
                continue

    finally:
        # Graceful teardown, and a ``finally`` on purpose.  The only
        # thing that releases the non-daemon Turn worker is
        # ``session.shutdown()`` here, so a BaseException that unwound
        # through ``asyncio.run`` -- which is what an idle Ctrl+C used to
        # do -- used to skip this block entirely.  The interpreter then
        # blocked forever in ``threading._shutdown()``, and because the
        # live observer disarms SIGINT the moment the Application dies,
        # Ctrl+C could not break that hang either: only SIGKILL could.
        try:
            session.shutdown()
        except Exception as _shutdown_exc:  # noqa: BLE001
            logger.warning("Session scheduler shutdown failed: {!r}", _shutdown_exc)
        if _restore_live_sigint is not None:
            _restore_live_sigint()
        if _live_terminal_controller is not None:
            await _live_terminal_controller.close()
            _publish_live_terminal_controller(None)
            if _live_terminal_died:
                logger.error(
                    "Live terminal application ended unexpectedly; "
                    "left the interactive loop"
                )
            print(c(CYAN, "\n  Goodbye! 👋"))
        pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if _previous_sigtstp is not None:
            try:
                signal.signal(signal.SIGTSTP, _previous_sigtstp)
            except Exception:
                pass


async def main():
    """Run the CLI and always release Extension resources on exit."""
    try:
        return await _main_impl()
    finally:
        _EXTENSION_HOST.shutdown()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print(c(CYAN, "\n\n  Goodbye! 👋"))
    except SystemExit:
        raise
    finally:
        detach_external_mcp_tools()


def run():
    """Synchronous entry point for the `pawn` CLI command (pip install)."""
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print(c(CYAN, "\n\n  Goodbye! 👋"))
    except SystemExit:
        raise
    finally:
        detach_external_mcp_tools()
