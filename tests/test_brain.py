"""Tests for brain.py using a mocked Gemini client."""

import io
import json
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from brain import AgentDecision, GeminiBrain, TaskPlan, UserCancelRequested
from config import LLMProviderConfig, Settings


class _FakeRateLimitError(Exception):
    def __init__(self) -> None:
        super().__init__("429 RESOURCE_EXHAUSTED: quota exceeded")
        self.status_code = 429


class _FakeNotFoundError(Exception):
    def __init__(self) -> None:
        super().__init__(
            "404 NOT_FOUND: This model models/gemini-2.5-flash is no longer available to new users."
        )
        self.status_code = 404


class _FakeModels:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class _FakeClient:
    def __init__(self, responses):
        self.models = _FakeModels(responses)


def test_prompt_isolation_and_action_cap():
    settings = Settings(gemini_api_key="test-key", min_request_interval_sec=5.0)
    payload = """
    {
      "reason": "Selecting option and clicking next.",
      "progress_update": "Page 1/50",
      "actions": [
        {"tool": "click", "element_id": 1},
        {"tool": "click", "element_id": 2},
        {"tool": "scroll", "direction": "down"},
        {"tool": "click", "element_id": 3},
        {"tool": "click", "element_id": 4}
      ]
    }
    """
    client = _FakeClient([SimpleNamespace(text=payload, parsed=None)])
    brain = GeminiBrain(settings, client=client)

    decision = brain.decide(
        goal="Complete quiz",
        progress_summary="Started",
        recent_actions=[{"step_num": 1, "action": {"tool": "scroll", "direction": "down"}, "result": "ok"}],
        snapshot_text="URL: https://quiz.local\n[1] radio HTTP",
        preferences={"tone": "concise"},
        extra_feedback="Be careful",
    )

    assert isinstance(decision, AgentDecision)
    assert len(decision.actions) == 4  # Capped at 4
    sent_prompt = client.models.calls[0]["contents"]
    assert "<untrusted_webpage>" in sent_prompt
    assert "</untrusted_webpage>" in sent_prompt
    assert "USER GOAL: Complete quiz" in sent_prompt
    assert "tone: concise" in sent_prompt


def test_pacing_and_429_exponential_backoff():
    settings = Settings(
        gemini_api_key="test-key",
        min_request_interval_sec=5.0,
        backoff_delays_sec=(15, 30, 60),
    )
    ok_payload = '{"reason": "Done", "progress_update": "1/1", "actions": [{"tool": "done", "summary": "OK"}]}'
    client = _FakeClient(
        [
            SimpleNamespace(text=ok_payload, parsed=None),
            _FakeRateLimitError(),
            _FakeRateLimitError(),
            SimpleNamespace(text=ok_payload, parsed=None),
        ]
    )

    sleeps = []
    now = [0.0]

    def fake_clock():
        return now[0]

    def fake_sleep(sec):
        sleeps.append(sec)
        now[0] += sec

    statuses = []
    brain = GeminiBrain(
        settings,
        client=client,
        sleep_fn=fake_sleep,
        clock_fn=fake_clock,
        jitter_fn=lambda: 0.0,
    )

    # First call: no prior request, no sleep
    brain.decide(
        goal="G",
        progress_summary="",
        recent_actions=[],
        snapshot_text="S1",
        on_status=statuses.append,
    )
    assert sleeps == []

    # Advance only 1 second before second decide -> must pace 4.0s, then hit two 429s -> 15s, 5s pace, 30s!
    now[0] += 1.0
    res = brain.decide(
        goal="G",
        progress_summary="",
        recent_actions=[],
        snapshot_text="S2",
        on_status=statuses.append,
    )
    assert res.actions[0].tool == "done"
    assert 4.0 in sleeps
    assert 15 in sleeps
    assert 30 in sleeps
    assert any("retry 1/3" in s for s in statuses)
    assert any("retry 2/3" in s for s in statuses)


def test_deprecated_model_404_falls_back_automatically():
    settings = Settings(
        gemini_api_key="test-key",
        gemini_model="gemini-2.5-flash",
        min_request_interval_sec=0.0,
    )
    ok_payload = '{"reason": "Opening YouTube", "progress_update": "Started", "actions": [{"tool": "goto", "url": "https://www.youtube.com"}]}'
    client = _FakeClient(
        [
            _FakeNotFoundError(),
            SimpleNamespace(text=ok_payload, parsed=None),
        ]
    )
    statuses = []
    brain = GeminiBrain(settings, client=client)

    res = brain.decide(
        goal="Open YouTube",
        progress_summary="",
        recent_actions=[],
        snapshot_text="about:blank",
        on_status=statuses.append,
    )

    assert res.actions[0].tool == "goto"
    assert settings.gemini_model == "gemini-3.5-flash-lite"
    assert client.models.calls[0]["model"] == "gemini-2.5-flash"
    assert client.models.calls[1]["model"] == "gemini-3.5-flash-lite"
    assert any("falling back to 'gemini-3.5-flash-lite'" in s for s in statuses)


def test_adaptive_rate_limit_bumps_interval_on_429():
    settings = Settings(
        gemini_api_key="test-key",
        min_request_interval_sec=1.0,
        backoff_delays_sec=(3, 10, 25),
    )
    ok_payload = '{"reason": "OK", "progress_update": "Done", "actions": [{"tool": "done", "summary": "OK"}]}'
    client = _FakeClient([_FakeRateLimitError(), SimpleNamespace(text=ok_payload, parsed=None)])
    sleeps = []
    now = [100.0]

    def fake_sleep(sec):
        sleeps.append(sec)
        now[0] += sec

    brain = GeminiBrain(
        settings,
        client=client,
        sleep_fn=fake_sleep,
        clock_fn=lambda: now[0],
        jitter_fn=lambda: 0.0,
    )

    res = brain.decide(
        goal="G",
        progress_summary="",
        recent_actions=[],
        snapshot_text="S",
    )
    assert res.actions[0].tool == "done"
    assert settings.min_request_interval_sec >= 4.5
    assert sleeps == [3, 1.5]


def test_task_notes_in_prompt_and_esc_interrupt_during_pacing():
    settings = Settings(gemini_api_key="test-key", min_request_interval_sec=2.0)
    ok_payload = '{"reason": "OK", "progress_update": "Done", "actions": [{"tool": "done", "summary": "OK"}]}'
    client = _FakeClient([SimpleNamespace(text=ok_payload, parsed=None)])
    now = [0.0]

    def fake_sleep(sec):
        now[0] += sec

    brain = GeminiBrain(
        settings,
        client=client,
        sleep_fn=fake_sleep,
        clock_fn=lambda: now[0],
        jitter_fn=lambda: 0.0,
    )
    prompt = brain.build_user_prompt(
        goal="Survey",
        progress_summary="Page 2",
        recent_actions=[],
        snapshot_text="Q1",
        task_notes=[{"category": "rule", "content": "Always pick 4/5"}],
    )
    assert "PERSISTENT TASK MEMORY & RULES" in prompt
    assert "[rule] Always pick 4/5" in prompt

    # First call sets _last_request_ts
    brain.decide(goal="Survey", progress_summary="", recent_actions=[], snapshot_text="Q1")

    # Second call immediately with interrupt_check returning True raises UserCancelRequested
    with pytest.raises(UserCancelRequested):
        brain.decide(
            goal="Survey",
            progress_summary="",
            recent_actions=[],
            snapshot_text="Q2",
            interrupt_check=lambda: True,
        )


def test_multi_provider_failover_switches_from_gemini_to_openai_compatible_on_quota(monkeypatch):
    settings = Settings(
        min_request_interval_sec=0.0,
        llm_providers=(
            LLMProviderConfig(
                provider="gemini",
                model="gemini-3.5-flash-lite",
                api_key="g-key",
                name="gemini:gemini-3.5-flash-lite",
            ),
            LLMProviderConfig(
                provider="openai_compatible",
                model="llama-3.3-70b-versatile",
                api_key="groq-key",
                base_url="https://api.groq.com/openai/v1",
                name="groq:llama-3.3-70b-versatile",
            ),
        ),
    )

    brain = GeminiBrain(settings, sleep_fn=lambda _: None, jitter_fn=lambda: 0.0)
    brain._gemini_clients["g-key"] = _FakeClient([_FakeRateLimitError()])

    seen_requests = []

    class _FakeHTTPResponse:
        def __init__(self, payload: dict) -> None:
            self._body = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def fake_urlopen(req, timeout=60):
        seen_requests.append((req.full_url, json.loads(req.data.decode("utf-8"))))
        return _FakeHTTPResponse(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "reason": "Handled by Groq backup",
                                    "progress_update": "1/1",
                                    "actions": [{"tool": "done", "summary": "Completed via Groq"}],
                                }
                            )
                        }
                    }
                ]
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    statuses = []
    decision = brain.decide(
        goal="Finish task",
        progress_summary="",
        recent_actions=[],
        snapshot_text="URL: https://example.com",
        on_status=statuses.append,
    )

    assert decision.actions[0].tool == "done"
    assert decision.actions[0].summary == "Completed via Groq"
    assert brain.active_provider_name == "groq:llama-3.3-70b-versatile"
    assert len(seen_requests) == 1
    assert seen_requests[0][0] == "https://api.groq.com/openai/v1/chat/completions"
    assert any("switching to 'groq:llama-3.3-70b-versatile'" in s for s in statuses)


def test_openai_compatible_falls_back_from_json_schema_to_json_object(monkeypatch):
    settings = Settings(
        min_request_interval_sec=0.0,
        llm_providers=(
            LLMProviderConfig(
                provider="openai_compatible",
                model="qwen2.5:14b",
                api_key="ollama",
                base_url="http://localhost:11434/v1",
                name="ollama:qwen2.5:14b",
            ),
        ),
    )
    brain = GeminiBrain(settings)
    calls = []

    class _FakeHTTPResponse:
        def __init__(self, payload: dict) -> None:
            self._body = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def fake_urlopen(req, timeout=60):
        body = json.loads(req.data.decode("utf-8"))
        calls.append(body["response_format"]["type"])
        if len(calls) == 1:
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                hdrs=None,  # type: ignore[arg-type]
                fp=io.BytesIO(b'{"error": "response_format json_schema is not supported"}'),
            )
        return _FakeHTTPResponse(
            {
                "choices": [
                    {
                        "message": {
                            "content": '{"reason": "OK", "progress_update": "Done", "actions": [{"tool": "done", "summary": "Local OK"}]}'
                        }
                    }
                ]
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    decision = brain.decide(goal="G", progress_summary="", recent_actions=[], snapshot_text="S")
    assert calls == ["json_schema", "json_object"]
    assert decision.actions[0].summary == "Local OK"


def test_plan_task_verifies_prompt_and_returns_checklist():
    settings = Settings(gemini_api_key="test-key", min_request_interval_sec=0.0)
    plan_payload = json.dumps(
        {
            "understood_goal": "Read assignment rules from Tab 1 and draft essay in Tab 2 MS Word Online.",
            "needs_clarification": False,
            "checklist": [
                "Read and capture instructions from Tab 1",
                "Switch to Tab 2 (MS Word Online) without bouncing back",
                "Type the full essay into the Document Canvas iframe",
            ],
        }
    )
    client = _FakeClient([SimpleNamespace(text=plan_payload, parsed=None)])
    brain = GeminiBrain(settings, client=client)

    plan = brain.plan_task(
        goal="Follow Tab 1 and write output in Tab 2 Word",
        open_tabs=[
            {"index": 1, "title": "Instructions", "url": "https://lms.local/1", "active": True},
            {"index": 2, "title": "Document.docx - Word", "url": "https://word.local/2", "active": False},
        ],
    )
    assert isinstance(plan, TaskPlan)
    assert "Tab 1" in plan.understood_goal
    assert plan.needs_clarification is False
    assert len(plan.checklist) == 3

    prompt = brain.build_user_prompt(
        goal="Follow Tab 1 and write output in Tab 2 Word",
        progress_summary="Switched to Tab 2",
        recent_actions=[],
        snapshot_text="URL: https://word.local/2\n[1] [iframe] textbox \"Document Canvas\"",
        checklist=[
            {"index": 1, "text": "Read Tab 1", "done": True},
            {"index": 2, "text": "Draft in Tab 2", "done": False},
        ],
        other_tabs_context=[
            {"url": "https://lms.local/1", "title": "Instructions", "text": "Write a 200-word essay on AI."}
        ],
    )
    assert "TASK CHECKLIST" in prompt
    assert "- [x] 1. Read Tab 1" in prompt
    assert "- [ ] 2. Draft in Tab 2" in prompt
    assert "RECENTLY READ OTHER TABS" in prompt
    assert "Write a 200-word essay on AI." in prompt


def test_resume_anchor_injected_into_prompt():
    settings = Settings(gemini_api_key="test-key", min_request_interval_sec=0.0)
    brain = GeminiBrain(settings, client=_FakeClient([]))
    prompt = brain.build_user_prompt(
        goal="Complete 5-page survey with 4/5 rating",
        progress_summary="Finished pages 1-3",
        recent_actions=[],
        snapshot_text="URL: https://survey.local/page4",
        resume_anchor={
            "task_id": 17,
            "goal": "Complete 5-page survey with 4/5 rating",
            "progress_summary": "Finished pages 1-3",
            "stop_reason": "429 RESOURCE_EXHAUSTED",
            "last_url": "https://survey.local/page4",
        },
    )
    assert "USER GOAL: Complete 5-page survey with 4/5 rating" in prompt
    assert "RESUMING INTERRUPTED TASK (STRICT RESUME ANCHOR" in prompt
    assert "Task ID         : #17" in prompt
    assert "Completed So Far: Finished pages 1-3" in prompt
    assert "Stopped Because : 429 RESOURCE_EXHAUSTED" in prompt
    assert "Saved URL       : https://survey.local/page4" in prompt
    assert "do NOT restart from Step 1" in prompt


def test_smoke_test_auto_adapts_json_mode_strips_fences_and_logs_usage(monkeypatch):
    usage_events = []
    settings = Settings(gemini_api_key="test-key", min_request_interval_sec=0.0)
    brain = GeminiBrain(
        settings,
        client=_FakeClient(
            [
                SimpleNamespace(
                    text='Here is JSON:\n```json\n{"reason":"ok","progress_update":"done","actions":[{"tool":"done","summary":"ok"}]}\n```',
                    parsed=None,
                    usage_metadata=SimpleNamespace(prompt_token_count=120, candidates_token_count=35),
                )
            ]
        ),
        usage_callback=lambda **kw: usage_events.append(kw),
    )

    # 1. Markdown-fenced JSON parsing + vision JPEG pass-through + usage logging
    dec = brain.decide(
        goal="Inspect image",
        progress_summary="",
        recent_actions=[],
        snapshot_text="empty canvas",
        visual_jpeg=b"\xff\xd8\xff\xe0fakejpeg",
        task_id=9,
    )
    assert dec.actions[0].tool == "done"
    assert len(usage_events) == 1
    assert usage_events[0]["prompt_tokens"] == 120
    assert usage_events[0]["output_tokens"] == 35
    assert usage_events[0]["status"] == "ok"
    assert usage_events[0]["task_id"] == 9

    # 2. Smoke test auto-adapts supports_json_mode=False when endpoint rejects response_format
    seen_rf = []

    class _FakeResp:
        def __init__(self, body_dict):
            self._b = json.dumps(body_dict).encode("utf-8")

        def read(self):
            return self._b

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=60):
        body = json.loads(req.data.decode("utf-8"))
        seen_rf.append("response_format" in body)
        if "response_format" in body:
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                hdrs=None,  # type: ignore[arg-type]
                fp=io.BytesIO(b'{"error": "response_format is not supported"}'),
            )
        return _FakeResp(
            {
                "choices": [
                    {
                        "message": {
                            "content": '```json\n{"reason":"ok","progress_update":"ok","actions":[{"tool":"done","summary":"ok"}]}\n```'
                        }
                    }
                ]
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    prov = LLMProviderConfig(
        provider="openai_compatible",
        model="local-model",
        api_key="ollama",
        base_url="http://localhost:11434/v1",
        name="ollama-local",
        supports_json_mode=True,
    )
    res = brain.smoke_test_profile(prov)
    assert res["ok"] is True
    assert res["supports_json_mode"] is False
    assert seen_rf == [True, True, False]


def test_build_user_prompt_reasoning_mode_on_vs_off():
    settings = Settings(gemini_api_key="test-key")
    brain = GeminiBrain(settings, client=_FakeClient([]))
    r_ctx = {
        "past_lessons": [
            {
                "task_id": 2,
                "status": "done",
                "goal": "Export invoice",
                "summary": "Used Statements tab",
                "stop_reason": "",
                "notes": ["[fact] Outcome: Statements tab holds PDFs."],
            }
        ],
        "scratchpad": {"month": "March"},
        "recent_reasoning": [{"step_num": 1, "result": "ok", "reason": "Opened menu", "error_msg": ""}],
    }

    prompt_on = brain.build_user_prompt(
        goal="Download March invoice",
        progress_summary="Started",
        recent_actions=[],
        snapshot_text="URL: https://billing.example.com",
        reasoning_mode=True,
        reasoning_context=r_ctx,
    )
    assert "MEMORY & REASONING CONTEXT" in prompt_on
    assert "Used Statements tab" in prompt_on
    assert "month: March" in prompt_on
    assert "Opened menu" in prompt_on
    assert "REASONING MODE: ON" in prompt_on

    prompt_off = brain.build_user_prompt(
        goal="Download March invoice",
        progress_summary="Started",
        recent_actions=[],
        snapshot_text="URL: https://billing.example.com",
        reasoning_mode=False,
        reasoning_context=r_ctx,
    )
    assert "MEMORY & REASONING CONTEXT" not in prompt_off
    assert "Used Statements tab" not in prompt_off
    assert "REASONING MODE: OFF" in prompt_off


def test_build_user_prompt_includes_conversation_history():
    settings = Settings(gemini_api_key="test-key")
    brain = GeminiBrain(settings, client=_FakeClient([]))
    prompt = brain.build_user_prompt(
        goal="Open 4 more like that",
        progress_summary="",
        recent_actions=[],
        snapshot_text="URL: https://www.youtube.com/watch?v=123",
        conversation_history={
            "messages": [
                {"role": "user", "content": "Play a Taylor Swift song on YouTube"},
                {"role": "assistant", "content": "Playing Love Story in Tab 1."},
            ],
            "session_facts": ["[fact] Artist: Taylor Swift"],
        },
    )
    assert "CONVERSATION HISTORY (CURRENT CHAT SESSION" in prompt
    assert "User: Play a Taylor Swift song on YouTube" in prompt
    assert "Assistant: Playing Love Story in Tab 1." in prompt
    assert "Session Fact: [fact] Artist: Taylor Swift" in prompt


def test_build_user_prompt_renders_site_playbook_and_fts5_memories():
    settings = Settings(gemini_api_key="test-key")
    brain = GeminiBrain(settings, client=_FakeClient([]))
    prompt = brain.build_user_prompt(
        goal="Message Alice on Messenger",
        progress_summary="",
        recent_actions=[],
        snapshot_text="URL: https://www.facebook.com/messages/",
        reasoning_mode=True,
        reasoning_context={
            "site_playbook": [
                {
                    "domain": "facebook.com",
                    "tip": "Use Search Messenger instead of scrolling.",
                    "success_count": 3,
                }
            ],
            "relevant_memories": [
                {
                    "source_type": "note",
                    "task_id": 7,
                    "content": "Alice prefers concise bullet replies.",
                }
            ],
        },
    )
    assert "Site Playbook (learned from past tasks on facebook.com):" in prompt
    assert "Use Search Messenger instead of scrolling. (verified 3x)" in prompt
    assert "Relevant Past Memory (FTS5 relevance match):" in prompt
    assert "[Task #7] Alice prefers concise bullet replies." in prompt
