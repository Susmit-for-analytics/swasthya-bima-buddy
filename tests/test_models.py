# Author: Susmit Banerjee
# Date: 2026-12-04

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
