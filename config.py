"""Application configuration and environment loading for the Browser AI Agent."""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Mapping, Optional, cast
from urllib.parse import urlparse

from dotenv import dotenv_values, load_dotenv

BASE_DIR = Path(__file__).resolve().parent

TrustMode = Literal["strict", "balanced", "readonly", "turbo"]
BrowserType = Literal["edge", "chrome", "chromium"]
SpeedProfile = Literal["fast", "normal", "careful"]

VALID_TRUST_MODES: tuple[str, ...] = ("strict", "balanced", "readonly", "turbo")
VALID_BROWSERS: tuple[str, ...] = ("edge", "chrome", "chromium")
VALID_SPEED_PROFILES: tuple[str, ...] = ("fast", "normal", "careful")
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"

DEFAULT_FAILOVER_ORDER: tuple[str, ...] = (
    "gemini",
    "groq",
    "openrouter",
    "openai",
    "ollama",
    "custom",
)

OPENAI_COMPAT_PRESETS: dict[str, tuple[str, str]] = {
    "groq": ("https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
    "openrouter": ("https://openrouter.ai/api/v1", "google/gemini-2.5-flash"),
    "openai": ("https://api.openai.com/v1", "gpt-4o-mini"),
    "ollama": ("http://localhost:11434/v1", "qwen2.5:14b"),
}

# (min_request_interval_sec, highlight_ms, action_slow_mo_ms, post_click_wait_ms, backoff_delays_sec)
SPEED_PROFILES: dict[str, tuple[float, int, int, int, tuple[int, ...]]] = {
    "fast": (1.0, 100, 0, 150, (3, 10, 25)),
    "normal": (2.5, 250, 50, 300, (5, 15, 30)),
    "careful": (5.0, 400, 150, 500, (15, 30, 60)),
}

_PLACEHOLDER_KEYS = {
    "",
    "your_gemini_api_key_here",
    "your_api_key_here",
    "replace_me",
    "changeme",
    "none",
}


class ConfigError(Exception):
    """Raised when configuration values or credentials are missing or invalid."""


@dataclass(frozen=True)
class LLMProviderConfig:
    """One configured LLM endpoint in the ordered failover chain."""

    provider: str
    model: str
    api_key: str = ""
    base_url: str = ""
    name: str = ""
    supports_json_mode: bool = True


@dataclass
class Settings:
    """Runtime settings for the personal browser AI agent."""

    gemini_api_key: str = ""
    gemini_model: str = DEFAULT_GEMINI_MODEL
    llm_providers: tuple[LLMProviderConfig, ...] = field(default_factory=tuple)
    default_browser: BrowserType = "edge"
    cdp_port: int = 9222
    cdp_url: str = ""
    trust_mode: TrustMode = "balanced"
    speed_profile: SpeedProfile = "fast"
    min_request_interval_sec: float = 1.0
    backoff_delays_sec: tuple[int, ...] = (3, 10, 25)
    max_steps: int = 150
    deep_dom_read: bool = True
    enable_alternative_strategies: bool = True
    reasoning_mode: bool = True
    max_snapshot_chars: int = 9000
    highlight_ms: int = 100
    action_slow_mo_ms: int = 0
    post_click_wait_ms: int = 150
    db_path: Path = BASE_DIR / "agent_memory.db"
    profiles_dir: Path = BASE_DIR / "profiles"
    exports_dir: Path = BASE_DIR / "exports"


def apply_speed_profile(settings: Settings, profile: SpeedProfile) -> None:
    """Apply a named speed preset to an existing Settings instance."""
    if profile not in SPEED_PROFILES:
        raise ConfigError(
            f"SPEED_PROFILE must be one of {VALID_SPEED_PROFILES}, got {profile!r}."
        )
    interval, highlight, slow_mo, post_wait, backoff = SPEED_PROFILES[profile]
    settings.speed_profile = profile
    settings.min_request_interval_sec = interval
    settings.highlight_ms = highlight
    settings.action_slow_mo_ms = slow_mo
    settings.post_click_wait_ms = post_wait
    settings.backoff_delays_sec = backoff


def _parse_int(raw: str, name: str, *, minimum: int = 1, maximum: Optional[int] = None) -> int:
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}.") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}.")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{name} must be <= {maximum}, got {value}.")
    return value


def _parse_float(raw: str, name: str, *, minimum: float = 0.0) -> float:
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}.") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}.")
    return value


def _parse_bool(raw: str, name: str) -> bool:
    val = raw.strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be a boolean (true/false), got {raw!r}.")


def load_settings(
    *,
    env: Optional[Mapping[str, str]] = None,
    env_file: Optional[Path] = None,
) -> Settings:
    """Load and validate settings from environment variables and optional .env file."""
    merged: dict[str, str] = {}

    if env is None:
        target_env_file = env_file if env_file is not None else (BASE_DIR / ".env")
        if target_env_file.exists():
            load_dotenv(dotenv_path=target_env_file, override=True)
        merged.update(os.environ)
    else:
        if env_file is not None and env_file.exists():
            for key, val in dotenv_values(env_file).items():
                if val is not None:
                    merged[key] = val
        merged.update({k: v for k, v in env.items() if v is not None})

    gemini_api_key = merged.get("GEMINI_API_KEY", "").strip()
    gemini_model = merged.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL

    raw_browser = merged.get("DEFAULT_BROWSER", "edge").strip().lower()
    if raw_browser not in VALID_BROWSERS:
        raise ConfigError(
            f"DEFAULT_BROWSER must be one of {VALID_BROWSERS}, got {raw_browser!r}."
        )

    raw_trust = merged.get("TRUST_MODE", "balanced").strip().lower()
    if raw_trust not in VALID_TRUST_MODES:
        raise ConfigError(
            f"TRUST_MODE must be one of {VALID_TRUST_MODES}, got {raw_trust!r}."
        )

    raw_speed = merged.get("SPEED_PROFILE", "fast").strip().lower()
    if raw_speed not in VALID_SPEED_PROFILES:
        raise ConfigError(
            f"SPEED_PROFILE must be one of {VALID_SPEED_PROFILES}, got {raw_speed!r}."
        )
    prof_interval, prof_highlight, prof_slow_mo, prof_post_wait, prof_backoff = SPEED_PROFILES[raw_speed]

    cdp_port = _parse_int(merged.get("CDP_PORT", "9222"), "CDP_PORT", minimum=1, maximum=65535)
    cdp_url = merged.get("CDP_URL", "").strip()
    if cdp_url:
        parsed_cdp = urlparse(cdp_url)
        if parsed_cdp.scheme.lower() not in {"http", "https", "ws", "wss"} or not parsed_cdp.netloc:
            raise ConfigError(
                f"CDP_URL must be a valid http/https/ws/wss URL (e.g. http://192.168.1.10:9222), got {cdp_url!r}."
            )
    min_interval = _parse_float(
        merged.get("MIN_REQUEST_INTERVAL_SEC", str(prof_interval)),
        "MIN_REQUEST_INTERVAL_SEC",
        minimum=0.0,
    )
    max_steps = _parse_int(merged.get("MAX_STEPS", "150"), "MAX_STEPS", minimum=1)
    deep_dom_read = _parse_bool(merged.get("DEEP_DOM_READ", "true"), "DEEP_DOM_READ")
    enable_alternative_strategies = _parse_bool(
        merged.get("ENABLE_ALTERNATIVE_STRATEGIES", "true"),
        "ENABLE_ALTERNATIVE_STRATEGIES",
    )
    reasoning_mode = _parse_bool(
        merged.get("REASONING_MODE", merged.get("SHOW_REASONING", "true")),
        "REASONING_MODE",
    )
    default_snap_chars = "9000" if deep_dom_read else "5500"
    max_snapshot_chars = _parse_int(
        merged.get("MAX_SNAPSHOT_CHARS", default_snap_chars),
        "MAX_SNAPSHOT_CHARS",
        minimum=500,
    )
    highlight_ms = _parse_int(
        merged.get("HIGHLIGHT_MS", str(prof_highlight)), "HIGHLIGHT_MS", minimum=0
    )
    action_slow_mo_ms = _parse_int(
        merged.get("ACTION_SLOW_MO_MS", str(prof_slow_mo)), "ACTION_SLOW_MO_MS", minimum=0
    )
    post_click_wait_ms = _parse_int(
        merged.get("POST_CLICK_WAIT_MS", str(prof_post_wait)), "POST_CLICK_WAIT_MS", minimum=0
    )

    db_path_raw = merged.get("AGENT_DB_PATH", "").strip()
    db_path = Path(db_path_raw) if db_path_raw else (BASE_DIR / "agent_memory.db")

    profiles_raw = merged.get("AGENT_PROFILES_DIR", "").strip()
    profiles_dir = Path(profiles_raw) if profiles_raw else (BASE_DIR / "profiles")

    exports_raw = merged.get("AGENT_EXPORTS_DIR", "").strip()
    exports_dir = Path(exports_raw) if exports_raw else (BASE_DIR / "exports")

    llm_providers = _build_llm_providers(merged, gemini_api_key, gemini_model)

    return Settings(
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
        llm_providers=llm_providers,
        default_browser=cast(BrowserType, raw_browser),
        cdp_port=cdp_port,
        cdp_url=cdp_url,
        trust_mode=cast(TrustMode, raw_trust),
        speed_profile=cast(SpeedProfile, raw_speed),
        min_request_interval_sec=min_interval,
        backoff_delays_sec=prof_backoff,
        max_steps=max_steps,
        deep_dom_read=deep_dom_read,
        enable_alternative_strategies=enable_alternative_strategies,
        reasoning_mode=reasoning_mode,
        max_snapshot_chars=max_snapshot_chars,
        highlight_ms=highlight_ms,
        action_slow_mo_ms=action_slow_mo_ms,
        post_click_wait_ms=post_click_wait_ms,
        db_path=db_path,
        profiles_dir=profiles_dir,
        exports_dir=exports_dir,
    )


def _is_valid_secret(raw_key: str) -> bool:
    """Return True when a key string is non-empty and not a template placeholder."""
    key = (raw_key or "").strip()
    if not key:
        return False
    lowered = key.lower()
    if lowered in _PLACEHOLDER_KEYS or lowered.startswith("your_"):
        return False
    return True


def _split_csv_env(raw: str) -> list[str]:
    return [part.strip() for part in (raw or "").split(",") if part.strip()]


def _build_llm_providers(
    merged: Mapping[str, str],
    gemini_api_key: str,
    gemini_model: str,
) -> tuple[LLMProviderConfig, ...]:
    """Build the ordered failover chain of configured LLM providers."""
    raw_order = merged.get("LLM_FAILOVER_ORDER", "").strip()
    order = [p.lower() for p in _split_csv_env(raw_order)] if raw_order else list(DEFAULT_FAILOVER_ORDER)

    providers: list[LLMProviderConfig] = []
    seen_entries: set[tuple[str, str, str, str]] = set()

    def _add(cfg: LLMProviderConfig) -> None:
        dedup_key = (cfg.provider, cfg.model, cfg.api_key, cfg.base_url)
        if dedup_key not in seen_entries:
            seen_entries.add(dedup_key)
            providers.append(cfg)

    for slot in order:
        if slot == "gemini":
            keys: list[str] = []
            if _is_valid_secret(gemini_api_key):
                keys.append(gemini_api_key.strip())
            for extra_key in _split_csv_env(merged.get("GEMINI_API_KEYS", "")):
                if _is_valid_secret(extra_key) and extra_key not in keys:
                    keys.append(extra_key)
            models = [gemini_model]
            for fb_model in _split_csv_env(merged.get("GEMINI_FALLBACK_MODELS", "")):
                if fb_model not in models:
                    models.append(fb_model)
            for key_idx, key in enumerate(keys):
                key_tag = "" if len(keys) == 1 else f"#key{key_idx + 1}"
                for mdl in models:
                    _add(
                        LLMProviderConfig(
                            provider="gemini",
                            model=mdl,
                            api_key=key,
                            name=f"gemini:{mdl}{key_tag}",
                        )
                    )
        elif slot in OPENAI_COMPAT_PRESETS:
            default_base, default_model = OPENAI_COMPAT_PRESETS[slot]
            prefix = slot.upper()
            if slot == "ollama":
                model = merged.get("OLLAMA_MODEL", "").strip()
                base_url = merged.get("OLLAMA_BASE_URL", default_base).strip() or default_base
                api_key = merged.get("OLLAMA_API_KEY", "ollama").strip() or "ollama"
                if model:
                    _add(
                        LLMProviderConfig(
                            provider="openai_compatible",
                            model=model,
                            api_key=api_key,
                            base_url=base_url,
                            name=f"ollama:{model}",
                        )
                    )
            else:
                api_key = merged.get(f"{prefix}_API_KEY", "").strip()
                if _is_valid_secret(api_key):
                    model = merged.get(f"{prefix}_MODEL", default_model).strip() or default_model
                    base_url = merged.get(f"{prefix}_BASE_URL", default_base).strip() or default_base
                    _add(
                        LLMProviderConfig(
                            provider="openai_compatible",
                            model=model,
                            api_key=api_key,
                            base_url=base_url,
                            name=f"{slot}:{model}",
                        )
                    )
        elif slot == "custom":
            base_url = merged.get("LLM_CUSTOM_BASE_URL", "").strip()
            model = merged.get("LLM_CUSTOM_MODEL", "").strip()
            api_key = merged.get("LLM_CUSTOM_API_KEY", "").strip()
            if base_url and model and _is_valid_secret(api_key):
                _add(
                    LLMProviderConfig(
                        provider="openai_compatible",
                        model=model,
                        api_key=api_key,
                        base_url=base_url,
                        name=f"custom:{model}",
                    )
                )

    return tuple(providers)


def mask_api_key(key: str) -> str:
    """Mask an API key for safe terminal display (e.g. AIza•••x9Q2)."""
    cleaned = (key or "").strip()
    if not cleaned:
        return "(not set)"
    if len(cleaned) <= 8:
        return "••••"
    return f"{cleaned[:4]}•••{cleaned[-4:]}"


def make_profile_env_var(profile_name: str) -> str:
    """Generate a safe uppercase .env variable name for a profile (e.g. LLM_KEY_GROQ_LLAMA)."""
    slug = re.sub(r"[^A-Za-z0-9]+", "_", (profile_name or "").strip()).strip("_").upper()
    return f"LLM_KEY_{slug or 'CUSTOM'}"


def upsert_env_var(env_path: Path, key: str, value: str) -> None:
    """Safely insert or update KEY=VALUE in a .env file without clobbering other lines."""
    clean_key = key.strip()
    if not clean_key or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", clean_key):
        raise ConfigError(f"Invalid environment variable name: {key!r}")
    clean_val = value.replace("\r", "").replace("\n", "").strip()
    path = Path(env_path)
    lines: list[str] = []
    if path.exists():
        lines = path.read_text(encoding="utf-8").splitlines()

    prefix = f"{clean_key}="
    replaced = False
    new_lines: list[str] = []
    for line in lines:
        if line.lstrip().startswith(prefix) and not line.lstrip().startswith("#"):
            new_lines.append(f"{clean_key}={clean_val}")
            replaced = True
        else:
            new_lines.append(line)
    if not replaced:
        new_lines.append(f"{clean_key}={clean_val}")

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def resolve_profile_providers(
    settings: Settings,
    profiles: list[dict[str, object]],
    *,
    env: Optional[Mapping[str, str]] = None,
) -> tuple[LLMProviderConfig, ...]:
    """Resolve SQLite llm_profiles (using env_var pointers) into ordered LLMProviderConfig entries."""
    source_env: Mapping[str, str] = os.environ if env is None else env
    resolved: list[LLMProviderConfig] = []
    seen: set[tuple[str, str, str, str]] = set()

    def _add(cfg: LLMProviderConfig) -> None:
        key = (cfg.provider, cfg.model, cfg.api_key, cfg.base_url)
        if key not in seen:
            seen.add(key)
            resolved.append(cfg)

    for prof in profiles:
        prov_type = str(prof.get("provider") or "gemini").strip().lower()
        model = str(prof.get("model") or "").strip()
        base_url = str(prof.get("base_url") or "").strip()
        env_var = str(prof.get("env_var") or "").strip()
        name = str(prof.get("name") or model).strip()
        supports_json = bool(prof.get("supports_json_mode", 1))
        if not model:
            continue

        api_key = str(source_env.get(env_var, "")).strip() if env_var else ""
        if env_var == "GEMINI_API_KEY" and not api_key:
            api_key = settings.gemini_api_key.strip()

        is_ollama = prov_type == "ollama" or "localhost:11434" in base_url or "127.0.0.1:11434" in base_url
        if is_ollama:
            api_key = api_key or "ollama"
        elif not _is_valid_secret(api_key):
            continue

        normalized_provider = "gemini" if prov_type == "gemini" else "openai_compatible"
        _add(
            LLMProviderConfig(
                provider=normalized_provider,
                model=model,
                api_key=api_key,
                base_url=base_url,
                name=name,
                supports_json_mode=supports_json,
            )
        )

    for fallback in get_llm_providers(settings):
        _add(fallback)
    return tuple(resolved)


def get_llm_providers(settings: Settings) -> tuple[LLMProviderConfig, ...]:
    """Return configured LLM providers, falling back to single Gemini settings if empty."""
    if settings.llm_providers:
        return settings.llm_providers
    if _is_valid_secret(settings.gemini_api_key):
        return (
            LLMProviderConfig(
                provider="gemini",
                model=settings.gemini_model,
                api_key=settings.gemini_api_key.strip(),
                name=f"gemini:{settings.gemini_model}",
            ),
        )
    return ()


def has_valid_api_key(settings: Settings) -> bool:
    """Return True when GEMINI_API_KEY is set and is not a placeholder."""
    return _is_valid_secret(settings.gemini_api_key)


def has_any_llm_provider(settings: Settings) -> bool:
    """Return True when at least one valid LLM provider/key is configured."""
    return len(get_llm_providers(settings)) > 0


def require_api_key(settings: Settings) -> str:
    """Return the configured Gemini API key or raise ConfigError with setup steps."""
    if not has_valid_api_key(settings):
        raise ConfigError(
            "GEMINI_API_KEY is not configured.\n"
            "To set your own API key:\n"
            "  1. Get a free key from Google AI Studio (https://aistudio.google.com/apikey).\n"
            "  2. Copy .env.example to .env:  Copy-Item .env.example .env\n"
            "  3. Open .env and replace 'your_gemini_api_key_here' with your own key.\n"
            "     (Or set $env:GEMINI_API_KEY in PowerShell.)"
        )
    return settings.gemini_api_key.strip()


def require_llm_provider(settings: Settings) -> tuple[LLMProviderConfig, ...]:
    """Return configured LLM providers or raise ConfigError with setup instructions."""
    providers = get_llm_providers(settings)
    if not providers:
        raise ConfigError(
            "No LLM API key or provider is configured.\n"
            "To configure one or more LLM providers in .env:\n"
            "  - Gemini (free tier): GEMINI_API_KEY=<your_key>\n"
            "  - Backup providers  : GROQ_API_KEY=<key>, OPENROUTER_API_KEY=<key>, OPENAI_API_KEY=<key>, or OLLAMA_MODEL=<model>\n"
            "  - Copy .env.example to .env:  Copy-Item .env.example .env"
        )
    return providers


def find_browser_executable(browser_type: BrowserType) -> Optional[Path]:
    """Locate a supported Chromium browser executable on Windows/PATH."""
    if browser_type == "edge":
        candidates = [
            Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        ]
        which_cmd = shutil.which("msedge")
    elif browser_type == "chrome":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        candidates = [
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        ]
        if local_app_data:
            candidates.append(Path(local_app_data) / r"Google\Chrome\Application\chrome.exe")
        which_cmd = shutil.which("chrome")
    else:
        return None

    for candidate in candidates:
        if candidate.exists():
            return candidate
    if which_cmd:
        return Path(which_cmd)
    return None
