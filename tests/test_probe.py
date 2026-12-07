import json

import responses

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
