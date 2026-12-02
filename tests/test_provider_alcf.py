import json
from pathlib import Path

import pytest
import requests
import responses

from argopinion.providers._http import ProviderError
from argopinion.providers.alcf import (
    ALCF_CLUSTERS,
    LIST_ENDPOINTS_URL,
    STATUS_URL,
    WHOAMI_URL,
    AlcfClusterProvider,
    AlcfProvider,
)

FIX = Path(__file__).parent / "fixtures" / "alcf"
TOKEN = "test-token"


def _fx(name: str):
    return json.loads((FIX / name).read_text())


def _mock_models(fail: tuple[str, ...] = ()):
    for c, cfg in ALCF_CLUSTERS.items():
        if c in fail:
            responses.get(cfg["models_endpoint"], status=500, body="boom")
        else:
            responses.get(cfg["models_endpoint"], json=_fx(f"{c}_models.json"))


def test_constructor_compat():
    p = AlcfClusterProvider(cluster="sophia")
    assert p.token is None and p.framework == "vllm" and p.name == "alcf-sophia"
    assert AlcfClusterProvider("tara", token="x").token == "x"
    with pytest.raises(ValueError):
        AlcfClusterProvider("nope")


@responses.activate
def test_cluster_list_models_parses_capabilities():
    _mock_models()
    models = {m.id: m for m in AlcfClusterProvider("sophia", token=TOKEN).list_models()}
    assert responses.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"
    gpt = models["openai/gpt-oss-120b"]
    assert gpt.provider == "alcf" and gpt.cluster == "sophia" and gpt.is_free
    assert gpt.context_length == 131072 and gpt.supports_tools and not gpt.supports_vision
    assert gpt.metadata["api_protocols"] == ["chat_completions", "responses"]
    assert gpt.metadata["anthropic_ok"] is False
    assert gpt.metadata["framework"] == "vllm"
    assert gpt.metadata["base_url"] == ALCF_CLUSTERS["sophia"]["base_url"]
    assert gpt.metadata["reasoning"]["supported"] is True
    assert gpt.metadata["tool_call_parser"] == "openai"
    vl = models["Qwen/Qwen2.5-VL-72B-Instruct"]
    assert vl.supports_vision and not vl.supports_tools


@responses.activate
@pytest.mark.parametrize("cluster,expected", [("minerva", 1), ("tara", 1), ("metis", 1)])
def test_wrapped_payload_shapes(cluster, expected):
    _mock_models()
    models = AlcfClusterProvider(cluster, token=TOKEN).list_models()
    assert len(models) == expected  # entries without id are skipped


@responses.activate
def test_anthropic_ok_flag():
    _mock_models()
    glm = AlcfClusterProvider("minerva", token=TOKEN).list_models()[0]
    assert glm.metadata["anthropic_ok"] is True and glm.supports_tools
    kimi = AlcfClusterProvider("tara", token=TOKEN).list_models()[0]
    assert kimi.metadata["anthropic_ok"] is True and kimi.supports_vision and not kimi.supports_tools


@responses.activate
def test_fanout_tolerates_one_cluster_failure():
    _mock_models(fail=("metis",))
    p = AlcfProvider(api_key=TOKEN)
    by_cluster = p.list_models_by_cluster()
    assert set(by_cluster) == {"sophia", "minerva", "tara"}
    assert "metis" in p.last_errors and "500" in p.last_errors["metis"]
    models = p.list_models()
    assert len(models) == 4
    assert {m.cluster for m in models} == {"sophia", "minerva", "tara"}


@responses.activate
def test_validate_key_whoami():
    responses.get(WHOAMI_URL, json=_fx("whoami.json"))
    assert AlcfProvider(api_key=TOKEN).validate_key() is True
    responses.replace(responses.GET, WHOAMI_URL, status=401)
    assert AlcfProvider(api_key=TOKEN).validate_key() is False
    assert AlcfClusterProvider("sophia", token=TOKEN).validate_key() is False


@responses.activate
def test_validate_key_other_errors_reraise():
    responses.get(WHOAMI_URL, status=500)
    with pytest.raises(ProviderError) as ei:
        AlcfProvider(api_key=TOKEN).validate_key()
    assert ei.value.kind == "http"


@responses.activate
def test_list_endpoints_and_jobs():
    responses.get(LIST_ENDPOINTS_URL, json=_fx("list_endpoints.json"))
    responses.get(ALCF_CLUSTERS["sophia"]["jobs_endpoint"], json=_fx("jobs.json"))
    assert "sophia" in AlcfProvider(api_key=TOKEN).list_endpoints()["clusters"]
    assert AlcfClusterProvider("sophia", token=TOKEN).list_jobs()["running"][0]["Framework"] == "vllm"


@responses.activate
def test_aggregate_status_ok_with_partial_failure():
    responses.get(STATUS_URL, json=_fx("status.json"))
    responses.get(WHOAMI_URL, json=_fx("whoami.json"))
    _mock_models(fail=("metis",))
    st = AlcfProvider(api_key=TOKEN).status()
    assert st.reachable and st.authenticated and st.models_count == 4
    assert "metis" in st.error


@responses.activate
def test_status_never_raises():
    responses.get(STATUS_URL, body=requests.ConnectionError("down"))
    st = AlcfProvider(api_key=TOKEN).status()
    assert not st.reachable and not st.authenticated and st.error
    cst = AlcfClusterProvider("sophia", token=TOKEN).status()
    assert not cst.reachable and cst.error


@responses.activate
def test_status_auth_failure():
    responses.get(STATUS_URL, json=_fx("status.json"))
    responses.get(WHOAMI_URL, status=401)
    st = AlcfProvider(api_key=TOKEN).status()
    assert st.reachable and not st.authenticated and st.error


@responses.activate
def test_status_by_cluster():
    responses.get(STATUS_URL, json={**_fx("status.json"), "metis": False})
    _mock_models(fail=("tara",))
    sts = AlcfProvider(api_key=TOKEN).status_by_cluster()
    assert sts["sophia"].authenticated and sts["sophia"].models_count == 2
    assert not sts["metis"].reachable and "down" in sts["metis"].error
    assert sts["tara"].reachable and not sts["tara"].authenticated and "500" in sts["tara"].error


def test_no_token_status(monkeypatch):
    monkeypatch.setattr("argopinion.providers.alcf.resolve_token", lambda _p: None)
    with responses.RequestsMock() as rs:
        rs.get(STATUS_URL, json=_fx("status.json"))
        p = AlcfProvider()
        assert p.api_key is None
        st = p.status()
        assert st.reachable and not st.authenticated and "token" in st.error
        assert p.validate_key() is False


def test_supported_bool_and_string_handling():
    from argopinion.providers import alcf

    assert alcf._supported(True) is True
    assert alcf._supported(False) is False
    for v in ("false", "False", "FALSE", " false ", "no", "No", " NO ", "0", ""):
        assert alcf._supported(v) is False, repr(v)
    for v in ("true", "True", "YES", "yes", "1"):
        assert alcf._supported(v) is True, repr(v)
    # dict wrapping (capabilities shape) recurses
    assert alcf._supported({"supported": "false"}) is False
    assert alcf._supported({"supported": True}) is True
    assert alcf._supported({"supported": "yes"}) is True
    assert alcf._supported({"supported": "0"}) is False
    assert alcf._supported(None) is False
    assert alcf._supported(1) is True and alcf._supported(0) is False


def test_parse_model_tool_calling_string_false():
    from argopinion.providers import alcf

    info = alcf._parse_model(
        {"id": "x", "capabilities": {"tool_calling": "false"}},
        "sophia", "vllm", "https://example/v1",
    )
    assert info is not None and info.supports_tools is False
    info2 = alcf._parse_model(
        {"id": "x", "capabilities": {"tool_calling": "true"}},
        "sophia", "vllm", "https://example/v1",
    )
    assert info2 is not None and info2.supports_tools is True
    info3 = alcf._parse_model(
        {"id": "x", "capabilities": {"tool_calling": {"supported": "no"}}},
        "sophia", "vllm", "https://example/v1",
    )
    assert info3 is not None and info3.supports_tools is False


@pytest.mark.parametrize("capabilities", [None, "invalid", {"api_protocols": 42, "input_modalities": 42}])
def test_parse_model_invalid_capabilities(capabilities):
    from argopinion.providers import alcf

    info = alcf._parse_model(
        {"id": "x", "capabilities": capabilities, "enable_auto_tool_choice": "false"},
        "sophia", "vllm", "https://example/v1",
    )
    assert info is not None
    assert info.metadata["api_protocols"] == []
    assert not info.supports_vision and not info.supports_tools


def test_parse_model_supported_flags_and_overflow():
    from argopinion.providers import alcf

    info = alcf._parse_model(
        {"id": "x", "capabilities": {"streaming": "false", "context_window_tokens": float("inf")}},
        "sophia", "vllm", "https://example/v1",
    )
    assert info is not None
    assert not info.supports_streaming
    assert info.context_length is None
