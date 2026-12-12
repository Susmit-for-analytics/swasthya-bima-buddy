"""Checks config and that every model is pinned to Agent Platform.

No model calls; only the client configuration is inspected.
"""

import pytest

from bima_buddy import config, models


def test_default_models_match_the_deck():
    s = config.get_settings()
    assert s.live_model == "gemini-3.8-live"
    assert s.reasoning_model == "gemini-4-hydrogen"
    assert s.vision_model == "gemini-3.8-flash"
    assert s.judge_model == "gemini-4-carbon"


def test_live_model_is_on_agent_platform_regional():
    s = config.get_settings()
    m = models.live_model()
    assert m.model == s.live_model
    assert m.client_kwargs["enterprise"] is True
    assert m.client_kwargs["location"] == s.live_location != "global"


def test_text_models_are_on_agent_platform_global():
    s = config.get_settings()
    for m in (models.reasoning_model(), models.vision_model()):
        assert m.client_kwargs["enterprise"] is True
        assert m.client_kwargs["location"] == s.text_location


def test_voice_agent_uses_live_model():
    from bima_buddy.agent import root_agent

    assert root_agent.model.model == config.get_settings().live_model


class _FakeSecretClient:
    def __init__(self):
        self.calls = []

    def access_secret_version(self, request):
        self.calls.append(request["name"])
        payload = type("Payload", (), {"data": b"s3cret"})()
        return type("Response", (), {"payload": payload})()


def test_get_secret_reads_secret_manager_even_if_env_var_is_set(monkeypatch):
    fake = _FakeSecretClient()
    config.get_secret.cache_clear()
    monkeypatch.setattr(config, "_secret_client", lambda: fake)
    monkeypatch.setattr(config, "get_settings", lambda: type("S", (), {"project": "demo"})())
    monkeypatch.setenv("DB_PASSWORD", "must-be-ignored")

    assert config.get_secret("db-password") == "s3cret"
    assert config.get_secret("db-password") == "s3cret"  # cached
    assert fake.calls == ["projects/demo/secrets/db-password/versions/latest"]
    config.get_secret.cache_clear()


def test_call_transcription_gets_language_hints():
    from google.genai import types

    config = types.LiveConnectConfig(input_audio_transcription=types.AudioTranscriptionConfig())
    models.add_language_hints(config)
    assert config.input_audio_transcription.language_codes == ["hi-IN", "bn-IN", "en-IN"]
    assert config.output_audio_transcription.language_codes == ["hi-IN", "bn-IN", "en-IN"]


def test_live_connect_adds_hints_before_opening(monkeypatch):
    import asyncio
    import contextlib

    from google.adk.models import Gemini, LlmRequest
    from google.genai import types

    seen = {}

    @contextlib.asynccontextmanager
    async def fake_connect(self, llm_request):
        seen["codes"] = llm_request.live_connect_config.input_audio_transcription.language_codes
        yield "connection"

    monkeypatch.setattr(Gemini, "connect", fake_connect)
    model = models.live_model()
    assert isinstance(model, models.LiveGemini)
    request = LlmRequest(live_connect_config=types.LiveConnectConfig())

    async def open_call():
        async with model.connect(request) as connection:
            return connection

    assert asyncio.run(open_call()) == "connection"
    assert seen["codes"] == ["hi-IN", "bn-IN", "en-IN"]
