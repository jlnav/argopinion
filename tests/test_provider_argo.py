import json

import pytest
import requests
import responses

from argopinion.providers import ArgoProvider, ProviderError
from argopinion.providers import argo as argo_mod
from argopinion.providers.argo import ARGO_STATIC_MODELS
from argopinion.providers.endpoints import ARGO_OPENAI_BASE

MODELS_URL = f"{ARGO_OPENAI_BASE}/models"


@pytest.fixture
def no_meta(tmp_path, monkeypatch):
    monkeypatch.setattr(argo_mod, "_MODEL_META_PATH", tmp_path / "missing.json")


@responses.activate
def test_list_models_openai_shape():
    responses.get(MODELS_URL, json={"object": "list", "data": [
        {"id": "claudeopus55", "owned_by": "anthropic", "created": 1700000000},
        {"id": "gpt61sol", "owned_by": "openai"},
    ]})
    models = ArgoProvider(username="jdoe").list_models()
    assert responses.calls[0].request.headers["Authorization"] == "Bearer jdoe"
    assert [m.id for m in models] == ["claudeopus55", "gpt61sol"]
    claude, gpt = models
    assert claude.provider == "argo" and claude.is_free is False
    assert claude.metadata["anthropic_ok"] is True and claude.metadata["source"] == "live"
    assert claude.created is not None and claude.owned_by == "anthropic"
    assert gpt.metadata["anthropic_ok"] is False and gpt.created is None


@responses.activate
def test_list_models_tolerates_bare_list():
    responses.get(MODELS_URL, json=[{"id": "gemini4argon"}, "gpt6luna"])
    assert [m.id for m in ArgoProvider(username="u").list_models()] == ["gemini4argon", "gpt6luna"]


@responses.activate
def test_api_key_used_as_username():
    responses.get(MODELS_URL, json={"data": []})
    ArgoProvider(api_key="alice").validate_key()
    assert responses.calls[0].request.headers["Authorization"] == "Bearer alice"


@responses.activate
@pytest.mark.parametrize("kwargs", [{"status": 404, "body": "nope"}, {"status": 200, "body": "<html>"}])
def test_static_fallback_hardcoded(no_meta, kwargs):
    responses.get(MODELS_URL, **kwargs)
    models = ArgoProvider(username="u").list_models()
    assert tuple(m.id for m in models) == ARGO_STATIC_MODELS
    assert all(m.metadata["source"] == "static" for m in models)


@responses.activate
def test_static_fallback_from_model_meta(tmp_path, monkeypatch):
    meta = tmp_path / "model_meta.json"
    meta.write_text(json.dumps({
        "claudeopus55": {"display_name": "Claude Opus 5.5", "context_length": 200000, "backends": ["argo", "asksage"]},
        "gpt-oss-120b": {"display_name": "GPT OSS", "backends": ["alcf"]},
    }))
    monkeypatch.setattr(argo_mod, "_MODEL_META_PATH", meta)
    responses.get(MODELS_URL, status=500)
    models = ArgoProvider(username="u").list_models()
    assert [m.id for m in models] == ["claudeopus55"]
    assert models[0].display_name == "Claude Opus 5.5" and models[0].context_length == 200000
    assert models[0].metadata["source"] == "static"


@responses.activate
def test_auth_and_unreachable_propagate():
    responses.get(MODELS_URL, status=401)
    with pytest.raises(ProviderError) as ei:
        ArgoProvider(username="u").list_models()
    assert ei.value.kind == "auth"
    responses.replace(responses.GET, MODELS_URL, body=requests.ConnectionError("down"))
    with pytest.raises(ProviderError) as ei:
        ArgoProvider(username="u").list_models()
    assert ei.value.kind == "unreachable"


@responses.activate
@pytest.mark.parametrize(("status", "expected"), [(200, True), (404, True), (401, False), (403, False)])
def test_validate_key(status, expected):
    responses.get(MODELS_URL, status=status, json={"data": []})
    assert ArgoProvider(username="u").validate_key() is expected


def test_validate_key_no_username():
    assert ArgoProvider().validate_key() is False


def test_status_no_username():
    st = ArgoProvider().status()
    assert st.authenticated is False
    assert "argopinion connect argo" in st.error


def test_username_from_env(monkeypatch):
    monkeypatch.setenv("ANLAI_ARGO_USER", "envuser")
    assert ArgoProvider().username == "envuser"


@responses.activate
def test_status_ok_and_errors():
    responses.get(MODELS_URL, json={"data": [{"id": "gpt6luna"}]})
    st = ArgoProvider(username="u").status()
    assert st.reachable and st.authenticated and st.models_count == 1

    responses.replace(responses.GET, MODELS_URL, status=403)
    st = ArgoProvider(username="u").status()
    assert st.reachable and not st.authenticated and st.error

    responses.replace(responses.GET, MODELS_URL, body=requests.ConnectionError("down"))
    st = ArgoProvider(username="u").status()
    assert not st.reachable and not st.authenticated


@responses.activate
def test_live_shape_internal_id_and_uniform_created():
    from argopinion.providers.argo import ArgoProvider

    responses.get(
        "https://apps.inside.anl.gov/argoapi/v1/models",
        json={"data": [
            {"id": "GPT-4o", "created": 1795132868, "owned_by": "openai", "internal_id": "gpt4o"},
            {"id": "Claude Opus 5.5", "created": 1795132868, "internal_id": "claudeopus55"},
        ]},
    )
    models = {m.id: m for m in ArgoProvider(username="u").list_models()}
    assert set(models) == {"gpt4o", "claudeopus55"}
    assert models["gpt4o"].display_name == "GPT-4o"
    assert models["gpt4o"].created is None
    assert models["claudeopus55"].metadata["anthropic_ok"] is True
