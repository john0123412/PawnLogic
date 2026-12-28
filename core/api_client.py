"""
core/api_client.py — low-level streaming API client with native dual-format support.

Natively supports OpenAI Chat Completions and Anthropic Messages API formats.
Each format has an independent request-building and response-parsing path,
without cross-format conversion.

Shared infrastructure: connection management, proxy tunneling, circuit breaker,
and exponential backoff.
"""

import json, os, ssl, socket, time, threading
import http.client
from collections.abc import Callable
from urllib.parse import urlparse
from config import get_provider_config, MODELS, DEFAULT_MODEL, DYNAMIC_CONFIG
# Re-exported so callers and tests that reach for these names through
# api_client keep resolving; the real per-format dispatch lives in
# core.provider_protocol.
from core.provider_protocol import (
    _anthropic_build_headers as _anthropic_build_headers,
    _anthropic_build_payload as _anthropic_build_payload,
    _build_openai_headers as _build_openai_headers,
    _build_openai_payload as _build_openai_payload,
)
from core.api_payloads import (
    _anthropic_convert_messages as _anthropic_convert_messages,
    _anthropic_convert_tools as _anthropic_convert_tools,
    _is_reasoning_model as _is_reasoning_model,
    _sanitize_messages_for_model as _sanitize_messages_for_model,
)
from core.api_errors import (
    RETRYABLE_HTTP_STATUS_CODES,
    _retry_delay,
    format_http_error,
    format_transport_error,
    is_retryable_http_status,
    retry_notice,
)
from core.api_retry import (
    RetryPolicy,
    is_retryable_transport_error,
    retry_policy_from_env,
)
from core.interrupts import clear_cancel_callback, raise_if_interrupted, set_cancel_callback
from core.stream_cancellation import (
    StreamCancellation,
    StreamCancellationError,
    cancel_connection as _cancel_connection,
    raise_if_task_cancelled as _raise_if_task_cancelled,
)
from core import provider_streams
from core import provider_protocol
from core.provider_runtime import maybe_warn_insecure_provider
from core.runtime_metrics import RuntimeMetrics, RuntimeMetricsSnapshot


# Custom exceptions.
class APIEmptyResponseError(Exception):
    """Model returned an empty response: no text, no tool calls, and 0 tokens."""
    pass


# Circuit-breaker state storage per provider base_url.
_CB_LOCK      = threading.Lock()
_CIRCUIT_BREAKERS: dict[str, dict] = {}
# Each entry: {"state": "closed"|"open"|"half_open",
#              "failures": int, "opened_at": float}
_CB_TRIP_AT   = 3      # Consecutive failures before opening the circuit.
_CB_RESET_SEC = 30     # Seconds from OPEN to HALF_OPEN.
_RETRY_CODES  = RETRYABLE_HTTP_STATUS_CODES  # Backward-compatible module alias.
_API_RUNTIME_METRICS = RuntimeMetrics()


def _env_int(name: str, default: int, min_value: int, max_value: int) -> int:
    try:
        value = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        value = default
    return max(min_value, min(max_value, value))


# Load retry policy at request start, not module import.


def get_retry_policy() -> RetryPolicy:
    """Load the retry policy from environment at request start."""
    return retry_policy_from_env()


def _cb_get(provider: str) -> dict:
    with _CB_LOCK:
        if provider not in _CIRCUIT_BREAKERS:
            _CIRCUIT_BREAKERS[provider] = {
                "state": "closed", "failures": 0, "opened_at": 0.0,
                "probe_in_flight": False,
            }
        return _CIRCUIT_BREAKERS[provider]


def _cb_record_success(provider: str) -> None:
    with _CB_LOCK:
        cb = _CIRCUIT_BREAKERS.get(provider)
        if cb:
            cb["state"]    = "closed"
            cb["failures"] = 0
            cb["probe_in_flight"] = False
            _API_RUNTIME_METRICS.record_circuit_success()


def _cb_record_failure(provider: str) -> None:
    with _CB_LOCK:
        cb = _CIRCUIT_BREAKERS.setdefault(
            provider,
            {
                "state": "closed",
                "failures": 0,
                "opened_at": 0.0,
                "probe_in_flight": False,
            },
        )
        was_probe = cb["state"] == "half_open"
        cb["probe_in_flight"] = False
        cb["failures"] += 1
        if was_probe or cb["failures"] >= _CB_TRIP_AT:
            cb["state"]     = "open"
            cb["opened_at"] = time.monotonic()
        _API_RUNTIME_METRICS.record_circuit_failure()


def _cb_allow(provider: str) -> bool:
    """Return True when requests are allowed; False means fast-fail circuit open."""
    with _CB_LOCK:
        cb = _CIRCUIT_BREAKERS.get(provider)
        if not cb or cb["state"] == "closed":
            return True
        if cb["state"] == "open":
            if time.monotonic() - cb["opened_at"] >= _CB_RESET_SEC:
                cb["state"] = "half_open"
                cb["probe_in_flight"] = True
                _API_RUNTIME_METRICS.record_circuit_probe()
                return True          # Lease one probe request.
            _API_RUNTIME_METRICS.record_circuit_rejection()
            return False             # Still in the open period.
        if cb.get("probe_in_flight", False):
            _API_RUNTIME_METRICS.record_circuit_rejection()
            return False
        cb["probe_in_flight"] = True
        _API_RUNTIME_METRICS.record_circuit_probe()
        return True


def api_runtime_metrics_snapshot() -> RuntimeMetricsSnapshot:
    """Return local-only retry/circuit evidence without telemetry."""
    return _API_RUNTIME_METRICS.snapshot()


def _raise_if_stream_interrupted(cancellation: StreamCancellation | None = None) -> None:
    """Check the serial SIGINT or the owning Turn's token, never both lanes."""
    # A live/background Turn is isolated by its per-Turn token.  Consulting
    # the process-wide event here would let a readline SIGINT from another
    # execution cancel this stream as well.  The no-token path deliberately
    # retains the legacy signal behavior for the serial fallback.
    if cancellation is None:
        raise_if_interrupted()
    _raise_if_task_cancelled(cancellation)


def _interruptible_sleep(
    delay: float,
    cancellation: StreamCancellation | None = None,
) -> None:
    """Sleep in short slices so global or task-local cancellation is prompt."""
    deadline = time.monotonic() + max(0.0, delay)
    while True:
        _raise_if_stream_interrupted(cancellation)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.1, remaining))
    _raise_if_stream_interrupted(cancellation)


def _stream_retry_sleep(
    delay: float,
    cancellation: StreamCancellation | None,
) -> None:
    """Keep the legacy one-argument retry seam when no task token is present."""
    if cancellation is None:
        _interruptible_sleep(delay)
        return
    _interruptible_sleep(delay, cancellation)


# Timeout values come from the per-request retry policy (core.api_retry) and
# are passed down explicitly, so the clamping in one place is the one used
# everywhere.

# ════════════════════════════════════════════════════════
# Proxy detection.
# ════════════════════════════════════════════════════════

def _detect_proxy() -> str | None:
    return (
        os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or
        os.environ.get("HTTP_PROXY")  or os.environ.get("http_proxy")
    )

# ════════════════════════════════════════════════════════
# Open connection, including HTTP proxy -> HTTPS CONNECT tunnel.
# ════════════════════════════════════════════════════════

def _open_connection(
    target_url: str,
    proxy_url: str | None,
    timeout: int,
) -> tuple[http.client.HTTPConnection, str]:
    """
    Open an HTTP(S) connection to target_url, optionally through a proxy.
    Returns (conn, request_path). The caller must close conn.

    Proxy flow for HTTP proxy + HTTPS target:
      1. TCP connect to proxy
      2. Send CONNECT target:443
      3. Wait for 200 Connection established
      4. Wrap SSL on the same socket, with SNI = target_host
    """
    parsed      = urlparse(target_url)
    is_https    = parsed.scheme == "https"
    target_host = parsed.hostname
    target_port = parsed.port or (443 if is_https else 80)
    path        = parsed.path or "/"
    conn: http.client.HTTPConnection
    if parsed.query:
        path += "?" + parsed.query

    if parsed.scheme not in ("http", "https") or not target_host:
        raise ConnectionError(f"Invalid provider Base URL: {target_url!r}")

    if proxy_url:
        prx      = urlparse(proxy_url)
        prx_host = prx.hostname
        prx_port = prx.port or 8080
        if not prx_host:
            raise ConnectionError(f"Invalid proxy URL: {proxy_url!r}")

        # Step 1: TCP connect to proxy.
        raw_sock = socket.create_connection((prx_host, prx_port), timeout=timeout)

        if is_https:
            # Step 2: CONNECT tunnel.
            connect_req = (
                f"CONNECT {target_host}:{target_port} HTTP/1.1\r\n"
                f"Host: {target_host}:{target_port}\r\n"
                f"Proxy-Connection: keep-alive\r\n"
                f"\r\n"
            ).encode()
            raw_sock.sendall(connect_req)

            # Read proxy response headers.
            buf = b""
            raw_sock.settimeout(timeout)
            while b"\r\n\r\n" not in buf:
                chunk = raw_sock.recv(4096)
                if not chunk:
                    raise ConnectionError("Proxy CONNECT response was incomplete")
                buf += chunk
            status_line = buf.split(b"\r\n")[0].decode(errors="replace")
            if "200" not in status_line:
                raise ConnectionError(f"Proxy CONNECT failed: {status_line}")

            # Step 3: SSL wrapping with SNI = real target host.
            ctx      = ssl.create_default_context()
            ssl_sock = ctx.wrap_socket(raw_sock, server_hostname=target_host)

            # Inject SSL socket into HTTPSConnection skeleton and skip internal connect.
            conn      = http.client.HTTPSConnection(target_host, target_port, timeout=timeout)
            conn.sock = ssl_sock
        else:
            # HTTP targets through a proxy require an absolute URL.
            conn      = http.client.HTTPConnection(prx_host, prx_port, timeout=timeout)
            conn.sock = raw_sock
            path      = target_url  # Absolute URI.

    else:
        # Direct connection.
        if is_https:
            ctx  = ssl.create_default_context()
            conn = http.client.HTTPSConnection(
                target_host, target_port, timeout=timeout, context=ctx
            )
        else:
            conn = http.client.HTTPConnection(target_host, target_port, timeout=timeout)

    return conn, path

# ════════════════════════════════════════════════════════
# Robust SSE delta parser for non-standard model output.
# ════════════════════════════════════════════════════════

def parse_sse_delta(raw: str) -> dict | None:
    return provider_streams.parse_sse_delta(raw)

# ════════════════════════════════════════════════════════
# tool_call ID completion.
# ════════════════════════════════════════════════════════

_call_counter = [0]

def ensure_tool_call_id(tcd: dict, iteration: int, idx: int) -> str:
    existing = tcd.get("id", "").strip()
    if existing:
        return existing
    _call_counter[0] += 1
    return f"call_{iteration}_{idx}_{_call_counter[0]}"


# ════════════════════════════════════════════════════════
# Anthropic native path: SSE parsing.
# ════════════════════════════════════════════════════════

def _anthropic_parse_sse(event_type: str, data_raw: str, state: dict) -> dict | None:
    return provider_streams.parse_anthropic_sse_event(event_type, data_raw, state)


def _anthropic_parse_response(raw_bytes: bytes) -> tuple[str, str | None]:
    """Parse a non-streaming Anthropic response. Returns (text, error)."""
    try:
        data = json.loads(raw_bytes)
        parts = []
        for block in data.get("content", []):
            if block.get("type") == "text":
                parts.append(block.get("text", ""))
        return "".join(parts).strip(), None
    except Exception as e:
        return "", str(e)


def _stream_interruption_delta(error: OSError, partial_text: str) -> dict[str, object] | None:
    return provider_streams.stream_interruption_delta(error, partial_text)


def _read_anthropic_sse_lines(
    resp,
    *,
    read_timeout: float | None = None,
    cancellation: StreamCancellation | None = None,
):
    yield from provider_streams.read_anthropic_sse_lines(
        resp,
        read_timeout=(
            read_timeout
            if read_timeout is not None
            else get_retry_policy().read_timeout_seconds
        ),
        raise_if_interrupted=lambda: _raise_if_stream_interrupted(cancellation),
    )


def _read_openai_sse_lines(
    resp,
    *,
    read_timeout: float | None = None,
    cancellation: StreamCancellation | None = None,
):
    yield from provider_streams.read_openai_sse_lines(
        resp,
        read_timeout=(
            read_timeout
            if read_timeout is not None
            else get_retry_policy().read_timeout_seconds
        ),
        raise_if_interrupted=lambda: _raise_if_stream_interrupted(cancellation),
    )


def _read_sse_lines(
    resp,
    api_fmt: str,
    *,
    read_timeout: float | None = None,
    cancellation: StreamCancellation | None = None,
):
    yield from provider_streams.read_sse_lines(
        resp,
        api_fmt,
        read_timeout=(
            read_timeout
            if read_timeout is not None
            else get_retry_policy().read_timeout_seconds
        ),
        raise_if_interrupted=lambda: _raise_if_stream_interrupted(cancellation),
    )

# ════════════════════════════════════════════════════════
# Streaming request generator.
# ════════════════════════════════════════════════════════

def stream_request(
    messages: list,
    model_alias: str,
    tools_schema: list | None = None,
    max_tokens: int | None = None,
    tool_choice: str = "auto",
    response_format: dict | None = None,
    cancellation: StreamCancellation | None = None,
):
    """
    Streaming SSE generator with circuit breaker, exponential backoff, and
    partial-stream recovery. The wire protocol is resolved through
    core.provider_protocol, which refuses an unregistered format rather than
    falling back to OpenAI. Yields parsed delta dicts or {"_error": "..."}.
    """
    cfg       = get_provider_config(model_alias)
    base_url  = cfg["base_url"]
    api_key   = cfg["api_key"]
    api_fmt   = cfg["api_format"]
    api_auth  = cfg.get("auth", "auto")
    model_id  = (MODELS.get(model_alias) or (MODELS.get(DEFAULT_MODEL) if DEFAULT_MODEL else None) or {"id": model_alias})["id"]
    provider  = base_url   # Use base_url as the circuit-breaker key.
    _max_tok  = max_tokens or DYNAMIC_CONFIG["max_tokens"]

    payload = provider_protocol.build_stream_payload(
        api_fmt,
        messages,
        model_alias,
        model_id,
        _max_tok,
        tools_schema,
        tool_choice,
        response_format,
    )

    proxy = _detect_proxy()

    maybe_warn_insecure_provider(base_url)

    # Load retry policy at request start.
    policy = get_retry_policy()
    max_attempts = policy.max_attempts

    for attempt in range(max_attempts):
        _raise_if_stream_interrupted(cancellation)
        # Circuit-breaker check.
        if not _cb_allow(provider):
            yield {"_error": f"circuit open: {provider} (consecutive failures; paused {_CB_RESET_SEC}s)"}
            return

        conn: http.client.HTTPConnection | None = None
        cancel_callback = None
        registered_global_cancel = False
        unregister_task_abort: Callable[[], None] | None = None
        partial_emitted = False
        try:
            conn, path = _open_connection(
                base_url,
                proxy,
                timeout=policy.connect_timeout_seconds,
            )
            response_ref: dict[str, http.client.HTTPResponse | None] = {"response": None}
            cancel_callback = lambda conn=conn, response_ref=response_ref: _cancel_connection(
                conn,
                response_ref["response"],
            )
            # Token-owned streams close only their own connection.  The
            # process-wide callback remains for the serial readline fallback
            # where no per-Turn token is available.
            if cancellation is None:
                set_cancel_callback(cancel_callback)
                registered_global_cancel = True
            if cancellation is not None:
                register_abort = getattr(cancellation, "register_abort", None)
                if callable(register_abort):
                    unregister = register_abort(cancel_callback)
                    if callable(unregister):
                        unregister_task_abort = unregister
            _raise_if_stream_interrupted(cancellation)

            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            hdrs = provider_protocol.build_stream_headers(
                api_fmt, api_key, len(body), auth=api_auth
            )
            conn.request("POST", path, body=body, headers=hdrs)

            if conn.sock:
                conn.sock.settimeout(policy.read_timeout_seconds)

            resp = conn.getresponse()
            response_ref["response"] = resp

            # HTTP status codes that should be retried.
            if is_retryable_http_status(resp.status):
                _cb_record_failure(provider)
                err_body = resp.read(600)
                err_msg = format_http_error(
                    resp.status, err_body, api_format=api_fmt, auth=api_auth
                )
                if attempt >= max_attempts - 1:
                    yield {"_error": err_msg}
                    return
                retry_after = resp.headers.get("Retry-After")
                delay = _retry_delay(attempt, retry_after, retry_after_max=policy.retry_after_cap_seconds)
                yield {"_retry": retry_notice(err_msg, attempt, max_attempts, delay)}
                _stream_retry_sleep(delay, cancellation)
                continue

            if resp.status != 200:
                _cb_record_failure(provider)
                err_body = resp.read(600)
                yield {
                    "_error": format_http_error(
                        resp.status, err_body, api_format=api_fmt, auth=api_auth
                    )
                }
                return

            partial_terminal = False
            error_terminal = False
            for delta in _read_sse_lines(
                resp,
                api_fmt,
                read_timeout=policy.read_timeout_seconds,
                cancellation=cancellation,
            ):
                if not any(key in delta for key in ("_retry", "_error")):
                    partial_emitted = True
                if delta.get("_partial_end"):
                    partial_terminal = True
                if "_error" in delta:
                    error_terminal = True
                yield delta
            _raise_if_stream_interrupted(cancellation)
            if partial_terminal or error_terminal:
                _cb_record_failure(provider)
            else:
                # A streaming response succeeds only after full consumption.
                _cb_record_success(provider)
            return

        except socket.timeout:
            _raise_if_stream_interrupted(cancellation)
            _cb_record_failure(provider)
            err_msg = format_transport_error(
                TimeoutError(
                    "no response within "
                    f"{policy.connect_timeout_seconds:g}s connection/header timeout"
                ),
                proxy=proxy,
                connect_timeout=int(policy.connect_timeout_seconds),
            )
            if partial_emitted:
                yield {"_partial_end": True, "_error": err_msg}
                return
            if attempt < max_attempts - 1:
                delay = _retry_delay(attempt)
                yield {"_retry": retry_notice(err_msg, attempt, max_attempts, delay)}
                _stream_retry_sleep(delay, cancellation)
                continue
            yield {"_error": err_msg}
        except ssl.SSLError as e:
            _raise_if_stream_interrupted(cancellation)
            yield {"_error": f"SSL error: {e}"}
            return
        except (ConnectionError, OSError) as e:
            _raise_if_stream_interrupted(cancellation)
            retryable = is_retryable_transport_error(e)
            if retryable:
                _cb_record_failure(provider)
            err_msg = format_transport_error(
                e,
                proxy=proxy,
                connect_timeout=int(policy.connect_timeout_seconds),
            )
            if partial_emitted:
                yield {"_partial_end": True, "_error": err_msg}
                return
            if retryable and attempt < max_attempts - 1:
                delay = _retry_delay(attempt)
                yield {"_retry": retry_notice(err_msg, attempt, max_attempts, delay)}
                _stream_retry_sleep(delay, cancellation)
                continue
            yield {"_error": err_msg}
            return
        except StreamCancellationError:
            raise
        except KeyboardInterrupt:
            raise  # Propagate cleanly; finally handles conn cleanup.
        except Exception as e:
            _raise_if_stream_interrupted(cancellation)
            yield {
                "_error": format_transport_error(
                    e,
                    proxy=proxy,
                    connect_timeout=int(policy.connect_timeout_seconds),
                )
            }
            return
        finally:
            if unregister_task_abort is not None:
                try:
                    unregister_task_abort()
                except Exception:
                    pass
            if cancel_callback is not None and registered_global_cancel:
                clear_cancel_callback(cancel_callback)
            if conn:
                try: conn.close()
                except Exception: pass
        return

# ════════════════════════════════════════════════════════
# Single non-streaming call, used by vision tools and memorize.
# ════════════════════════════════════════════════════════

def _parse_openai_nonstream_text(raw_body: bytes) -> tuple[str, str | None]:
    """Parse a non-streaming OpenAI-compatible response defensively."""
    try:
        data = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        return "", f"Invalid JSON response: {exc}"

    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        return "", "Response missing choices"

    first = choices[0]
    if not isinstance(first, dict):
        return "", "Response choices[0] is not an object"

    message = first.get("message")
    if not isinstance(message, dict):
        return "", "Response missing message"

    content = message.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif isinstance(part, str):
                parts.append(part)
        content = "".join(parts)

    if not isinstance(content, str):
        return "", "Response missing message.content"

    text = content.strip()
    if not text:
        return "", "Response message.content is empty"
    return text, None

def call_once(
    messages: list,
    model_alias: str,
    max_tokens: int = 1024,
    vision_payload_override: dict | None = None,
) -> tuple[str, str | None]:
    """Non-streaming call. Returns (text, error), with error=None on success."""
    cfg       = get_provider_config(model_alias)
    base_url  = cfg["base_url"]
    api_key   = cfg["api_key"]
    api_fmt   = cfg["api_format"]
    api_auth  = cfg.get("auth", "auto")
    model_id  = (MODELS.get(model_alias) or (MODELS.get(DEFAULT_MODEL) if DEFAULT_MODEL else None) or {"id": model_alias})["id"]

    if vision_payload_override:
        payload = vision_payload_override
        payload.setdefault("model",      model_id)
        payload.setdefault("max_tokens", max_tokens)
        payload.setdefault("stream",     False)
    else:
        payload = provider_protocol.build_nonstream_payload(
            api_fmt, messages, model_alias, model_id, max_tokens
        )

    proxy = _detect_proxy()

    maybe_warn_insecure_provider(base_url)

    # Load retry policy at request start.
    policy = get_retry_policy()
    max_attempts = policy.max_attempts

    for attempt in range(max_attempts):
        if not _cb_allow(base_url):
            return "", f"circuit open: {base_url}"
        conn: http.client.HTTPConnection | None = None
        try:
            conn, path = _open_connection(
                base_url,
                proxy,
                timeout=policy.connect_timeout_seconds,
            )

            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            hdrs = provider_protocol.build_stream_headers(
                api_fmt, api_key, len(body), auth=api_auth, stream=False
            )
            conn.request("POST", path, body=body, headers=hdrs)
            if conn.sock:
                conn.sock.settimeout(policy.nonstream_timeout_seconds)

            resp = conn.getresponse()
            raw  = resp.read()

            if is_retryable_http_status(resp.status) and attempt < max_attempts - 1:
                _cb_record_failure(base_url)
                _interruptible_sleep(_retry_delay(attempt, resp.headers.get("Retry-After"), retry_after_max=policy.retry_after_cap_seconds))
                continue
            if resp.status != 200:
                return "", format_http_error(
                    resp.status, raw[:600], api_format=api_fmt, auth=api_auth
                )

            _cb_record_success(base_url)

            return provider_protocol.parse_nonstream_response(api_fmt, raw)

        except socket.timeout:
            if attempt < max_attempts - 1:
                _interruptible_sleep(_retry_delay(attempt))
                continue
            return "", (
                f"Request timeout ({policy.nonstream_timeout_seconds:g}s): provider did not finish "
                "the non-streaming response. Check network/proxy or switch provider."
            )
        except ssl.SSLError as e:
            return "", f"SSL error: {e}"
        except (ConnectionError, OSError) as e:
            retryable = is_retryable_transport_error(e)
            if retryable:
                _cb_record_failure(base_url)
            if retryable and attempt < max_attempts - 1:
                _interruptible_sleep(_retry_delay(attempt))
                continue
            return "", format_transport_error(
                e,
                proxy=proxy,
                connect_timeout=int(policy.connect_timeout_seconds),
            )
        except Exception as e:
            return "", format_transport_error(
                e, proxy=proxy, connect_timeout=int(policy.connect_timeout_seconds)
            )
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass
    return "", "Request failed after retries."
