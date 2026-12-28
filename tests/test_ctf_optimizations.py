"""Tests for CTF-focused optimizations:
1. Multi-toolchain calling reliability (Anthropic zero-arg, OpenAI index collision, XML zero-arg, phase routing)
2. Web & container CTF workflows (raw HTTP + headers/status/error bodies, host-authorized targets, container recovery/logs)
3. Tiered permission modes (strict / ctf / auto + /permission command)
4. No-preset 3-format API defaults
"""

from __future__ import annotations

import asyncio
import http.server
import socketserver
import threading
from types import SimpleNamespace

import pytest


# ── 1. Multi-toolchain calling fixes ─────────────────────────────────


def test_anthropic_zero_arg_tool_use_emits_on_block_stop():
    from core.provider_streams import parse_anthropic_sse_event

    state: dict = {}
    start = parse_anthropic_sse_event(
        "content_block_start",
        '{"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"toolu_01","name":"pwn_env","input":{}}}',
        state,
    )
    assert start is None

    stop = parse_anthropic_sse_event(
        "content_block_stop",
        '{"type":"content_block_stop","index":1}',
        state,
    )
    assert stop is not None
    tc = stop["choices"][0]["delta"]["tool_calls"][0]
    assert tc["id"] == "toolu_01"
    assert tc["function"]["name"] == "pwn_env"
    assert tc["function"]["arguments"] == "{}"


def test_consume_model_stream_separates_colliding_indices_by_id():
    from core.turn_api import consume_model_stream

    # Simulates an OpenAI-compatible relay that omits index (or sends index=0)
    # for two parallel tool calls with distinct IDs.
    deltas = [
        {
            "choices": [{
                "delta": {
                    "tool_calls": [
                        {"id": "call_a", "function": {"name": "list_dir", "arguments": '{"path":"."}'}},
                        {"id": "call_b", "function": {"name": "read_file", "arguments": '{"path":"a.c"}'}},
                    ]
                }
            }]
        }
    ]
    res = consume_model_stream(
        deltas,
        ensure_tool_call_id=lambda d, it, idx: d.get("id") or f"gen_{it}_{idx}",
        iteration=0,
    )
    assert len(res.tool_calls) == 2
    assert res.tool_calls[0]["name"] == "list_dir"
    assert res.tool_calls[0]["args"] == '{"path":"."}'
    assert res.tool_calls[1]["name"] == "read_file"
    assert res.tool_calls[1]["args"] == '{"path":"a.c"}'


def test_xml_zero_arg_tool_call_is_not_dropped():
    from core.tool_calls import extract_tool_calls

    calls = extract_tool_calls('<call name="pwn_env"></call>')
    assert len(calls) == 1
    assert calls[0]["name"] == "pwn_env"
    assert calls[0]["args"] == {}


def test_ctf_phases_and_concurrency_limit():
    from config.phases import AGENT_PHASES
    from core import session as session_mod

    assert session_mod._MAX_CONCURRENT_TOOLS >= 8
    assert "pwn_container" in AGENT_PHASES["WEB_PEN"]
    assert "list_dir" in AGENT_PHASES["GENERAL"]
    assert "run_shell" in AGENT_PHASES["RECON"]
    assert "read_file" in AGENT_PHASES["VULN_DEV"]


# ── 2. Web & container CTF workflows ─────────────────────────────────


def test_fetch_url_raw_preserves_headers_comments_scripts_and_error_body(monkeypatch):
    from tools import web_ops

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/err":
                self.send_response(500)
                self.send_header("Content-Type", "text/html")
                self.send_header("X-CTF-Hint", "debug-trace")
                self.end_headers()
                self.wfile.write(b"<!-- secret comment --><script>var x=1;</script>Internal Trace")
            else:
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Set-Cookie", "session=abc123")
                self.send_header("X-Flag-Part", "part1")
                self.end_headers()
                self.wfile.write(b"<html><!-- flag-hint --><script>const a=42;</script><body>ok</body></html>")

        def log_message(self, format, *args):
            return

    server = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("PAWNLOGIC_CTF_TARGETS", "127.0.0.1")
    try:
        raw_ok = web_ops.tool_fetch_url({"url": f"http://127.0.0.1:{port}/", "strategy": "raw"})
        assert "HTTP Status: 200" in raw_ok
        assert "Set-Cookie: session=abc123" in raw_ok
        assert "X-Flag-Part: part1" in raw_ok
        assert "<!-- flag-hint -->" in raw_ok
        assert "<script>const a=42;</script>" in raw_ok

        raw_err = web_ops.tool_fetch_url({"url": f"http://127.0.0.1:{port}/err", "strategy": "raw"})
        assert "HTTP Status: 500" in raw_err
        assert "X-CTF-Hint: debug-trace" in raw_err
        assert "<!-- secret comment -->" in raw_err
    finally:
        server.shutdown()
        server.server_close()


def test_pwn_container_rediscovery_logs_and_conflict(monkeypatch):
    from tools import docker_sandbox

    class _FakeContainer:
        def __init__(self, cid, name, status="running"):
            self.id = cid
            self.name = name
            self.status = status
            self.labels = {"pawn": "true", "pawn_name": name.removeprefix("pawn_")}

        def logs(self, tail=100):
            return b"listening on :8080\n"

        def remove(self, force=True):
            return None

    fake_ctr = _FakeContainer("abcdef1234567890", "pawn_web1", status="running")

    class _FakeContainers:
        def get(self, key):
            if key in ("pawn_web1", "abcdef1234567890"):
                return fake_ctr
            raise KeyError(key)

        def list(self, all=True, filters=None):
            return [fake_ctr]

    fake_client = SimpleNamespace(containers=_FakeContainers())
    monkeypatch.setattr(docker_sandbox, "_get_docker_client", lambda: fake_client)
    monkeypatch.setattr(docker_sandbox, "_active_containers", {})

    # Rediscover via logs without having called create in this process
    logs_out = docker_sandbox.tool_pwn_container({"action": "logs", "name": "web1"})
    assert "listening on :8080" in logs_out

    # Stopped container gives actionable error on exec
    fake_ctr.status = "exited"
    exec_out = docker_sandbox.tool_pwn_container({"action": "exec", "name": "web1", "command": "id"})
    assert "not running" in exec_out
    assert "action='logs'" in exec_out


# ── 3. Tiered permission modes ───────────────────────────────────────


def test_permission_modes_strict_ctf_auto(tmp_path):
    from core.operation_policy import (
        OperationAction,
        PermissionMode,
        classify_shell_command,
    )

    # Critical DENY is NEVER weakened, even in auto mode.
    for mode in (PermissionMode.STRICT, PermissionMode.CTF, PermissionMode.AUTO):
        d_crit = classify_shell_command(
            "cat /var/run/docker.sock",
            cwd=tmp_path,
            workspace_dir=tmp_path,
            permission_mode=mode,
        )
        assert d_crit.action is OperationAction.DENY

    # High-risk rm -rf: CONFIRM in strict/ctf, ALLOW in auto.
    assert classify_shell_command("rm -rf ./tmp", cwd=tmp_path, workspace_dir=tmp_path, permission_mode="strict").action is OperationAction.CONFIRM
    assert classify_shell_command("rm -rf ./tmp", cwd=tmp_path, workspace_dir=tmp_path, permission_mode="ctf").action is OperationAction.CONFIRM
    d_auto = classify_shell_command("rm -rf ./tmp", cwd=tmp_path, workspace_dir=tmp_path, permission_mode="auto")
    assert d_auto.action is OperationAction.ALLOW
    assert "auto" in d_auto.reason


def test_permission_slash_command(capsys):
    from core.commands import CommandContext, dispatch
    from core.operation_policy import PermissionMode, get_permission_mode, set_permission_mode

    prev = get_permission_mode()
    try:
        asyncio.run(dispatch(CommandContext(verb="/permission", arg="auto", arg2="", session=None)))
        assert get_permission_mode() is PermissionMode.AUTO
        out = capsys.readouterr().out
        assert "auto" in out

        asyncio.run(dispatch(CommandContext(verb="/perm", arg="strict", arg2="", session=None)))
        assert get_permission_mode() is PermissionMode.STRICT
    finally:
        set_permission_mode(prev)


# ── 4. No-preset 3-format API defaults ───────────────────────────────


def test_no_presets_and_safe_empty_lookups(monkeypatch):
    import config.providers as cp
    from core.provider_formats import VALID_API_FORMATS

    assert VALID_API_FORMATS == {"openai", "anthropic", "responses"}
    monkeypatch.setattr(cp, "_providers_initialized", True)
    monkeypatch.setattr(cp, "PROVIDERS", {})
    monkeypatch.setattr(cp, "MODELS", {})
    assert cp.get_api_config("") == ("", "")
    assert cp.get_api_format("") == "openai"
    assert cp.validate_api_key("") == (False, "")
    cfg = cp.get_provider_config("")
    assert cfg["base_url"] == ""
    assert cfg["api_key"] == ""
