"""
config/__init__.py - backward-compatible import entry point.

External code can keep using `from config import X` or `import config; config.X`.
"""
from .providers import (
    PROVIDERS, MODELS, DEFAULT_MODEL, VISION_PRIORITY, default_model_alias,
    resolve_model_alias,
    NAMING_MODEL_CHAIN, CUSTOM_PROVIDERS_PATH,
    get_api_config, get_api_format, get_provider_config,
    validate_api_key, list_configured_models,
    get_best_vision_model, list_vision_models,
    load_custom_providers, init_providers, save_custom_provider, remove_custom_provider,
    is_fast_model, find_fast_peer, models_url_from_base_url,
    custom_model_alias, is_chat_model_candidate,
    is_provider_active, set_provider_active,
)
from .tiers import (
    TIER_LOW, TIER_MID, TIER_DEEP, TIER_MAX, TIER_ULTRA,
    EFFORT_LEVELS, DEFAULT_EFFORT_LEVEL, EFFORT_PRESETS, EFFORT_WIRE_VALUES,
    is_effort_level, effort_preset, effort_options, effort_delivery,
    infer_effort_level,
)
from .security import (
    READ_BLACKLIST, WRITE_BLACKLIST, DANGEROUS_PATTERNS,
    smart_truncate, user_friendly_error, scrub_sensitive_env,
)
from .sandbox import SANDBOX_LANGS, BROWSER_CONFIG, USER_AGENTS
from .phases import AGENT_PHASES
from .modes import (
    BUILTIN_MODE_PROFILES, DEFAULT_MODE, SHARED_SKILL_PACKS,
    ModeConfigError, ModeProfile, available_mode_names,
    current_mode_name, current_mode_profile, get_mode_profile,
    initialize_mode, load_mode_profiles, switch_mode,
)
from .paths import (
    VERSION, PAWNLOGIC_HOME, SESSIONS_DIR, DB_PATH, GLOBAL_SKILLS_PATH,
    SKILLS_DIR, SKILLS_ENABLED_PATH, LOG_DIR, WORKSPACE_DIR, WORKSPACE_ROOT,
)

__all__ = [
    "PROVIDERS", "MODELS", "DEFAULT_MODEL", "VISION_PRIORITY", "default_model_alias",
    "resolve_model_alias",
    "NAMING_MODEL_CHAIN", "CUSTOM_PROVIDERS_PATH",
    "get_api_config", "get_api_format", "get_provider_config",
    "validate_api_key", "list_configured_models",
    "get_best_vision_model", "list_vision_models",
    "load_custom_providers", "init_providers", "save_custom_provider", "remove_custom_provider",
    "is_fast_model", "find_fast_peer", "models_url_from_base_url",
    "custom_model_alias", "is_chat_model_candidate",
    "is_provider_active", "set_provider_active",
    "TIER_LOW", "TIER_MID", "TIER_DEEP", "TIER_MAX", "TIER_ULTRA",
    "EFFORT_LEVELS", "DEFAULT_EFFORT_LEVEL", "EFFORT_PRESETS", "EFFORT_WIRE_VALUES",
    "is_effort_level", "effort_preset", "effort_options", "effort_delivery",
    "infer_effort_level",
    "READ_BLACKLIST", "WRITE_BLACKLIST", "DANGEROUS_PATTERNS",
    "smart_truncate", "user_friendly_error", "scrub_sensitive_env",
    "SANDBOX_LANGS", "BROWSER_CONFIG", "USER_AGENTS",
    "AGENT_PHASES",
    "BUILTIN_MODE_PROFILES", "DEFAULT_MODE", "SHARED_SKILL_PACKS",
    "ModeConfigError", "ModeProfile", "available_mode_names",
    "current_mode_name", "current_mode_profile", "get_mode_profile",
    "initialize_mode", "load_mode_profiles", "switch_mode",
    "VERSION", "PAWNLOGIC_HOME", "SESSIONS_DIR", "DB_PATH", "GLOBAL_SKILLS_PATH",
    "SKILLS_DIR", "SKILLS_ENABLED_PATH", "LOG_DIR", "WORKSPACE_DIR", "WORKSPACE_ROOT",
    "DYNAMIC_CONFIG", "USER_MODE", "QUIET_MODE",
]

# Backward compatibility: DYNAMIC_CONFIG.
# This mutable dict is changed at runtime by effort commands such as /mid
# and /effort. Keep it here for existing `from config import DYNAMIC_CONFIG`
# imports. The seed is the default effort preset, so a fresh session starts on
# a rung that carries its own `effort_level` instead of an unlabelled tier.
DYNAMIC_CONFIG: dict = effort_preset(DEFAULT_EFFORT_LEVEL)
try:
    from core.state import bind_dynamic_config
    bind_dynamic_config(DYNAMIC_CONFIG)
except Exception:
    pass

# Backward compatibility: USER_MODE / QUIET_MODE.
# These flags are now managed by core.state. Module-level variables remain for
# older imports, but direct assignment here does not update core.state.state.
# New code should import `state` from core.state instead.
USER_MODE: bool = True
QUIET_MODE: bool = False
