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
    assert models[0].recommended is None  # missing from meta → sane default


@responses.activate
def test_static_fallback_reads_models_key(tmp_path, monkeypatch):
    meta = tmp_path / "model_meta.json"
    meta.write_text(json.dumps({
        "_schema": 1,
        "models": {
            "claudeopus55": {"display_name": "Claude Opus 5.5", "context_length": 200000,
                             "recommended": True, "backends": ["argo"]},
            "gpt-oss-120b": {"display_name": "GPT OSS", "recommended": False, "backends": ["alcf"]},
        },
    }))
    monkeypatch.setattr(argo_mod, "_MODEL_META_PATH", meta)
    responses.get(MODELS_URL, status=500)
    models = ArgoProvider(username="u").list_models()
    assert [m.id for m in models] == ["claudeopus55"]
    assert models[0].display_name == "Claude Opus 5.5"
    assert models[0].context_length == 200000
    assert models[0].recommended is True
    assert models[0].metadata["source"] == "static"
    assert models[0].metadata["argo_fallback"] is True


@responses.activate
def test_static_fallback_flat_fixture_still_supported(tmp_path, monkeypatch):
    # flat {id: entry} shape without the "models" wrapper (backwards compat)
    meta = tmp_path / "model_meta.json"
    meta.write_text(json.dumps({
        "claudeopus55": {"display_name": "Claude Opus 5.5", "backends": ["argo"]},
    }))
    monkeypatch.setattr(argo_mod, "_MODEL_META_PATH", meta)
    responses.get(MODELS_URL, status=500)
    models = ArgoProvider(username="u").list_models()
    assert [m.id for m in models] == ["claudeopus55"]
    assert models[0].metadata["argo_fallback"] is True


@responses.activate
def test_live_models_not_marked_as_fallback(no_meta):
    responses.get(MODELS_URL, json={"data": [{"id": "gpt61sol"}]})
    models = ArgoProvider(username="u").list_models()
    assert "argo_fallback" not in models[0].metadata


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
@pytest.mark.parametrize(("status", "expected"), [(200, True), (404, False), (401, False), (403, False), (500, False)])
def test_validate_key(status, expected):
    responses.get(MODELS_URL, status=status, json={"data": []})
    assert ArgoProvider(username="u").validate_key() is expected


@responses.activate
def test_validate_key_invalid_json_200():
    responses.get(MODELS_URL, status=200, body="<html>not json</html>")
    assert ArgoProvider(username="u").validate_key() is False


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


@responses.activate
def test_created_lone_report_trusted_when_other_model_missing_created():
    # Only one model reports `created` — not enough to establish the uniform echo.
    responses.get(MODELS_URL, json={"data": [
        {"id": "a", "created": 1700000000},
        {"id": "b"},
    ]})
    models = {m.id: m for m in ArgoProvider(username="u").list_models()}
    assert models["a"].created is not None
    assert models["b"].created is None


@responses.activate
def test_created_uniform_timestamp_ignored_with_extra_missing_model():
    # Two models share one timestamp, a third lacks it: uniformity check must
    # ignore the missing one and still drop the echo timestamp.
    responses.get(MODELS_URL, json={"data": [
        {"id": "a", "created": 1700000000},
        {"id": "b", "created": 1700000000},
        {"id": "c"},
    ]})
    models = {m.id: m for m in ArgoProvider(username="u").list_models()}
    assert [m.created for m in models.values()] == [None, None, None]


@responses.activate
def test_created_distinct_timestamps_trusted_despite_missing_model():
    responses.get(MODELS_URL, json={"data": [
        {"id": "a", "created": 1700000000},
        {"id": "b", "created": 1800000000},
        {"id": "c"},
    ]})
    models = {m.id: m for m in ArgoProvider(username="u").list_models()}
    assert models["a"].created is not None and models["a"].created.year == 2023
    assert models["b"].created is not None and models["b"].created.year == 2027
    assert models["c"].created is None


@responses.activate
def test_created_lone_timestamp_trusted():
    # A single reported timestamp cannot establish the uniform-echo pattern; trusted.
    responses.get(MODELS_URL, json={"data": [{"id": "a", "created": 1700000000}]})
    (model,) = ArgoProvider(username="u").list_models()
    assert model.created is not None


@responses.activate
def test_no_tools_ids_constant():
    from argopinion.providers.argo import ARGO_NO_TOOLS_IDS

    assert {"ada002", "v3large", "v3small"} <= ARGO_NO_TOOLS_IDS
    responses.get(MODELS_URL, json={"data": [
        {"id": "ada002"}, {"id": "v3large"}, {"id": "v3small"}, {"id": "gpt61sol"},
    ]})
    models = {m.id: m for m in ArgoProvider(username="u").list_models()}
    assert [models[i].supports_tools for i in ("ada002", "v3large", "v3small", "gpt61sol")] == [False, False, False, True]
