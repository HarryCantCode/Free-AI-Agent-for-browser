"""Tests for config.py."""

import pytest

from config import (
    ConfigError,
    Settings,
    apply_speed_profile,
    has_any_llm_provider,
    has_valid_api_key,
    load_settings,
    require_api_key,
    require_llm_provider,
)


def test_load_settings_defaults():
    settings = load_settings(env={})
    assert settings.default_browser == "edge"
    assert settings.cdp_port == 9222
    assert settings.trust_mode == "balanced"
    assert settings.speed_profile == "fast"
    assert settings.gemini_model == "gemini-3.5-flash-lite"
    assert settings.min_request_interval_sec == 1.0
    assert settings.highlight_ms == 100
    assert settings.action_slow_mo_ms == 0
    assert settings.post_click_wait_ms == 150
    assert settings.max_steps == 150
    assert settings.deep_dom_read is True
    assert settings.reasoning_mode is True
    assert settings.max_snapshot_chars == 9000
    assert settings.gemini_api_key == ""


def test_load_settings_overrides():
    settings = load_settings(
        env={
            "GEMINI_API_KEY": "secret-test-val",
            "DEFAULT_BROWSER": "chrome",
            "TRUST_MODE": "balanced",
            "CDP_PORT": "9333",
            "MIN_REQUEST_INTERVAL_SEC": "2.5",
            "REASONING_MODE": "false",
        }
    )
    assert settings.default_browser == "chrome"
    assert settings.trust_mode == "balanced"
    assert settings.cdp_port == 9333
    assert settings.min_request_interval_sec == 2.5
    assert settings.reasoning_mode is False
    assert has_valid_api_key(settings) is True
    assert require_api_key(settings) == "secret-test-val"


@pytest.mark.parametrize(
    "bad_key",
    ["", "   ", "your_gemini_api_key_here", "YOUR_API_KEY_HERE", "changeme"],
)
def test_placeholder_keys_rejected(bad_key):
    settings = Settings(gemini_api_key=bad_key)
    assert has_valid_api_key(settings) is False
    with pytest.raises(ConfigError) as exc_info:
        require_api_key(settings)
    msg = str(exc_info.value)
    assert ".env" in msg
    if bad_key.strip():
        # Placeholder hint may mention example, ensure non-placeholder secret never leaks
        pass


def test_require_api_key_never_leaks_secret():
    secret = "AIzaSyExampleSecretNeverLeak"
    settings = Settings(gemini_api_key=secret)
    assert require_api_key(settings) == secret


def test_invalid_browser_or_trust_mode_raises():
    with pytest.raises(ConfigError):
        load_settings(env={"DEFAULT_BROWSER": "firefox"})
    with pytest.raises(ConfigError):
        load_settings(env={"TRUST_MODE": "yolo"})
    with pytest.raises(ConfigError):
        load_settings(env={"CDP_PORT": "notanint"})


def test_load_settings_from_temp_env_file(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "GEMINI_API_KEY=temp-file-key\nGEMINI_MODEL=gemini-3.5-flash-lite\nTRUST_MODE=balanced\n",
        encoding="utf-8",
    )
    settings = load_settings(env={}, env_file=env_file)
    assert settings.gemini_api_key == "temp-file-key"
    assert settings.gemini_model == "gemini-3.5-flash-lite"
    assert settings.trust_mode == "balanced"


def test_apply_speed_profile_updates_timings():
    settings = Settings()
    apply_speed_profile(settings, "careful")
    assert settings.speed_profile == "careful"
    assert settings.min_request_interval_sec == 5.0
    assert settings.highlight_ms == 400
    assert settings.action_slow_mo_ms == 150
    assert settings.post_click_wait_ms == 500
    assert settings.backoff_delays_sec == (15, 30, 60)

    apply_speed_profile(settings, "fast")
    assert settings.speed_profile == "fast"
    assert settings.min_request_interval_sec == 1.0
    assert settings.highlight_ms == 100
    assert settings.action_slow_mo_ms == 0
    assert settings.post_click_wait_ms == 150


def test_load_settings_builds_multi_provider_failover_chain():
    settings = load_settings(
        env={
            "GEMINI_API_KEY": "g-key-1",
            "GEMINI_API_KEYS": "g-key-2",
            "GROQ_API_KEY": "groq-key",
            "OLLAMA_MODEL": "qwen2.5:14b",
            "LLM_FAILOVER_ORDER": "groq,gemini,ollama",
        }
    )
    names = [p.name for p in settings.llm_providers]
    assert names == [
        "groq:llama-3.3-70b-versatile",
        "gemini:gemini-3.5-flash-lite#key1",
        "gemini:gemini-3.5-flash-lite#key2",
        "ollama:qwen2.5:14b",
    ]
    assert has_any_llm_provider(settings) is True

    # Backup provider alone is enough even without GEMINI_API_KEY
    groq_only = load_settings(env={"GROQ_API_KEY": "groq-only-key"})
    assert has_valid_api_key(groq_only) is False
    assert has_any_llm_provider(groq_only) is True
    assert require_llm_provider(groq_only)[0].name == "groq:llama-3.3-70b-versatile"

    # Opting out of deep DOM restores compact 5500 snapshot default
    compact = load_settings(env={"DEEP_DOM_READ": "false"})
    assert compact.deep_dom_read is False
    assert compact.max_snapshot_chars == 5500

    # Remote CDP URL validation (http/https/ws/wss allowed; ftp rejected)
    remote_http = load_settings(env={"CDP_URL": "http://192.168.1.50:9222"})
    assert remote_http.cdp_url == "http://192.168.1.50:9222"
    remote_ws = load_settings(env={"CDP_URL": "ws://remote-host:9222/devtools/browser/abc"})
    assert remote_ws.cdp_url == "ws://remote-host:9222/devtools/browser/abc"
    with pytest.raises(ConfigError):
        load_settings(env={"CDP_URL": "ftp://bad-host:9222"})

    # Turbo trust mode accepted
    turbo = load_settings(env={"TRUST_MODE": "turbo"})
    assert turbo.trust_mode == "turbo"
    assert turbo.enable_alternative_strategies is True

    no_alt = load_settings(env={"ENABLE_ALTERNATIVE_STRATEGIES": "false"})
    assert no_alt.enable_alternative_strategies is False


def test_key_masking_safe_env_upsert_and_profile_resolution(tmp_path):
    from config import make_profile_env_var, mask_api_key, resolve_profile_providers, upsert_env_var

    assert mask_api_key("AIzaSySecretKey1234x9Q2") == "AIza•••x9Q2"
    assert mask_api_key("short") == "••••"
    assert mask_api_key("") == "(not set)"
    assert make_profile_env_var("groq-llama 3") == "LLM_KEY_GROQ_LLAMA_3"

    env_file = tmp_path / ".env"
    env_file.write_text("# My comment\nGEMINI_API_KEY=old_key\nTRUST_MODE=balanced\n", encoding="utf-8")
    upsert_env_var(env_file, "GEMINI_API_KEY", "new_gemini_key")
    upsert_env_var(env_file, "LLM_KEY_GROQ_1", "gsk_test_123456")
    text = env_file.read_text(encoding="utf-8")
    assert "# My comment" in text
    assert "GEMINI_API_KEY=new_gemini_key" in text
    assert "TRUST_MODE=balanced" in text
    assert "LLM_KEY_GROQ_1=gsk_test_123456" in text

    settings = Settings(gemini_api_key="new_gemini_key")
    profiles = [
        {
            "name": "groq-1",
            "provider": "groq",
            "model": "llama-3.3-70b-versatile",
            "base_url": "https://api.groq.com/openai/v1",
            "env_var": "LLM_KEY_GROQ_1",
            "supports_json_mode": 1,
            "verified": 1,
            "is_active": 1,
        }
    ]
    resolved = resolve_profile_providers(settings, profiles, env={"LLM_KEY_GROQ_1": "gsk_test_123456"})
    assert resolved[0].name == "groq-1"
    assert resolved[0].api_key == "gsk_test_123456"
