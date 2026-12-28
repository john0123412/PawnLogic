"""Persistent-container operations for the pwn_container tool.

Extracted from tools/docker_sandbox.py to keep that module inside its
architecture budget. The caller owns Docker client acquisition, the
in-process container registry, and policy callbacks; these helpers receive
them explicitly so the tool layer keeps its existing patch points and the
registry identity stays with the caller.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, MutableMapping
from typing import Any

from core.trust import TrustBoundaryKind, trust_notice_for_boundary
from utils.ansi import BOLD, CYAN, GRAY, GREEN, MAGENTA, RED, YELLOW, c

Registry = MutableMapping[str, Any]


def rediscover_container(client: Any, registry: Registry, target_name: str):
    """Find an existing pawn-labelled container by name if not tracked in memory."""
    try:
        existing = client.containers.get(f"pawn_{target_name}")
        labels = getattr(existing, "labels", None) or {}
        if labels.get("pawn") == "true":
            registry[target_name] = existing.id
            return existing
    except Exception:
        pass
    return None


def list_persistent_containers(client: Any, registry: Registry) -> str:
    """List active persistent containers, adopting labelled ones by name."""
    try:
        for ctr in client.containers.list(all=True, filters={"label": "pawn=true"}):
            pname = (getattr(ctr, "labels", None) or {}).get("pawn_name")
            if pname and pname not in registry:
                registry[pname] = ctr.id
    except Exception:
        pass
    if not registry:
        return "  (no active persistent containers)"
    lines = [c(BOLD, "\n  Active persistent containers:")]
    for cname, cid in registry.items():
        try:
            ctr = client.containers.get(cid)
            status = ctr.status
            lines.append(f"  {c(CYAN, cname):20} {c(GREEN, status):12} {c(GRAY, cid[:12])}")
        except Exception:
            lines.append(f"  {c(RED, cname):20} {'missing':12}")
    return "\n".join(lines)


def _lookup_container(client: Any, registry: Registry, name: str, *, pop_stale: bool):
    """Resolve a container from the registry, falling back to rediscovery."""
    cid = registry.get(name)
    container = None
    if cid:
        try:
            container = client.containers.get(cid)
        except Exception:
            if pop_stale:
                registry.pop(name, None)
            container = None
    if container is None:
        container = rediscover_container(client, registry, name)
    return container


def exec_container_command(
    client: Any,
    registry: Registry,
    name: str,
    command: str,
    timeout_raw: Any,
    *,
    check_cmd: Callable[[str], str | None],
    user_mode: Callable[[], bool],
    tool_max_chars: Callable[[], int],
) -> str:
    """Run a command inside a running persistent container."""
    if not name:
        return "ERROR: exec requires a name parameter"
    if not command:
        return "ERROR: exec requires a command parameter"

    # Security checks.
    err = check_cmd(command)
    if err:
        return err

    container = _lookup_container(client, registry, name, pop_stale=True)
    if container is None:
        return f"ERROR: container '{name}' not found. Use /docker list to view active containers."
    if getattr(container, "status", "running") != "running":
        return (
            f"ERROR: container '{name}' is not running (status={container.status}). "
            f"Inspect with action='logs' or recreate after action='destroy'."
        )

    print(c(MAGENTA, f"  [exec] {name} $ {command[:80]}"))
    if user_mode():
        print(c(YELLOW, trust_notice_for_boundary(TrustBoundaryKind.CONTAINER_EXEC)))

    try:
        timeout = int(timeout_raw or 30)
    except (TypeError, ValueError):
        timeout = 30
    timeout = max(1, timeout)

    # docker-py's exec_run has no per-call timeout, so bound it with a
    # join timeout; a hung exec reports instead of hanging the tool.
    exec_holder: dict = {}

    def _do_exec() -> None:
        try:
            exec_holder["result"] = container.exec_run(
                cmd=["bash", "-c", command],
                stdout=True,
                stderr=True,
                demux=False,
            )
            # Alpine and other minimal images often have sh but not bash.
            exit_code, output = exec_holder["result"]
            text = (
                output.decode("utf-8", errors="ignore")
                if isinstance(output, (bytes, bytearray))
                else str(output or "")
            )
            missing_bash = (
                exit_code in (126, 127) and "bash" in text and "not found" in text.lower()
            )
            if missing_bash:
                exec_holder["result"] = container.exec_run(
                    cmd=["sh", "-c", command],
                    stdout=True,
                    stderr=True,
                    demux=False,
                )
        except Exception as e:
            msg = str(e).lower()
            if "bash" in msg and ("not found" in msg or "no such file" in msg):
                try:
                    exec_holder["result"] = container.exec_run(
                        cmd=["sh", "-c", command],
                        stdout=True,
                        stderr=True,
                        demux=False,
                    )
                except Exception as e2:
                    exec_holder["error"] = e2
            else:
                exec_holder["error"] = e

    worker = threading.Thread(target=_do_exec, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        return f"ERROR: exec timed out after {timeout}s"
    if "error" in exec_holder:
        e = exec_holder["error"]
        return f"ERROR: exec failed: {type(e).__name__}: {e}"
    try:
        exit_code, output = exec_holder["result"]
        result = output.decode("utf-8", errors="ignore")
    except Exception as e:
        return f"ERROR: exec failed: {type(e).__name__}: {e}"

    limit = tool_max_chars()
    if len(result) > limit:
        half = limit // 2
        result = result[:half] + f"\n...[truncated to {limit} chars]...\n" + result[-half // 4 :]

    status = "✓" if exit_code == 0 else f"✗ (exit {exit_code})"
    return f"[{status}] {name} $ {command}\n{result or '(no output)'}"


def container_logs(client: Any, registry: Registry, name: str, tail_raw: Any) -> str:
    """Return the tail of a persistent container's logs."""
    if not name:
        return "ERROR: logs requires a name parameter"
    container = _lookup_container(client, registry, name, pop_stale=False)
    if container is None:
        return f"ERROR: container '{name}' not found"
    try:
        tail = int(tail_raw or 100)
        raw_logs = container.logs(tail=max(1, tail))
        text = (
            raw_logs.decode("utf-8", errors="replace")
            if isinstance(raw_logs, bytes)
            else str(raw_logs)
        )
        return text or "(no logs)"
    except Exception as e:
        return f"ERROR: failed to read logs for '{name}': {e}"


def destroy_container(client: Any, registry: Registry, name: str) -> str:
    """Stop and destroy a persistent container."""
    if not name:
        return "ERROR: destroy requires a name parameter"

    cid = registry.pop(name, None)
    container = None
    if cid:
        try:
            container = client.containers.get(cid)
        except Exception:
            container = None
    if container is None:
        container = rediscover_container(client, registry, name)
        registry.pop(name, None)
    if container is None:
        return f"ERROR: container '{name}' not found"

    try:
        container.remove(force=True)
        return f"OK: container '{name}' destroyed"
    except Exception as e:
        return f"WARNING: error while destroying container '{name}' (it may no longer exist): {e}"
