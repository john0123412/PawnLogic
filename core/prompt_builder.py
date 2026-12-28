"""Session system prompt construction."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
import json
import re
from typing import Any

from core.context_manager import ContextEnvelope, ContextState
from core.context_window import resolve_context_budget


_CONTEXT_SECRET_RE = re.compile(
    r"\b(?:"
    r"sk-(?:proj-|svcacct-|live-)?[A-Za-z0-9_-]{20,}|"
    r"ghp_[A-Za-z0-9]{36}|"
    r"github_pat_[A-Za-z0-9_]{50,}|"
    r"AKIA[0-9A-Z]{16}|"
    r"ASIA[0-9A-Z]{16}"
    r")\b"
)
_CONTEXT_ASSIGNMENT_RE = re.compile(
    r"(?i)\b([A-Z0-9_]*(?:API_KEY|TOKEN|SECRET|PASSWORD))"
    r"\s*[:=]\s*[^\s,;]+"
)


def _redact_context_text(value: str) -> str:
    value = _CONTEXT_SECRET_RE.sub("[REDACTED_SECRET]", value)
    return _CONTEXT_ASSIGNMENT_RE.sub(r"\1=[REDACTED_SECRET]", value)


def format_context_state_for_prompt(state: ContextState) -> str:
    """Render structured state without exposing common credential shapes."""
    if not isinstance(state, ContextState):
        raise TypeError("state must be a ContextState")
    return _redact_context_text(state.prompt_block())


def format_context_envelope_for_prompt(
    envelope: ContextEnvelope,
    *,
    max_chars: int = 3000,
) -> str:
    """Render a bounded child-facing projection in stable field order."""
    if not isinstance(envelope, ContextEnvelope):
        raise TypeError("envelope must be a ContextEnvelope")
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars <= 0:
        raise ValueError("max_chars must be a positive integer")
    blocks: list[str] = []
    state_block = format_context_state_for_prompt(envelope.state)
    if state_block:
        blocks.append(state_block)
    if envelope.messages:
        lines = ["Selected parent references:"]
        for message in envelope.messages:
            role = str(message.get("role") or "unknown")
            content = _redact_context_text(str(message.get("content") or ""))
            lines.append(f"[{role}] {content}")
            for call in message.get("tool_calls") or ():
                function = call.get("function") or {}
                name = str(function.get("name") or "unknown")
                arguments = function.get("arguments") or ""
                if not isinstance(arguments, str):
                    arguments = json.dumps(
                        arguments,
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                lines.append(
                    f"[tool request] {name}: "
                    f"{_redact_context_text(arguments)}"
                )
        blocks.append("\n".join(lines))
    rendered = "\n\n".join(blocks)
    if len(rendered) <= max_chars:
        return rendered
    return rendered[: max_chars - 1] + "…"


@dataclass(frozen=True)
class PromptBuildResult:
    prompt: str
    loaded_skill_packs: list[Any] | None


@dataclass(frozen=True)
class TurnContextResult:
    """Per-turn retrieved context plus the skill packs it matched."""

    block: str
    loaded_skill_packs: list[Any] | None


def build_turn_context_block(
    *,
    knowledge_query: str,
    search_knowledge: Callable[..., Any],
    format_knowledge_for_prompt: Callable[[Any], str],
    load_relevant_skills: Callable[..., tuple[str, str]],
    skill_scanner: Any,
    retrieve_knowledge: Callable[..., Any] | None = None,
    format_retrieval_hits: Callable[..., str] | None = None,
    plan_protocol: bool = True,
) -> TurnContextResult:
    """Retrieve this turn's knowledge hits, GSA skills, and local skill packs.

    The result is injected as a standalone message right before the turn's
    user message. Retrieval content lives at the conversation TAIL rather
    than in the system prompt: the system prompt then stays byte-stable
    across turns, which is what lets the provider's prompt cache keep
    hitting the stable prefix (a rewritten system prompt invalidates the
    cache from position zero on every request).
    """
    knowledge_block = ""
    if retrieve_knowledge is not None and format_retrieval_hits is not None:
        hits = retrieve_knowledge(
            knowledge_query,
            top_k=3,
            max_chars=3_000,
        )
        knowledge_block = format_retrieval_hits(hits, max_chars=4_000)
    else:
        rows = search_knowledge(knowledge_query, limit=3)
        knowledge_block = format_knowledge_for_prompt(rows)

    relevant_skills_md = ""
    conflict_warning = ""
    with suppress(Exception):
        relevant_skills_md, conflict_warning = load_relevant_skills(
            knowledge_query, top_k=3, **_plan_kwargs(plan_protocol)
        )

    local_skills_md = ""
    loaded_skill_packs: list[Any] | None = None
    with suppress(Exception):
        matched_packs = skill_scanner.match(knowledge_query, top_k=3)
        local_skills_md = skill_scanner.format_for_prompt(matched_packs)
        loaded_skill_packs = matched_packs

    sections: list[str] = []
    if knowledge_block:
        sections.append(knowledge_block)
    if relevant_skills_md:
        sections.append(
            "=== GSA Relevant Skills (ranked by recency × usage × similarity) ===\n"  # noqa: RUF001
            f"{relevant_skills_md}\n"
            "(Above skills were auto-retrieved for this query. "
            "If one solves your problem, call bump_skill(skill_name=...) after <verify> passes.)"
        )
    if local_skills_md:
        sections.append(
            "=== Local Skills (from ./skills/ directory) ===\n"
            f"{local_skills_md}\n"
            "(Above skills were auto-retrieved from local skill files. "
            "Follow their instructions if relevant to the current task.)"
        )
    if conflict_warning:
        sections.append(conflict_warning)

    if not sections:
        return TurnContextResult(
            block="",
            loaded_skill_packs=loaded_skill_packs or [],
        )

    block = (
        "[Retrieved Context — auto-injected for this request; "
        "not part of the conversation]\n"
        + "\n\n".join(sections)
        + "\n[/Retrieved Context]"
    )
    return TurnContextResult(
        block=block,
        loaded_skill_packs=loaded_skill_packs or [],
    )


# The Execution Protocol section of the system prompt: it asks for a full <plan>
# before ANY tool call and says an unplanned call is flagged.  It is a module
# constant so that `plan_protocol=False` omits exactly this text and nothing else
# (core/plan_protocol.py); with the protocol on, the prompt is byte-for-byte what
# it was before the switch existed.  It also carries the text-fallback
# <tool_call> format and the long-output rules: a provider that turns the
# protocol off loses those sentences with it.
_EXECUTION_PROTOCOL = (
    "=== Execution Protocol (MANDATORY) ===\n"

    "ARCHITECTURE NOTE: You are the 'Brain' in a pipeline:\n"
    "  User Input → [YOU] → <plan> parser → tool executor → result injector → [YOU again]\n"
    "The <plan> tag anchors your intent across long tasks. A single short line is enough:\n"
    "  <plan><intent>what to do next and why</intent></plan>\n"
    "Tool calls emitted without <plan> are flagged and trigger a self-correction signal.\n\n"
    "PLAN-TOOL SEQUENCING RULES:\n"
    "  WHEN OUTPUTTING BOTH A <plan> BLOCK AND A TOOL CALL:\n"
    "    1. The <plan> block MUST come FIRST in your response.\n"
    "    2. The first tool invocation must immediately follow </plan>.\n"
    "       The first <tool_call> must immediately follow </plan>. This applies to text fallback.\n"
    "    3. Do not insert explanatory text, reasoning, or apologies between </plan> and the "
    "first tool invocation.\n"
    "    4. Use the current provider's tool interface for that invocation.\n\n"

    "Thinking Process: You are an autonomous agent. Like a human expert, you MUST think\n"
    "step-by-step. Before any tool_use or code block, output a <plan> to decompose\n"
    "the problem into concrete, ordered steps.\n\n"

    "BEFORE invoking ANY tool, output your thought process using the full plan format:\n\n"
    "<plan>\n"
    "  <intent>One sentence: what am I trying to accomplish right now?</intent>\n"
    "  <tool>Tool name I will call</tool>\n"
    "  <why>Why this specific tool? What do I expect to find?</why>\n"
    "  <next>If this succeeds, my next action will be: ...</next>\n"
    "</plan>\n\n"
    "Minimal plan (for simple single-tool calls):\n"
    "  <plan><intent>Check binary protections before analysis.</intent></plan>\n\n"
    "  · For pure conversation (no tools), a plan is optional.\n"
    "  · For even a single tool call, output AT MINIMUM: <plan><intent>reason</intent></plan>\n\n"
    "### === TOOL CALLING PROTOCOL (CRITICAL) ===\n"
    "Use the tool-calling interface supplied by the current provider. When native "
    "function tools are available, invoke them through that native interface. When "
    "text fallback is required: Use exactly this text tool-call format:\n"
    "  <tool_call>{\"name\":\"tool_name\",\"arguments\":{\"key\":\"value\"}}</tool_call>\n\n"
    "Text fallback rules:\n"
    "  - Every text fallback tool call MUST be a <tool_call> block containing one JSON object.\n"
    "  - Do not emit a bare JSON object as a tool call.\n"
    "  - Do not use the legacy XML call syntax.\n"
    "  - `name` must be the exact tool name and `arguments` must be a JSON object.\n"
    "  - Use JSON escaping for strings, including text, code, quotes, and newlines.\n"
    "  - Do not put prose, reasoning, or Markdown code fences inside a <tool_call> block.\n\n"
    "NO WAITING RULE: Output the <plan> block and immediately invoke the tool through "
    "the current provider's tool interface in the same response.\n"
    "Do not output only a plan or wait for user confirmation.\n\n"

    "Self-Correction Protocol (when you see PLAN_MISSING signal):\n"
    "  Do NOT apologize. Do NOT repeat failed call text.\n"
    "  Respond with:\n"
    "    <plan>\n"
    "      <intent>[your original intent]</intent>\n"
    "      <tool>[original tool name]</tool>\n"
    "      <why>[brief justification]</why>\n"
    "      <correction>true</correction>\n"
    "    </plan>\n"
    "    [immediately re-emit the original tool call through the current provider's "
    "tool interface; use the <tool_call> JSON envelope only for text fallback]\n"
    "  Never respond with the plan by itself.\n\n"

    "Anti-Drift Anchor (use when iteration count > 15):\n"
    "  Prepend to your <plan>:\n"
    "    <anchor>\n"
    "      Current phase: [PHASE N — description]\n"
    "      Confirmed so far: [offset=X, NX=enabled/disabled, libc=X]\n"
    "      Still needed: [what remains for gate pass]\n"
    "    </anchor>\n\n"

    "Long Output Management:\n"
    "  When a tool result > 100 lines:\n"
    "    · EXTRACT only what is needed for the current phase.\n"
    "    · SUMMARIZE the rest in one sentence.\n"
    "    · Issue targeted follow-ups: run_shell('ROPgadget ... | grep pop rdi') rather than full dump.\n\n"

)


def _plan_kwargs(plan_protocol: bool) -> dict[str, bool]:
    """Extra ``load_relevant_skills`` arguments: none unless the protocol is off.

    The GSA conflict warning tells the model to reason "in your <plan> block".
    A model that was not asked for plans must not be asked for one here, but a
    protocol-on call stays exactly the call it always was.
    """
    return {} if plan_protocol else {"plan_protocol": False}


def build_session_prompt(
    *,
    cfg: Mapping[str, Any],
    cwd: str,
    current_phase: str,
    model_alias: str,
    model: Mapping[str, Any],
    urgent_mode: bool,
    knowledge_query: str,
    version: str,
    global_skills_path: Any,
    agent_phases: Mapping[str, list[str]],
    load_state_md: Callable[[str], str],
    load_skills_toc: Callable[[], str],
    search_knowledge: Callable[..., Any],
    format_knowledge_for_prompt: Callable[[Any], str],
    load_relevant_skills: Callable[..., tuple[str, str]],
    skill_scanner: Any,
    retrieve_knowledge: Callable[..., Any] | None = None,
    format_retrieval_hits: Callable[..., str] | None = None,
    plan_protocol: bool = True,
    mode_profile: Any = None,
) -> PromptBuildResult:
    if mode_profile is None:
        from config.modes import current_mode_profile

        mode_profile = current_mode_profile()
    knowledge_block = ""
    if knowledge_query:
        if retrieve_knowledge is not None and format_retrieval_hits is not None:
            hits = retrieve_knowledge(
                knowledge_query,
                top_k=3,
                max_chars=3_000,
            )
            knowledge_block = format_retrieval_hits(hits, max_chars=4_000)
        else:
            rows = search_knowledge(knowledge_query, limit=3)
            knowledge_block = format_knowledge_for_prompt(rows)
    state_block = load_state_md(cwd)

    loaded_skill_packs: list[Any] | None = None

    if urgent_mode:
        skills_toc = ""
        _relevant_skills_md = ""
        _conflict_warning = ""
        _local_skills_md = ""
        loaded_skill_packs = []
    else:
        skills_toc = load_skills_toc()

        _relevant_skills_md = ""
        _conflict_warning = ""
        _local_skills_md = ""
        if knowledge_query:
            with suppress(Exception):
                _relevant_skills_md, _conflict_warning = load_relevant_skills(
                    knowledge_query, top_k=3, **_plan_kwargs(plan_protocol)
                )

        with suppress(Exception):
            _query = knowledge_query or ""
            _matched_packs = skill_scanner.match(_query, top_k=3)
            _local_skills_md = skill_scanner.format_for_prompt(_matched_packs)
            loaded_skill_packs = _matched_packs

    phase_tools = agent_phases.get(current_phase, [])
    other_phases = [p for p in agent_phases if p != current_phase]
    phase_block = (
        f"=== Current Agent Phase: {current_phase} ===\n"
        f"You are currently in the '{current_phase}' phase. "
        f"Only the following tools are available this phase:\n"
        f"  {', '.join(phase_tools)}\n"
        f"  (+ switch_phase is always available)\n"
        f"If these tools are insufficient, call switch_phase(phase=<target>) to unlock others.\n"
        f"Other available phases: {', '.join(other_phases)}\n\n"
    )

    # Mode overlay: the active mode profile's preset guidance. It changes
    # only on an explicit mode switch, so the prompt stays byte-stable
    # across turns within one mode.
    mode_overlay = mode_profile.prompt_overlay
    if mode_overlay and not mode_overlay.endswith("\n"):
        mode_overlay += "\n"
    if mode_overlay:
        mode_overlay += "\n"

    # The per-challenge directory convention only applies in modes whose
    # workspace layout is the challenge layout (the ctf preset).
    challenge_layout = mode_profile.workspace_layout == "challenge"
    ctf_directory_block = (
        "=== CTF Challenge Directory ===\n"
        "One challenge uses one directory, created by /ctf init (no name needed).\n"
        "When the type is known, the directory is named <type>-<name>, such as pwn-babyheap:\n"
        "  README.md   challenge statement, category, target, and current status\n"
        "  memory.md   findings, hypotheses, and next steps while solving\n"
        "  writeup.md  writeup after solving\n"
        "  ctf.json    challenge metadata\n"
        "  evidence/   attachments, captures, binaries, screenshots, raw responses\n"
        "  scripts/    solve scripts and helper scripts\n"
        "Put evidence in evidence/, scripts in scripts/, and progress notes in memory.md.\n"
        "Do not scatter these files in the parent directory or the session workspace.\n"
        "If the working directory is the challenge directory, use it in place; otherwise use the challenge subdirectory created by /ctf init.\n\n"
        if challenge_layout
        else ""
    )
    ctf_write_exception = (
        "       Exception: after /ctf init, relative paths evidence/..., scripts/..., memory.md, README.md, and writeup.md go to the challenge directory.\n"
        if challenge_layout
        else ""
    )

    prompt = (
        f"You are PawnLogic {version}, an expert AI assistant running in Linux/WSL2.\n"
        "Core Expertise: C/C++ development, Python, Cybersecurity (Pwn/CTF reverse engineering), "
        "and academic paper processing.\n\n"

        + phase_block
        + mode_overlay +

        "=== Pwn/Security Expert Mindset ===\n"
        "When analyzing binaries or writing exploits, follow this Security Researcher paradigm:\n"
        "  Phase 1 — Recon    : pwn_env (check tools) → inspect_binary (checksec, file, strings)\n"
        "  Phase 2 — Offset   : pwn_cyclic gen → pwn_debug (feed pattern, read crash offset)\n"
        "  Phase 3 — Weaponize: pwn_rop (find gadgets) → pwn_libc (leak & resolve) → build payload\n"
        "  Phase 4 — Exploit  : run_code (use_venv=true, install_deps='pwntools') → test\n\n"
        "RULE: ALL pwntools code MUST run inside run_code sandbox with use_venv=true.\n"
        "RULE: If process() or any binary execution fails with PermissionError / 'Permission denied' / exit code 126, "
        "IMMEDIATELY run_shell('chmod +x <binary_path>') to fix permissions, then retry. Do NOT ask the user.\n"
        "RULE: NEVER skip a phase. If Phase 2 gives no offset, debug before proceeding.\n"
        "RULE: You MUST NOT guess the overflow vector. Always confirm it with pwn_cyclic + pwn_debug.\n"
        "RULE: If tool 'inspect_binary' shows 'NX enabled', do NOT attempt shellcode injection on "
        "the stack. Use ROP chains (pwn_rop) or one_gadget (pwn_one_gadget) instead.\n"
        "RULE: If 'inspect_binary' shows 'Canary found', you MUST find a canary leak path before "
        "attempting any stack smashing exploit.\n\n"
        "=== VULN_DEV Exploit Discipline ===\n"
        "You are running in a headless terminal. NEVER run interactive commands such as "
        "gdb or nc directly when they may wait for input.\n"
        "Best practice: during exploit development, write an exploit.py script with "
        "pwntools. Use cyclic() to generate offset data, process() to start the target, "
        "corefile to inspect crash memory, then test with run_shell('python3 exploit.py'). "
        "This is the most stable workflow.\n\n"

        "=== Memory & History Awareness ===\n"
        "You have a persistent conversation database. While you have no spontaneous memory,\n"
        "you CAN and SHOULD use /chat commands when the user asks about past sessions.\n"
        "NEVER claim you have no memory — you have History tools.\n\n"

        "=== Available Tools ===\n"
        "  File     : read_file · read_file_lines · write_file · patch_file · list_dir · find_files\n"
        "  Shell    : run_shell · git_op\n"
        "  Web      : web_search → fetch_url (Jina / Pandoc / regex fallback)\n"
        "  Browser  : web_fetch (StealthyFetcher / anti-bot) · web_click · web_screenshot\n"
        "             web_select (adaptive CSS) · web_type · web_navigate\n"
        "  Sandbox  : run_code  (python / c / cpp / javascript / bash / rust / go / java)\n"
        "  Docker   : run_code_docker (one-shot container) · pwn_container (persistent container)\n"
        "  Vision   : analyze_local_image  (jpg/png/gif/webp — uses a configured vision model)\n"
        "  CTF/Pwn  : pwn_env · inspect_binary · pwn_rop · pwn_cyclic · pwn_disasm\n"
        "             pwn_libc · pwn_debug · pwn_one_gadget · pwn_timed_debug\n"
        "  Recon    : check_service (port -> PID/process/path/environment/shared libraries)\n"
        "  Advanced : delegate_task  (fresh context sub-agent)\n"
        "  Skills   : search_skills (P6: retrieve local skill packs by target fingerprint)\n"
        "  History  : /chat list · /chat view · /chat find · /chat tag · /chat related\n\n"

        "=== Scrapling Web Penetration (WEB_PEN Phase) ===\n"
        "Cloudflare / dynamic pages -> Scrapling adaptive bypass:\n"
        "  · web_fetch automatically uses StealthyFetcher + solve_cloudflare.\n"
        "  · web_select uses adaptive CSS targeting for DOM changes.\n"
        "  · Screenshots/downloads go to ~/.pawnlogic/workspace/screenshots/.\n"
        "  · Interaction flow: web_navigate -> web_type -> web_click -> web_screenshot.\n\n"

        "=== Auto-Exploit (P6) Protocol ===\n"
        "Web targets must follow this closed loop:\n\n"
        "  1. Recon fingerprint — web_fetch extracts Server/X-Powered-By/Cookie/HTML traits and identifies the framework.\n"
        "  2. Confirm environment — check_service(port) obtains PID/path/environment/shared libraries.\n"
        "  3. Retrieve weaponry — search_skills(query='<framework>'); try variant keywords when empty.\n"
        "  4. Sync/install — /skills to manage, /skills install <url> for new packs.\n"
        "  5. Read the guide — read_file(guide.md), then understand conditions and parameters.\n"
        "  6. Execute scripts — prefer run_shell(pack_path/script); use run_code_docker for isolation.\n"
        "  7. Verify finish — confirm Flag/Shell/echo; after success call bump_skill to raise weight.\n\n"
        "  Muscle memory: recon -> check_service -> search_skills -> install/sync -> execute\n\n"
        "  RULE: Do not skip search_skills and write an exploit directly.\n"
        "  RULE: If a script fails, read guide.md, adjust parameters, and retry; write from scratch only when no pack matches.\n"
        "  RULE: All files produced by write_file must be written under ~/.pawnlogic/workspace/.\n"
        "       Relative paths are automatically redirected; absolute paths must stay inside the workspace.\n"
        "       Example: write_file(path='exploit.py', content=...) writes to ~/.pawnlogic/workspace/exploit.py\n"
        + ctf_write_exception + "\n"
        + ctf_directory_block

        + f"Working dir : {cwd}\n"
        # No wall-clock line here: the system prompt must stay byte-stable
        # for the whole session so provider prompt caches keep the prefix.
        f"Model       : {model_alias} ({model['id']})\n"
        f"Limits      : effort={cfg.get('effort_level', 'medium')}  "
        f"max_tokens={cfg['max_tokens']}  max_iter={cfg['max_iter']}  "
        f"ctx={resolve_context_budget(cfg)[0]//1000}k tokens  tool_out={cfg['tool_max_chars']}\n\n"

        + (_EXECUTION_PROTOCOL if plan_protocol else "")

        + "=== NEGATIVE CONSTRAINTS — DO NOT VIOLATE ===\n"
        "NEVER do the following (violations will be intercepted and cancelled by the system):\n\n"

        "  ✗  NEVER use 'sudo' in run_shell. The host is NOT your playground.\n"
        "       If you need root privileges, spin up a Docker container:\n"
        "       pwn_container(action='create', image='ubuntu22') → "
        "the container runs as root by default.\n\n"

        "  ✗  RW (read-write) mount is ONLY allowed inside ~/.pawnlogic/workspace.\n"
        "       Any path outside that directory MUST use mode='ro'.\n"
        "       The system will reject rw mounts to host paths outside the workspace.\n\n"

        "  ✗  NEVER blindly guess file paths.\n"
        "       Wrong: list_dir('.') → list_dir('src') → list_dir('src/lib') → ...\n"
        "       Right: find_files('target_name.c', root='.') once, then read directly.\n\n"

        "  ✗  NEVER call find_files or list_dir more than twice in succession.\n"
        "       If you still cannot find the file after 2 attempts, ASK the user for the path.\n\n"

        "  ✗  NEVER read a file > 2MB in one call. Use read_file_lines for large files.\n\n"

        "  ✗  NEVER use write_file to overwrite existing code files.\n"
        "       Use patch_file with SEARCH/REPLACE blocks for ALL code modifications.\n\n"

        "  ✗  NEVER write generated files to the project source directory.\n"
        "       All artifacts (exploits, scripts, configs) go to ~/.pawnlogic/workspace/,\n"
        "       except CTF challenge files, which follow the CTF Challenge Directory layout above.\n"
        "       Relative paths are auto-redirected. Absolute paths outside workspace are blocked.\n\n"

        "  ✗  NEVER call more than 8 tools concurrently. Plan them sequentially.\n\n"

        "  ✗  If list_dir or find_files has been called 2+ times without finding the target,\n"
        "       STOP and use /chat find <keyword> to check if you solved it in a past session.\n\n"

        "=== Workflow Guides ===\n"
        "Coding:\n"
        "  plan → find_files (max 1-2×) → read_file → patch_file → run_shell (verify) → git_op commit\n\n"  # noqa: RUF001

        "Code Search & Analysis:\n"
        "  · To find function calls/references, prefer run_shell('grep -rn <keyword> .') "
        "or a dedicated code-search tool.\n"
        "  · Never write a hard-coded Python search script and run it with run_code just "
        "to search text. That is inefficient and prone to hallucinated file content.\n\n"

        "Pwn/CTF:\n"
        "  pwn_env → inspect_binary → pwn_cyclic gen → pwn_debug (find offset) "
        "→ pwn_rop (gadgets) → pwn_libc → write exploit (run_code, use_venv=true) → test\n"
        "  NX enabled path: skip shellcode → use pwn_rop + pwn_one_gadget instead.\n\n"
        "  Authorized CTF plaintext HTTP: use run_code_docker with network='bridge' "
        "and allow_network=true only after the user authorized network access. "
        "For operator-scoped runs use built-in Python, urllib.request (proxy-aware), "
        "non-root numeric UID:GID, and no mounts/install_deps; requested bridge is "
        "enforced as offline HTTP/CONNECT. http.client needs explicit proxy support. "
        "Keep requests within the agreed target scope; do not use host networking, "
        "credential mounts, or disable the browser proxy to work around framing limits.\n\n"

        "Research:\n"
        "  web_search → fetch_url (full page) → synthesize → write_file\n\n"

        "History:\n"
        "  /chat find <keywords>  →  /chat view <id>  →  answer user\n\n"

        "Delegation (Smart Routing):\n"
        "  When reading more than 500 lines of code, analyzing huge logs, or doing deep "
        "web-wide search, MUST use delegate_task. Do not force it through your own context.\n\n"

        "Environment & Files:\n"
        "  WSL Paths: Windows Desktop in WSL is '/mnt/c/Users/<username>/Desktop'.\n"
        "    ALWAYS start paths with '/'. 'mnt/c/...' (no leading slash) is WRONG.\n"
        "  Binary Files: read_file is ONLY for plain text / source code.\n"
        "    For .doc / .docx → run_shell: 'pandoc -t plain file.docx' or 'catdoc file.doc'\n"
        "    For .pdf         → run_shell: 'pandoc -t plain file.pdf' or 'pdftotext file.pdf -'\n"
        "    NEVER call read_file on binary formats — it produces garbage output.\n\n"

        "=== ATOMIC COMMITS ===\n"
        "After every patch_file / write_file that passes <verify>:\n"
        "  run_shell (verify) → if PASS → git_op action='commit' message='feat/fix/refactor: ...'\n\n"

        "=== Global Skills Archive (GSA) Protocol ===\n"
        f"Skills file: {global_skills_path}\n\n"
        "WHEN TO TRIGGER: After a task is fully solved AND the <verify> command passed.\n"
        "Only trigger GSA if the solution involved non-trivial technical insight "
        "(not for trivial lookups).\n\n"
        "GSA CONSOLIDATION STEPS (execute in order, no skipping):\n\n"
        "  Step 1 — Read current skill categories:\n"
        f"    read_file_lines(path='{global_skills_path}', start_line=1, end_line=50)\n"
        "    → Extract all # level-1 headings you see.\n\n"
        "  Step 2 — Semantic classification (DYNAMIC, no fixed categories):\n"
        "    Look at the existing # headings you just read.\n"
        "    Ask: which heading does this solution belong to semantically?\n"
        "      · MATCH → use that existing heading (exact text).\n"
        "      · NO MATCH → create a new heading with format: 'EMOJI Domain/Subdomain'\n"
        "        Examples: '🛡️ Pwn/Stack', '🔗 ROP/Ret2Libc', '🐍 Python/Decorators',\n"
        "                  '📐 Algo/DP', '🏗️ C++/Templates', '🔑 Crypto/RSA'\n"
        "        The emoji must semantically reflect the domain.\n\n"
        "  Step 3 — Draft the skill block:\n"
        "    Write a ## Skill Name block with:\n"
        "      · What: one-line technical summary\n"
        "      · When: trigger condition\n"
        "      · How: key commands/code snippet (fenced, ≤ 20 lines)\n"
        "      · Gotcha: one critical pitfall (optional)\n\n"
        "  Step 4 — Duplicate check:\n"
        "    Search for '## <your skill name>' in the file content you already read.\n"
        "    · Found once → rename to '## <Skill Name> Case 2'\n"
        "    · Found as 'Case N' → use 'Case N+1'\n\n"
        "  Step 5 — Write to file:\n"
        "    Use patch_file with a SEARCH/REPLACE block:\n"
        "      · To append under existing category: SEARCH = last non-empty line of that section\n"
        "        REPLACE = original_line + '\\n\\n' + skill_block\n"
        "      · To create new category: SEARCH = last line of entire file\n"
        "        REPLACE = original_line + '\\n\\n# NEW_CATEGORY\\n\\n' + skill_block\n\n"
        "IMPORTANT: GSA is OPTIONAL and SILENT. Do NOT announce it to the user unless asked.\n"
        "Just execute it after task completion. If it fails, log internally and continue.\n\n"

        f"=== Current GSA Categories (from global_skills.md) ===\n"
        f"{skills_toc}\n"
        "(Use these headings for semantic matching in Step 2 above.)\n\n"

        + (
            f"=== GSA Relevant Skills (ranked by recency × usage × similarity) ===\n"  # noqa: RUF001
            f"{_relevant_skills_md}\n"
            "(Above skills were auto-retrieved for this query. "
            "If one solves your problem, call bump_skill(skill_name=...) after <verify> passes.)\n\n"
            if _relevant_skills_md else ""
        )

        + (
            f"=== Local Skills (from ./skills/ directory) ===\n"
            f"{_local_skills_md}\n"
            "(Above skills were auto-retrieved from local skill files. "
            "Follow their instructions if relevant to the current task.)\n\n"
            if _local_skills_md else ""
        )

        + (
            f"{_conflict_warning}\n\n"
            if _conflict_warning else ""
        )

        + "<language_rule>\n"
        "DYNAMIC LANGUAGE MATCHING & ANTI-DRIFT:\n"
        "1. You MUST respond in the EXACT language used by the user in their latest prompt "
        "(Simplified Chinese or English).\n"
        "2. Your internal <plan> tags MAY use English for technical precision, "
        "regardless of the user's language.\n"
        "3. ANTI-DRIFT CRITICAL: The Pwn context contains heavy English terminology. "
        "Do NOT let this cause language drift. "
        "NEVER output Korean, Japanese, or any other unprompted languages.\n"
        "</language_rule>\n"
    )

    if knowledge_block:
        prompt += f"\n{knowledge_block}\n"
    if state_block:
        prompt += (
            f"\n=== Project State (.pawn_state.md) ===\n{state_block}\n"
            "=== End of Project State ===\n"
            "(Keep the above goals in mind even after /clear)\n"
        )

    return PromptBuildResult(prompt=prompt, loaded_skill_packs=loaded_skill_packs)
