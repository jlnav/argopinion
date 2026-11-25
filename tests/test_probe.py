import json

import responses

from argopinion.services.probe import probe_anthropic, probe_openai

TOKEN = "sekrit-token-123"


@responses.activate
def test_anthropic_success_x_api_key():
    responses.post("https://gw.example/anthropic/v1/messages",
                   json={"content": [{"type": "text", "text": "pong"}]})
    r = probe_anthropic("https://gw.example/anthropic/", TOKEN, "claude-x", auth_style="x-api-key",
                        harness="claude-code", backend="asksage")
    assert r.ok and r.detail == "pong" and r.latency_ms is not None
    assert (r.harness, r.backend, r.model) == ("claude-code", "asksage", "claude-x")
    req = responses.calls[0].request
    assert req.headers["anthropic-version"] == "2023-06-01"
    assert req.headers["x-api-key"] == TOKEN
    assert req.headers["Authorization"] == f"Bearer {TOKEN}"
    assert json.loads(req.body) == {"model": "claude-x", "max_tokens": 16,
                                    "messages": [{"role": "user", "content": "Reply with pong."}]}


@responses.activate
def test_anthropic_bearer_no_x_api_key():
    responses.post("https://gw.example/v1/messages", json={"content": []})
    r = probe_anthropic("https://gw.example", "user", "m")
    assert r.ok
    assert "x-api-key" not in responses.calls[0].request.headers


@responses.activate
def test_anthropic_401():
    responses.post("https://gw.example/v1/messages", status=401, json={"error": TOKEN})
    r = probe_anthropic("https://gw.example", TOKEN, "m")
    assert not r.ok and "401" in r.detail and TOKEN not in r.detail


@responses.activate
def test_openai_success_and_401():
    responses.post("https://o.example/v1/chat/completions",
                   json={"choices": [{"message": {"content": "hi" * 300}}]})
    r = probe_openai("https://o.example/v1", TOKEN, "gpt")
    assert r.ok and len(r.detail) == 200
    assert json.loads(responses.calls[0].request.body)["max_tokens"] == 16

    responses.replace(responses.POST, "https://o.example/v1/chat/completions", status=401)
    r = probe_openai("https://o.example/v1", TOKEN, "gpt")
    assert not r.ok and "401" in r.detail and TOKEN not in r.detail
