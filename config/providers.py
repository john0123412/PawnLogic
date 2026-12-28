"""
config/providers.py - API provider and model registry.

All API keys are injected through environment variables. No credentials are
hard-coded in source.
"""
import os
import sys
import json
from threading import RLock
from urllib.parse import urlparse

from core.file_store import atomic_write_text
from core.provider_formats import (
    FORMATS as FORMAT_SPECS,
    endpoint_suffix,
    normalize_api_format,
    normalize_auth,
)

from .paths import PAWNLOGIC_HOME

# No built-in preset providers or model aliases.
# Users configure their own providers via first-run setup or `/provider add`
# using one of the three supported API formats:
#   - openai    (OpenAI Chat Completions: /chat/completions)
#   - anthropic (Anthropic Messages: /messages)
#   - responses (OpenAI Responses: /responses)
PROVIDERS: dict[str, dict] = {}

MODELS: dict[str, dict] = {}

DEFAULT_MODEL = ""

NAMING_MODEL_CHAIN: list = []

VISION_PRIORITY: list[str] = []

CUSTOM_PROVIDERS_PATH = PAWNLOGIC_HOME / "custom_providers.json"
CUSTOM_MODEL_DESC = "Custom model"
FETCHED_MODEL_DESC = "Dynamically fetched model"
BUILTIN_PROVIDER_NAMES = set(PROVIDERS)
BUILTIN_MODEL_ALIASES = set(MODELS)
ALWAYS_ACTIVE_PROVIDERS: set[str] = set()

# Legacy preset definitions, kept only as a one-time migration template.
#
# Releases up to 0.4.9 bundled deepseek/openai/anthropic presets, so a legacy
# install may have only DEEPSEEK_API_KEY / OPENAI_API_KEY / ANTHROPIC_API_KEY
# in ~/.pawnlogic/.env and no custom_providers.json.  On load, such an
# install is migrated to explicit custom-provider entries (see
# _migrate_legacy_preset_providers) instead of being treated as a first run.
# These definitions are never registered for a fresh install: without a
# legacy key nothing here becomes visible.
_LEGACY_EFFORT_DEEPSEEK = {
    "low": "low", "medium": "medium",
    "high": "high", "xhigh": "xhigh", "max": "max",
}
_LEGACY_EFFORT_GPT5 = {
    "off": "none", "low": "low", "medium": "medium", "high": "high",
}
_LEGACY_EFFORT_GPT6 = {
    "low": "low", "medium": "medium", "high": "high",
    "xhigh": "xhigh", "max": "max",
}
_LEGACY_EFFORT_GPT6_LUNA = {"off": "none", **_LEGACY_EFFORT_GPT6}
_LEGACY_EFFORT_O_SERIES = {"low": "low", "medium": "medium", "high": "high"}

_LEGACY_PRESET_PROVIDERS: dict[str, dict] = {
    "deepseek": {
        "provider": {
            "base_url": "https://api.deepseek.com/v1/chat/completions",
            "api_key_env": "DEEPSEEK_API_KEY",
            "label": "DeepSeek",
            "api_format": "openai",
        },
        "models": {
            "ds-v4-flash": {
                "id": "deepseek-flash", "provider": "deepseek",
                "desc": "DeepSeek V4.1 Flash - default model, fast and low-cost",
                "color": "\033[32m", "vision": False, "reasoning": True,
                "effort": _LEGACY_EFFORT_DEEPSEEK,
            },
            "ds-v4-pro": {
                "id": "deepseek-v4-pro", "provider": "deepseek",
                "desc": "DeepSeek V4 Pro (0813) - flagship reasoning model",
                "color": "\033[92m", "vision": False, "reasoning": True,
                "effort": _LEGACY_EFFORT_DEEPSEEK,
            },
        },
    },
    "openai": {
        "provider": {
            "base_url": "https://api.openai.com/v1/chat/completions",
            "api_key_env": "OPENAI_API_KEY",
            "label": "OpenAI",
            "api_format": "openai",
        },
        "models": {
            "gpt-6-astra": {
                "id": "gpt-6-astra", "provider": "openai",
                "api_format": "responses",
                "desc": "OpenAI GPT-6 Astra - flagship for complex reasoning and coding",
                "color": "\033[97m", "vision": True, "reasoning": False,
                "effort": _LEGACY_EFFORT_GPT6,
            },
            "gpt-6.1-sol": {
                "id": "gpt-6.1-sol", "provider": "openai",
                "api_format": "responses",
                "desc": "OpenAI GPT-6.1 Sol - balance of intelligence and cost",
                "color": "\033[37m", "vision": True, "reasoning": False,
                "effort": _LEGACY_EFFORT_GPT6,
            },
            "gpt-6-luna": {
                "id": "gpt-6-luna", "provider": "openai",
                "api_format": "responses",
                "desc": "OpenAI GPT-6 Luna - cost-sensitive, high-volume work",
                "color": "\033[36m", "vision": True, "reasoning": False,
                "effort": _LEGACY_EFFORT_GPT6_LUNA,
            },
            "gpt-5.5": {
                "id": "gpt-5.5", "provider": "openai",
                "desc": "OpenAI GPT-5.5 - complex reasoning and coding",
                "color": "\033[97m", "vision": True, "reasoning": False,
                "effort": _LEGACY_EFFORT_GPT5,
            },
            "gpt-5.4": {
                "id": "gpt-5.4", "provider": "openai",
                "desc": "OpenAI GPT-5.4 - coding and professional work",
                "color": "\033[37m", "vision": True, "reasoning": False,
                "effort": _LEGACY_EFFORT_GPT5,
            },
            "gpt-5.4-mini": {
                "id": "gpt-5.4-mini", "provider": "openai",
                "desc": "OpenAI GPT-5.4 Mini - low-latency and low-cost",
                "color": "\033[36m", "vision": True, "reasoning": False,
                "effort": _LEGACY_EFFORT_GPT5,
            },
            "gpt-5.4-nano": {
                "id": "gpt-5.4-nano", "provider": "openai",
                "desc": "OpenAI GPT-5.4 Nano - lowest-cost; shuts down 2027-04-01",
                "color": "\033[90m", "vision": True, "reasoning": False,
                "effort": _LEGACY_EFFORT_GPT5,
            },
            "gpt-4o": {
                "id": "gpt-4o", "provider": "openai",
                "desc": "OpenAI GPT-4o - vision and multimodal",
                "color": "\033[97m", "vision": True, "reasoning": False,
            },
            "gpt-4.1": {
                "id": "gpt-4.1", "provider": "openai",
                "desc": "OpenAI GPT-4.1 - legacy; 2025-04-14 snapshot shuts down 2027-01-14",
                "color": "\033[37m", "vision": False, "reasoning": False,
            },
            "o3": {
                "id": "o3", "provider": "openai",
                "desc": "OpenAI o3 - legacy; 2025-04-16 snapshot shuts down 2026-12-11",
                "color": "\033[96m", "vision": False, "reasoning": False,
                "effort": _LEGACY_EFFORT_O_SERIES,
            },
        },
    },
    "anthropic": {
        "provider": {
            "base_url": "https://api.anthropic.com/v1/messages",
            "api_key_env": "ANTHROPIC_API_KEY",
            "label": "Anthropic (Claude)",
            "api_format": "anthropic",
        },
        "models": {
            "claude-fable": {
                "id": "claude-fable-5-1", "provider": "anthropic",
                "desc": "Claude Fable 5.1 - demanding reasoning, long-horizon agentic work",
                "color": "\033[95m", "vision": True, "reasoning": False,
            },
            "claude-opus": {
                "id": "claude-opus-5-5", "provider": "anthropic",
                "desc": "Claude Opus 5.5 - long-running agentic coding and knowledge work",
                "color": "\033[95m", "vision": True, "reasoning": False,
            },
            "claude-sonnet": {
                "id": "claude-sonnet-5-5", "provider": "anthropic",
                "desc": "Claude Sonnet 5.5 - best balance of speed and intelligence",
                "color": "\033[95m", "vision": True, "reasoning": False,
            },
            "claude-haiku": {
                "id": "claude-haiku-5-5", "provider": "anthropic",
                "desc": "Claude Haiku 5.5 - fastest, high-volume tasks",
                "color": "\033[35m", "vision": True, "reasoning": False,
            },
        },
    },
}
_LEGACY_MIGRATION_MARKER = "legacy_preset_migration"
NON_CHAT_MODEL_KEYWORDS = {
    "embedding",
    "embed",
    "rerank",
    "tts",
    "whisper",
    "moderation",
    "davinci",
    "babbage",
    "image",
    "dall-e",
    "dalle",
    "audio",
    "video",
    "realtime",
    "transcribe",
    "transcription",
    "speech",
    "sora",
}
LEGACY_MODEL_KEYWORDS = ("instruct", "babbage", "davinci", "curie", "ada", "legacy")
_CUSTOM_PROVIDER_ALLOWED_SCHEMES = {"http", "https"}
_providers_initialized = False
_PROVIDER_STORE_LOCK = RLock()


def _warn_custom_provider_json(action: str, exc: Exception) -> None:
    try:
        from core.logger import logger
        logger.warning(
            f"Failed to {action} custom_providers.json ({{}}): {{!r}}",
            CUSTOM_PROVIDERS_PATH,
            exc,
        )
    except Exception:
        pass


def _read_custom_provider_json(
    default: dict,
    *,
    action: str,
    allow_replacement: bool,
) -> dict | None:
    if not CUSTOM_PROVIDERS_PATH.exists():
        return default
    try:
        return json.loads(CUSTOM_PROVIDERS_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        _warn_custom_provider_json(action, exc)
        if allow_replacement:
            return default
        return None


def _ensure_providers_initialized() -> None:
    if not _providers_initialized:
        init_providers()


def is_chat_model_candidate(model_id: str) -> bool:
    """Return whether a discovered model id is suitable for chat completions."""
    ml = str(model_id).lower()
    if any(noise in ml for noise in NON_CHAT_MODEL_KEYWORDS):
        return False
    if any(legacy in ml for legacy in LEGACY_MODEL_KEYWORDS):
        return False
    return True


def _alias_prefix(provider_name: str) -> str:
    prefix = "".join(
        ch if ch.isalnum() or ch in "._-" else "-"
        for ch in str(provider_name).strip()
    ).strip("-")
    return prefix or "custom"


def custom_model_alias(
    provider_name: str,
    model_id: str,
    alias: str | None = None,
    *,
    force_prefix: bool = False,
) -> str:
    """Return a custom model alias that cannot hide or be hidden by built-ins."""
    raw_alias = str(alias or model_id).strip()
    raw_model_id = str(model_id or raw_alias).strip()
    if not force_prefix and raw_alias not in BUILTIN_MODEL_ALIASES:
        return raw_alias
    return f"{_alias_prefix(provider_name)}:{raw_model_id or raw_alias}"


def _provider_active_from_data(name: str, prov_cfg: dict | None, data: dict) -> bool:
    if name in ALWAYS_ACTIVE_PROVIDERS:
        return True
    states = data.get("provider_states", {})
    state = states.get(name, {}) if isinstance(states, dict) else {}
    if isinstance(state, dict) and "active" in state:
        return bool(state.get("active"))
    if prov_cfg and "active" in prov_cfg:
        return bool(prov_cfg.get("active"))
    return False


def is_provider_active(name: str) -> bool:
    """Return whether a provider's models should be visible in /model."""
    _ensure_providers_initialized()
    if name in ALWAYS_ACTIVE_PROVIDERS:
        return True
    with _PROVIDER_STORE_LOCK:
        return bool(PROVIDERS.get(name, {}).get("active", False))


def set_provider_active(name: str, active: bool) -> bool:
    """Persist a provider's active flag."""
    with _PROVIDER_STORE_LOCK:
        if name not in PROVIDERS:
            return False
        if name in ALWAYS_ACTIVE_PROVIDERS and not active:
            PROVIDERS[name]["active"] = True
            return False

    CUSTOM_PROVIDERS_PATH.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {"providers": {}, "models": {}, "provider_states": {}}
    loaded = _read_custom_provider_json(
        data,
        action="update provider state in",
        allow_replacement=False,
    )
    if loaded is None:
        return False
    data = loaded
    data.setdefault("providers", {})
    data.setdefault("models", {})
    data.setdefault("provider_states", {})
    data["provider_states"][name] = {"active": bool(active)}
    atomic_write_text(CUSTOM_PROVIDERS_PATH, json.dumps(data, ensure_ascii=False, indent=2))
    with _PROVIDER_STORE_LOCK:
        PROVIDERS[name]["active"] = bool(active) or name in ALWAYS_ACTIVE_PROVIDERS
    return True


def _set_custom_provider_flag(name: str, key: str, enabled: bool, *, action: str) -> bool:
    """Persist one boolean capability flag on an existing custom provider entry.

    The flag lands in ``custom_providers.json``, where
    ``_validated_custom_provider_data`` requires *every* entry to carry a valid
    ``base_url`` and an ``api_key_env``, and ``load_custom_providers`` abandons
    the whole file on the first failure -- so one incomplete entry discards
    every other custom provider, every custom model, and all persisted
    activation state on the next start.  That is why a flag can only be set on a
    custom provider that already exists on disk, never created:

    * a built-in name is refused.  ``setdefault`` used to build a bare
      ``{"reasoning_effort": true}`` entry for one and reported success, which
      silently destroyed the user's configuration.  A shadowing custom entry is
      not an escape hatch either: the loader skips any provider whose name is a
      built-in, so the write could never have taken effect;
    * the entry must already carry ``base_url`` and ``api_key_env``.

    Both guards are pinned separately in ``tests/test_provider_commands.py``
    (and ``tests/test_plan_protocol.py``): either one alone covers the ordinary
    case, so a test that exercises only one would let the other rot.
    """
    with _PROVIDER_STORE_LOCK:
        if name not in PROVIDERS:
            return False
    if name in BUILTIN_PROVIDER_NAMES:
        return False

    CUSTOM_PROVIDERS_PATH.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {"providers": {}, "models": {}, "provider_states": {}}
    loaded = _read_custom_provider_json(
        data,
        action=action,
        allow_replacement=False,
    )
    if loaded is None:
        return False
    data = loaded
    providers = data.setdefault("providers", {})
    data.setdefault("models", {})
    data.setdefault("provider_states", {})
    entry = providers.get(name) if isinstance(providers, dict) else None
    if not isinstance(entry, dict) or not entry.get("base_url") or not entry.get("api_key_env"):
        # Never mint a partial entry: the whole file would be rejected next load.
        return False
    entry[key] = bool(enabled)
    atomic_write_text(CUSTOM_PROVIDERS_PATH, json.dumps(data, ensure_ascii=False, indent=2))
    with _PROVIDER_STORE_LOCK:
        PROVIDERS[name][key] = bool(enabled)
    return True


def set_provider_reasoning_effort(name: str, enabled: bool) -> bool:
    """Persist whether a provider's models accept ``reasoning_effort``.

    Off by default for every custom provider.  The field is only sent when a
    model declares it or the user turns it on here, so a relay that rejects
    the parameter cannot turn an effort change into a 400 the user did not
    ask for.  Built-in models declare their own capability and are unaffected,
    which is why a built-in name is refused (see ``_set_custom_provider_flag``).
    """
    return _set_custom_provider_flag(
        name, "reasoning_effort", enabled, action="update reasoning-effort support in"
    )


def set_provider_plan_protocol(name: str, enabled: bool) -> bool:
    """Persist whether a custom provider's models are asked to write a ``<plan>``.

    On by default (an absent key means on), so every existing provider keeps
    today's prompt.  Turning it off removes the Execution Protocol section from
    the system prompt and stops the plan guard from flagging tool calls made
    without a plan (``core/plan_protocol.py``): a model that treats writing the
    plan as the action it was asked for answers a request with a plan and no
    tool call.  The unknown key is carried through ``_validated_custom_provider_data``
    untouched, so a release that predates it still loads the file.  Built-in
    providers always keep the protocol, which is why a built-in name is refused
    (see ``_set_custom_provider_flag``).
    """
    return _set_custom_provider_flag(
        name, "plan_protocol", enabled, action="update plan-protocol support in"
    )


def provider_supports_reasoning_effort(name: str) -> bool:
    """Return whether a provider opted into sending ``reasoning_effort``."""
    return bool((PROVIDERS.get(name) or {}).get("reasoning_effort"))


def provider_plan_protocol(name: str) -> bool:
    """Return whether a provider's models are asked to write a ``<plan>``.

    Built-in providers always are.  For a custom one only a literal ``false``
    in ``custom_providers.json`` turns it off: a missing key, ``true`` or a
    value of any other type (a hand edit such as ``"off"`` or ``0``) leaves the
    protocol on, which is today's behaviour and the safe reading of a typo.
    """
    if name in BUILTIN_PROVIDER_NAMES:
        return True
    return (PROVIDERS.get(name) or {}).get("plan_protocol", True) is not False


# ════════════════════════════════════════════════════════════════════
# Provider store interface.
#
# Single mutation/read surface over the PROVIDERS / MODELS global tables.
# Provider commands, the provider TUI, and runtime code register/remove and
# read through these helpers rather than mutating the globals directly. The
# globals remain the backing store for backward-compatible imports.
# ════════════════════════════════════════════════════════════════════

def register_provider(name: str, cfg: dict) -> None:
    """Register or replace a provider config in the live provider table."""
    if not name:
        return
    with _PROVIDER_STORE_LOCK:
        PROVIDERS[name] = cfg


def remove_provider(name: str) -> dict | None:
    """Remove a provider from the live table, returning its config if present."""
    with _PROVIDER_STORE_LOCK:
        return PROVIDERS.pop(name, None)


def register_model(alias: str, cfg: dict) -> None:
    """Register or replace a model config in the live model table."""
    if not alias:
        return
    with _PROVIDER_STORE_LOCK:
        MODELS[alias] = cfg


def remove_model(alias: str) -> dict | None:
    """Remove a model from the live table, returning its config if present."""
    with _PROVIDER_STORE_LOCK:
        return MODELS.pop(alias, None)


def remove_models_for_provider(provider_name: str) -> list[str]:
    """Remove all models owned by a provider. Return the removed aliases."""
    with _PROVIDER_STORE_LOCK:
        removed = [a for a, m in list(MODELS.items()) if m.get("provider") == provider_name]
        for alias in removed:
            MODELS.pop(alias, None)
    return removed


def provider_snapshot() -> dict[str, dict]:
    """Return a detached copy of the provider table for consistent reads."""
    _ensure_providers_initialized()
    with _PROVIDER_STORE_LOCK:
        return {name: dict(cfg) for name, cfg in PROVIDERS.items()}


def model_snapshot() -> dict[str, dict]:
    """Return a detached copy of the model table for consistent reads."""
    _ensure_providers_initialized()
    with _PROVIDER_STORE_LOCK:
        return {alias: dict(cfg) for alias, cfg in MODELS.items()}


def _normalise_custom_model_entries(
    provider_name: str,
    models_cfg: dict,
    existing_models: dict | None = None,
) -> dict:
    normalised: dict = {}
    existing_models = existing_models or {}
    for alias, model in models_cfg.items():
        if not isinstance(model, dict):
            continue
        model_copy = dict(model)
        model_copy.setdefault("id", alias)
        model_provider = model_copy.get("provider") or provider_name
        model_copy["provider"] = model_provider
        model_id = str(model_copy.get("id") or alias)
        if not is_chat_model_candidate(model_id):
            continue
        resolved_alias = custom_model_alias(model_provider, model_id, str(alias))
        existing_owner = existing_models.get(resolved_alias, {}).get("provider")
        if existing_owner and existing_owner != model_provider:
            resolved_alias = custom_model_alias(
                model_provider,
                model_id,
                str(alias),
                force_prefix=True,
            )
        normalised[resolved_alias] = model_copy
    return normalised


def _normalize_url(raw: str, api_format: str = "openai") -> str:
    """Ensure base_url ends with the correct chat endpoint path.

    A base URL that already carries a known endpoint suffix is returned
    unchanged, so a provider configured with a fully-qualified endpoint keeps
    exactly that URL. Otherwise the format's registered suffix is appended.
    """
    raw = raw.rstrip("/")
    if any(raw.endswith(spec.path_suffix) for spec in FORMAT_SPECS.values()):
        return raw
    suffix = endpoint_suffix(api_format)
    if raw.endswith("/v1"):
        return raw + suffix
    return raw + "/v1" + suffix


def _validate_base_url(raw: str) -> str:
    parsed = urlparse(str(raw).strip())
    if parsed.scheme not in _CUSTOM_PROVIDER_ALLOWED_SCHEMES:
        raise ValueError(
            f"unsupported provider base_url scheme '{parsed.scheme or '(missing)'}'; "
            "only http:// and https:// are allowed"
        )
    if not parsed.netloc:
        raise ValueError("provider base_url must include a network location")
    return str(raw).strip()


def _validated_custom_provider_data(data: dict) -> tuple[dict, dict]:
    providers = data.get("providers", {})
    models = data.get("models", {})
    if not isinstance(providers, dict):
        raise ValueError("custom providers file: 'providers' must be an object")
    if not isinstance(models, dict):
        raise ValueError("custom providers file: 'models' must be an object")
    provider_states = data.get("provider_states", {})
    if provider_states is not None and not isinstance(provider_states, dict):
        raise ValueError("custom providers file: 'provider_states' must be an object")

    validated_providers: dict = {}
    for name, prov in providers.items():
        if not isinstance(prov, dict):
            raise ValueError(f"provider '{name}' must be an object")
        base_url = _validate_base_url(prov.get("base_url", ""))
        api_key_env = str(prov.get("api_key_env", "")).strip()
        try:
            api_format = normalize_api_format(prov.get("api_format", "openai"))
        except ValueError as exc:
            raise ValueError(f"provider '{name}' has unsupported api_format {exc}") from exc
        try:
            auth = normalize_auth(prov.get("auth", "auto"))
        except ValueError as exc:
            raise ValueError(f"provider '{name}' has unsupported auth {exc}") from exc
        if not api_key_env:
            raise ValueError(f"provider '{name}' must declare api_key_env")
        validated_providers[name] = {
            **prov,
            "base_url": base_url,
            "api_key_env": api_key_env,
            "api_format": api_format,
            "auth": auth,
        }

    validated_models: dict = {}
    for alias, model in models.items():
        if not isinstance(model, dict):
            raise ValueError(f"model '{alias}' must be an object")
        validated_models[alias] = dict(model)

    return validated_providers, validated_models


def init_providers(force: bool = False) -> None:
    global _providers_initialized
    if _providers_initialized and not force:
        return
    load_custom_providers()
    _providers_initialized = True


def models_url_from_base_url(raw: str) -> str:
    """Return the provider's OpenAI-compatible model-list endpoint."""
    from urllib.parse import urlparse, urlunparse

    parsed = urlparse(raw.strip().rstrip("/"))
    path = parsed.path.rstrip("/")
    if path.endswith("/v1/models"):
        models_path = path
    else:
        for spec in FORMAT_SPECS.values():
            if path.endswith(spec.path_suffix):
                path = path[: -len(spec.path_suffix)]
                break
        if path.endswith("/v1"):
            path = path[: -len("/v1")]
        models_path = f"{path}/v1/models" if path else "/v1/models"
    return urlunparse((parsed.scheme, parsed.netloc, models_path, "", "", ""))


_FAST_KEYWORDS = {"flash", "haiku", "mini", "turbo", "lite"}


def is_fast_model(model_alias: str) -> bool:
    """Return True if the model id contains a fast-tier keyword."""
    _ensure_providers_initialized()
    mid = MODELS.get(model_alias, {}).get("id", model_alias).lower()
    return any(k in mid for k in _FAST_KEYWORDS)


def find_fast_peer(model_alias: str) -> str | None:
    """
    Given a pro-tier model alias, return the alias of a fast-tier model
    from the same provider that has a valid API key.
    Returns None if no fast peer is found.
    """
    _ensure_providers_initialized()
    m = MODELS.get(model_alias)
    if not m:
        return None
    provider = m.get("provider", "")
    if not is_provider_active(provider):
        return None
    for alias, cfg in MODELS.items():
        if cfg.get("provider") != provider:
            continue
        if not is_provider_active(cfg.get("provider", "")):
            continue
        if not is_fast_model(alias):
            continue
        ok, _ = validate_api_key(alias)
        if ok:
            return alias
    return None


def _model_api_format(model: dict, prov: dict) -> str:
    """Return the wire format for one model: its own override, else the provider's.

    A model may declare ``api_format`` when its provider serves it only on a
    different protocol, e.g. OpenAI models whose tool calling exists only on
    the Responses API. An unknown value raises instead of falling back.
    """
    override = model.get("api_format")
    if override:
        return normalize_api_format(override)
    return prov.get("api_format", "openai")


def _model_endpoint(model: dict, prov: dict) -> tuple[str, str]:
    """Return (endpoint_url, api_format) for a model on its provider.

    When a model overrides the provider format, the provider's known endpoint
    suffix is swapped for the model's, so ``.../v1/chat/completions`` becomes
    ``.../v1/responses`` instead of being returned unchanged.
    """
    fmt = _model_api_format(model, prov)
    base = str(prov["base_url"]).rstrip("/")
    if model.get("api_format"):
        for spec in FORMAT_SPECS.values():
            if base.endswith(spec.path_suffix):
                base = base[: -len(spec.path_suffix)]
                break
    return _normalize_url(base, fmt), fmt


def default_model_alias() -> str:
    """Return the first active configured model alias, or empty string if none."""
    _ensure_providers_initialized()
    if DEFAULT_MODEL and DEFAULT_MODEL in MODELS:
        return DEFAULT_MODEL
    for alias, cfg in MODELS.items():
        if is_provider_active(cfg.get("provider", "")):
            return alias
    return next(iter(MODELS), "")


def resolve_model_alias(model_alias: str) -> str:
    """Return the alias a request for *model_alias* will actually use.

    A known alias resolves to itself.  An unknown alias (for example a
    pre-0.5 preset alias such as ``ds-v4-flash`` on an install that only has
    a custom provider) falls back *completely* to the default configured
    model, so endpoint, key, and wire model id always come from the same
    model.  With nothing configured the input is returned unchanged and the
    caller's empty-config error path applies.
    """
    _ensure_providers_initialized()
    if model_alias in MODELS:
        return model_alias
    return default_model_alias() or model_alias


def _resolve_model_and_provider(model_alias: str) -> tuple[dict | None, dict | None]:
    """Resolve (model_cfg, provider_cfg) without crashing when no providers are configured."""
    resolved = resolve_model_alias(model_alias)
    m = MODELS.get(resolved)
    if m is None:
        return None, None
    # Never substitute an unrelated provider: a model whose provider is not
    # configured is unusable, not a reason to send its id elsewhere.
    prov = PROVIDERS.get(m.get("provider", ""))
    return m, prov


def get_api_config(model_alias: str) -> tuple[str, str]:
    """Return (base_url, api_key). Keys are read from environment variables."""
    m, prov = _resolve_model_and_provider(model_alias)
    if not m or not prov:
        return "", ""
    key = os.getenv(prov.get("api_key_env", ""), "")
    url, _ = _model_endpoint(m, prov)
    return url, key


def get_api_format(model_alias: str) -> str:
    """Return the model's wire protocol: 'openai', 'anthropic' or 'responses'."""
    m, prov = _resolve_model_and_provider(model_alias)
    if not m or not prov:
        return "openai"
    return _model_api_format(m, prov)


def get_provider_auth(model_alias: str) -> str:
    """Return the model's auth scheme: 'auto', 'bearer', 'x_api_key' or 'both'."""
    _, prov = _resolve_model_and_provider(model_alias)
    if not prov:
        return "auto"
    return prov.get("auth", "auto")


def get_provider_config(model_alias: str) -> dict:
    """Return the full provider configuration dictionary."""
    m, prov = _resolve_model_and_provider(model_alias)
    if not m or not prov:
        return {
            "base_url": "",
            "api_key": "",
            "api_format": "openai",
            "auth": "auto",
            "label": "",
        }
    key = os.getenv(prov.get("api_key_env", ""), "")
    url, fmt = _model_endpoint(m, prov)
    return {
        "base_url":   url,
        "api_key":    key,
        "api_format": fmt,
        "auth":       prov.get("auth", "auto"),
        "label":      prov.get("label", ""),
    }


def validate_api_key(model_alias: str) -> tuple[bool, str]:
    """Check whether the model's key is configured. Return (ok, missing_env_var)."""
    m, prov = _resolve_model_and_provider(model_alias)
    if not m or not prov:
        return False, ""
    env_var = prov.get("api_key_env", "")
    key = os.getenv(env_var, "") if env_var else ""
    if not key:
        return False, env_var
    return True, ""


def list_configured_models() -> list[str]:
    """Return all model aliases whose provider keys are configured."""
    return [
        alias
        for alias, cfg in model_snapshot().items()
        if is_provider_active(cfg.get("provider", "")) and validate_api_key(alias)[0]
    ]


def get_best_vision_model() -> tuple[str | None, str | None, str | None]:
    """Return the first configured vision model by priority, then any active vision model."""
    _ensure_providers_initialized()
    candidates = list(VISION_PRIORITY) + [
        alias for alias in MODELS if alias not in VISION_PRIORITY
    ]
    for alias in candidates:
        m = MODELS.get(alias)
        if not m or not m.get("vision"):
            continue
        if not is_provider_active(m.get("provider", "")):
            continue
        url, key = get_api_config(alias)
        if key:
            return alias, url, key
    return None, None, None


def list_vision_models() -> list[str]:
    """Return all model aliases marked with vision=True."""
    return [alias for alias, m in model_snapshot().items() if m.get("vision")]


def _legacy_key_present(env_var: str) -> bool:
    value = os.getenv(env_var, "").strip()
    return bool(value) and value != "YOUR_API_KEY_HERE"


def _migrate_legacy_preset_providers(data: dict) -> dict | None:
    """Migrate a preset-only legacy install to explicit custom providers.

    Runs only when no custom provider is configured yet and at least one
    legacy preset key (DEEPSEEK/OPENAI/ANTHROPIC_API_KEY, from .env or the
    process environment) is present.  Existing custom configuration is never
    touched, and a marker in the written file makes the migration one-time:
    deleting a migrated provider later does not resurrect it.  Returns the
    new file content, or None when no migration applies.
    """
    providers = data.get("providers", {})
    if isinstance(providers, dict) and providers:
        return None
    if _LEGACY_MIGRATION_MARKER in data:
        return None
    detected = [
        name
        for name, template in _LEGACY_PRESET_PROVIDERS.items()
        if _legacy_key_present(template["provider"]["api_key_env"])
    ]
    if not detected:
        return None

    migrated: dict = {
        "providers": {},
        "models": dict(data.get("models", {})) if isinstance(data.get("models"), dict) else {},
        "provider_states": (
            dict(data.get("provider_states", {}))
            if isinstance(data.get("provider_states"), dict)
            else {}
        ),
    }
    for name in detected:
        template = _LEGACY_PRESET_PROVIDERS[name]
        migrated["providers"][name] = {**template["provider"], "active": True}
        migrated["provider_states"][name] = {"active": True}
        for alias, model in template["models"].items():
            if alias not in migrated["models"]:
                migrated["models"][alias] = {
                    key: (dict(value) if isinstance(value, dict) else value)
                    for key, value in model.items()
                }
    migrated[_LEGACY_MIGRATION_MARKER] = {"version": 1, "migrated": detected}

    CUSTOM_PROVIDERS_PATH.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        CUSTOM_PROVIDERS_PATH, json.dumps(migrated, ensure_ascii=False, indent=2)
    )
    message = (
        "Migrated legacy preset provider(s) "
        + ", ".join(detected)
        + f" to {CUSTOM_PROVIDERS_PATH}; bundled presets were removed, "
        "your existing API key(s) keep working."
    )
    try:
        from core.logger import logger
        logger.info(message)
    except Exception:
        pass
    # stderr, never stdout: --json output must stay machine-readable.
    print(f"  {message}", file=sys.stderr)
    return migrated


def load_custom_providers() -> None:
    """Load custom providers from custom_providers.json into PROVIDERS/MODELS."""
    # Reload .env so keys added after startup (e.g. via wizard) are available.
    # The .env lives next to custom_providers.json (both in PAWNLOGIC_HOME);
    # deriving it from the JSON path keeps isolated homes self-contained.
    try:
        from dotenv import load_dotenv
        _env = CUSTOM_PROVIDERS_PATH.parent / ".env"
        if _env.exists():
            load_dotenv(_env, override=True)
    except ImportError:
        pass
    if not CUSTOM_PROVIDERS_PATH.exists() and _migrate_legacy_preset_providers({}) is None:
        with _PROVIDER_STORE_LOCK:
            for name, prov in PROVIDERS.items():
                prov["active"] = name in ALWAYS_ACTIVE_PROVIDERS
            for name in list(PROVIDERS):
                if name not in BUILTIN_PROVIDER_NAMES:
                    del PROVIDERS[name]
            for alias in list(MODELS):
                if alias not in BUILTIN_MODEL_ALIASES:
                    del MODELS[alias]
        return
    try:
        data = json.loads(CUSTOM_PROVIDERS_PATH.read_text(encoding="utf-8"))
        custom_providers, custom_models = _validated_custom_provider_data(data)
        if not custom_providers:
            migrated = _migrate_legacy_preset_providers(data)
            if migrated is not None:
                data = migrated
                custom_providers, custom_models = _validated_custom_provider_data(data)
    except Exception as exc:
        _warn_custom_provider_json("load", exc)
        return
    with _PROVIDER_STORE_LOCK:
        for name, prov in PROVIDERS.items():
            prov["active"] = _provider_active_from_data(name, prov, data)
        for name in list(PROVIDERS):
            if name not in BUILTIN_PROVIDER_NAMES and name not in custom_providers:
                del PROVIDERS[name]
        for alias in list(MODELS):
            if alias not in BUILTIN_MODEL_ALIASES:
                del MODELS[alias]
        for name, prov in custom_providers.items():
            if name in BUILTIN_PROVIDER_NAMES:
                continue
            prov.setdefault("api_format", "openai")
            prov["active"] = _provider_active_from_data(name, prov, data)
            PROVIDERS[name] = prov
        normalised_models: dict = {}
        for name in custom_providers:
            normalised_models.update(
                _normalise_custom_model_entries(
                    name,
                    {
                        alias: model
                        for alias, model in custom_models.items()
                        if isinstance(model, dict) and model.get("provider") == name
                    },
                    normalised_models,
                )
            )
        for alias, model in normalised_models.items():
            if alias in BUILTIN_MODEL_ALIASES:
                continue
            model.setdefault("desc", CUSTOM_MODEL_DESC)
            model.setdefault("color", "\033[37m")
            model.setdefault("vision", False)
            MODELS[alias] = model


def save_custom_provider(
    name: str,
    prov_cfg: dict,
    models_cfg: dict,
    *,
    replace_models: bool = False,
) -> None:
    """Persist a custom provider to custom_providers.json without storing keys."""
    CUSTOM_PROVIDERS_PATH.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {"providers": {}, "models": {}}
    data = _read_custom_provider_json(
        data,
        action="read before saving",
        allow_replacement=True,
    ) or data
    data.setdefault("providers", {})
    data.setdefault("models", {})
    data.setdefault("provider_states", {})
    prov_cfg = dict(prov_cfg)
    prov_cfg["base_url"] = _validate_base_url(prov_cfg.get("base_url", ""))
    prov_cfg["active"] = _provider_active_from_data(name, prov_cfg, data)
    data["providers"][name] = prov_cfg
    if replace_models:
        data["models"] = {
            alias: model
            for alias, model in data.get("models", {}).items()
            if model.get("provider") != name
        }
    data["models"].update(
        _normalise_custom_model_entries(name, models_cfg, data.get("models", {}))
    )
    atomic_write_text(CUSTOM_PROVIDERS_PATH, json.dumps(data, ensure_ascii=False, indent=2))


def remove_custom_provider(name: str) -> bool:
    """Remove a custom provider from the JSON file. Return whether it changed."""
    if not CUSTOM_PROVIDERS_PATH.exists():
        return False
    data = _read_custom_provider_json(
        {},
        action="read before removing from",
        allow_replacement=False,
    )
    if data is None:
        return False
    if name not in data.get("providers", {}):
        return False
    del data["providers"][name]
    data.get("provider_states", {}).pop(name, None)
    to_remove = [a for a, m in data.get("models", {}).items()
                 if m.get("provider") == name]
    for a in to_remove:
        del data["models"][a]
    atomic_write_text(CUSTOM_PROVIDERS_PATH, json.dumps(data, ensure_ascii=False, indent=2))
    return True
