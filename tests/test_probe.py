import json

import pytest
import requests
import responses

from argopinion.providers._http import ProviderError, get_json
from argopinion.services.probe import probe_anthropic, probe_openai, probe_responses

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
    assert json.loads(req.body) == {"model": "claude-x", "max_tokens": 64,
                                    "messages": [{"role": "user", "content": "Reply with pong."}]}


@responses.activate
def test_anthropic_bearer_no_x_api_key():
    responses.post("https://gw.example/v1/messages",
                   json={"content": [{"type": "text", "text": "pong"}]})
    r = probe_anthropic("https://gw.example", "user", "m")
    assert r.ok and r.detail == "pong"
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
    assert json.loads(responses.calls[0].request.body)["max_tokens"] == 64

    responses.replace(responses.POST, "https://o.example/v1/chat/completions", status=401)
    r = probe_openai("https://o.example/v1", TOKEN, "gpt")
    assert not r.ok and "401" in r.detail and TOKEN not in r.detail


@responses.activate
def test_openai_retries_with_max_completion_tokens():
    responses.post(
        "https://o.example/v1/chat/completions",
        status=400,
        json={"error": {"message": "Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead."}},
    )
    responses.post(
        "https://o.example/v1/chat/completions",
        json={"choices": [{"message": {"content": "pong"}}]},
    )
    r = probe_openai("https://o.example/v1", TOKEN, "gpt_6_luna")
    assert r.ok and r.detail == "pong"
    assert len(responses.calls) == 2
    assert json.loads(responses.calls[0].request.body)["max_tokens"] == 64
    second_body = json.loads(responses.calls[1].request.body)
    assert "max_tokens" not in second_body
    assert second_body["max_completion_tokens"] == 64


@responses.activate
def test_responses_success():
    responses.post(
        "https://o.example/v1/responses",
        json={"output": [{"content": [{"type": "output_text", "text": "pong"}]}]},
    )
    r = probe_responses("https://o.example/v1", TOKEN, "gpt_6_luna", harness="maki", backend="asksage")
    assert r.ok and r.detail == "pong" and r.latency_ms is not None
    req_body = json.loads(responses.calls[0].request.body)
    assert req_body == {"model": "gpt_6_luna", "max_output_tokens": 64, "input": "Reply with pong."}


@responses.activate
def test_anthropic_max_tokens_without_text_is_success():
    responses.post("https://gw.example/v1/messages", json={"content": [], "stop_reason": "max_tokens"})
    r = probe_anthropic("https://gw.example", "user", "m")
    assert r.ok and "max_tokens" in r.detail


@responses.activate
def test_anthropic_empty_content_without_stop_reason_is_failure():
    responses.post("https://gw.example/v1/messages", json={"content": []})
    r = probe_anthropic("https://gw.example", "user", "m")
    assert not r.ok and "empty response" in r.detail


@responses.activate
def test_openai_length_without_text_is_success():
    responses.post("https://o.example/v1/chat/completions",
                   json={"choices": [{"message": {"content": ""}, "finish_reason": "length"}]})
    r = probe_openai("https://o.example/v1", TOKEN, "gpt")
    assert r.ok and "length limit" in r.detail


@responses.activate
def test_openai_empty_completion_without_finish_reason_is_failure():
    responses.post("https://o.example/v1/chat/completions",
                   json={"choices": [{"message": {"content": ""}}]})
    r = probe_openai("https://o.example/v1", TOKEN, "gpt")
    assert not r.ok and "empty completion" in r.detail


@responses.activate
def test_responses_failed_status_is_failure():
    responses.post("https://o.example/v1/responses",
                   json={"status": "failed", "error": {"message": "boom"}})
    r = probe_responses("https://o.example/v1", TOKEN, "gpt_6_luna")
    assert not r.ok and "status=failed" in r.detail and "boom" in r.detail


@responses.activate
def test_responses_incomplete_status_is_failure():
    responses.post("https://o.example/v1/responses",
                   json={"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
                         "output": []})
    r = probe_responses("https://o.example/v1", TOKEN, "gpt_6_luna")
    assert not r.ok and "status=incomplete" in r.detail and "max_output_tokens" in r.detail


@responses.activate
def test_responses_empty_output_is_failure():
    responses.post("https://o.example/v1/responses",
                   json={"status": "completed", "output": [{"type": "reasoning", "summary": []}]})
    r = probe_responses("https://o.example/v1", TOKEN, "gpt_6_luna")
    assert not r.ok and "no output text" in r.detail


@responses.activate
def test_responses_incomplete_with_text_still_counts_as_reachable():
    responses.post("https://o.example/v1/responses",
                   json={"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
                         "output": [{"type": "message", "content": [{"type": "output_text", "text": "pon"}]}]})
    r = probe_responses("https://o.example/v1", TOKEN, "gpt_6_luna")
    assert r.ok and r.detail == "pon"


@pytest.mark.parametrize("probe,path,payload", [
    (probe_anthropic, "/v1/messages", lambda text: {"content": [{"type": "text", "text": text}]}),
    (probe_openai, "/chat/completions", lambda text: {"choices": [{"message": {"content": text}}]}),
    (probe_responses, "/responses", lambda text: {"output": [{"content": [{"type": "output_text", "text": text}]}]}),
])
@responses.activate
def test_success_redacts_before_truncating(probe, path, payload):
    responses.post("https://example.test" + path, json=payload("x" * 195 + TOKEN + " trailing"))
    result = probe("https://example.test", TOKEN, "model")
    assert result.ok
    assert result.detail == "x" * 195 + "*** t"
    assert TOKEN[:5] not in result.detail


@pytest.mark.parametrize("probe,path", [
    (probe_anthropic, "/v1/messages"),
    (probe_openai, "/chat/completions"),
    (probe_responses, "/responses"),
])
@responses.activate
def test_http_error_redacts_before_truncating(probe, path):
    responses.post("https://example.test" + path, status=500, body="x" * 195 + TOKEN + " trailing")
    result = probe("https://example.test", TOKEN, "model")
    assert not result.ok and "HTTP 500" in result.detail
    assert "x" * 195 + "*** t" in result.detail
    assert TOKEN[:5] not in result.detail


@pytest.mark.parametrize("details", [
    {"error": {"message": "x" * 115 + TOKEN + " trailing"}, "status": "failed"},
    {"incomplete_details": {"reason": "x" * 115 + TOKEN + " trailing"}, "status": "incomplete"},
])
@responses.activate
def test_responses_failure_redacts_before_truncating(details):
    responses.post("https://example.test/responses", json=details)
    result = probe_responses("https://example.test", TOKEN, "model")
    assert not result.ok and "status=" in result.detail
    assert "x" * 115 + "*** t" in result.detail
    assert TOKEN[:5] not in result.detail


@responses.activate
def test_get_http_error_redacts_before_truncating():
    responses.get("https://example.test/models", status=500, body="x" * 195 + TOKEN + " trailing")
    with pytest.raises(ProviderError) as exc:
        get_json("https://example.test/models", token=TOKEN)
    assert "x" * 195 + "*** t" in str(exc.value)
    assert TOKEN[:5] not in str(exc.value)


@responses.activate
def test_network_error_remains_readable_and_redacted():
    responses.post("https://example.test/chat/completions", body=requests.ConnectionError(f"network down {TOKEN}"))
    result = probe_openai("https://example.test", TOKEN, "model")
    assert not result.ok and "ConnectionError" in result.detail and "network down" in result.detail
    assert TOKEN not in result.detail and "***" in result.detail


@pytest.mark.parametrize("probe,path,payload", [
    (probe_anthropic, "/v1/messages", {"content": [], "stop_reason": TOKEN}),
    (probe_openai, "/chat/completions", {"choices": [{"message": {"content": ""}, "finish_reason": TOKEN}]}),
])
@responses.activate
def test_empty_response_reason_redacted(probe, path, payload):
    responses.post("https://example.test" + path, json=payload)
    result = probe("https://example.test", TOKEN, "model")
    assert not result.ok and TOKEN not in result.detail and "***" in result.detail
