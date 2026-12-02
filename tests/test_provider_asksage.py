import json
from datetime import UTC
from pathlib import Path

import pytest
import responses

from argopinion.providers._http import ProviderError
from argopinion.providers.asksage import ASKSAGE_VARIANTS, AskSageProvider, AskSageVariantProvider

FIX = Path(__file__).parent / "fixtures" / "asksage"
OPENAI_URL = ASKSAGE_VARIANTS["openai"]["models_endpoint"]
ANTH_URL = ASKSAGE_VARIANTS["anthropic"]["models_endpoint"]
KEY = "test-key"


def _fx(name):
    return json.loads((FIX / name).read_text())


@responses.activate
def test_openai_variant_normalizes():
    responses.get(OPENAI_URL, json=_fx("openai_models.json"))
    models = AskSageVariantProvider(variant="openai", api_key=KEY).list_models()
    assert [m.id for m in models] == ["gpt-4o", "claude-sonnet-4", "gemini-2.5-pro"]
    m = models[0]
    assert m.provider == "asksage" and m.variant == "openai" and m.is_free
    assert m.metadata == {"protocol": "openai"}
    assert m.owned_by == "openai"
    assert m.created is not None and m.created.tzinfo == UTC
    assert models[2].created is None
    assert responses.calls[0].request.headers["Authorization"] == f"Bearer {KEY}"


@responses.activate
def test_anthropic_variant_headers_and_shape():
    responses.get(ANTH_URL, json=_fx("anthropic_models.json"))
    models = AskSageVariantProvider(variant="anthropic", api_key=KEY).list_models()
    assert models[0].display_name == "Claude Sonnet 4"
    assert models[0].created.year == 2025
    h = responses.calls[0].request.headers
    assert h["x-api-key"] == KEY
    assert h["Authorization"] == f"Bearer {KEY}"
    assert h["anthropic-version"] == "2023-06-01"


@responses.activate
def test_dedupe_merges_protocols():
    responses.get(OPENAI_URL, json=_fx("openai_models.json"))
    responses.get(ANTH_URL, json=_fx("anthropic_models.json"))
    models = {m.id: m for m in AskSageProvider(api_key=KEY).list_models()}
    assert set(models) == {"gpt-4o", "claude-sonnet-4", "gemini-2.5-pro", "claude-opus-4"}
    assert models["claude-sonnet-4"].metadata["protocols"] == ["anthropic", "openai"]
    assert models["claude-sonnet-4"].metadata["anthropic_ok"] is True
    assert models["claude-opus-4"].metadata["protocols"] == ["anthropic"]
    assert models["gpt-4o"].metadata["protocols"] == ["openai"]
    assert models["gpt-4o"].metadata["anthropic_ok"] is False
    assert all(m.is_free for m in models.values())


@responses.activate
def test_anthropic_404_falls_back_to_claude_prefix():
    responses.get(OPENAI_URL, json=_fx("openai_models.json"))
    responses.get(ANTH_URL, status=404, body="not found")
    p = AskSageProvider(api_key=KEY)
    models = {m.id: m for m in p.list_models()}
    assert p.variants["anthropic"].models_unavailable is True
    assert p.last_errors == {}
    assert models["claude-sonnet-4"].metadata["anthropic_ok"] is True
    assert models["claude-sonnet-4"].metadata["protocols"] == ["openai"]
    assert models["gpt-4o"].metadata["anthropic_ok"] is False


@responses.activate
def test_one_variant_failing_is_tolerated():
    responses.get(OPENAI_URL, json=_fx("openai_models.json"))
    responses.get(ANTH_URL, status=500, body="boom")
    p = AskSageProvider(api_key=KEY)
    models = p.list_models()
    assert len(models) == 3
    assert "anthropic" in p.last_errors
    # anthropic listing failed (not 404) → claude capability unknown, not False; non-claude stays False
    by_id = {m.id: m for m in models}
    assert by_id["claude-sonnet-4"].metadata["anthropic_ok"] is None
    assert by_id["gpt-4o"].metadata["anthropic_ok"] is False
    by_variant = p.list_models_by_variant()
    assert set(by_variant) == {"openai"}


@responses.activate
def test_anthropic_500_degrades_status_and_anthropic_ok():
    responses.get(OPENAI_URL, json=_fx("openai_models.json"))
    responses.get(ANTH_URL, status=500, body="boom")
    p = AskSageProvider(api_key=KEY)
    models = p.list_models()
    assert p.variants["anthropic"].models_error
    assert p.variants["anthropic"].models_unavailable is False
    claude = next(m for m in models if m.id == "claude-sonnet-4")
    gpt = next(m for m in models if m.id == "gpt-4o")
    assert claude.metadata["anthropic_ok"] is None
    assert gpt.metadata["anthropic_ok"] is False
    st = p.status()
    assert st.reachable and st.authenticated
    assert st.error and "anthropic" in st.error
    per = p.status_by_variant()
    assert per["anthropic"].error and "500" in per["anthropic"].error


@responses.activate
def test_anthropic_timeout_degrades():
    import requests

    responses.get(OPENAI_URL, json=_fx("openai_models.json"))
    responses.get(ANTH_URL, body=requests.ConnectionError("down"))
    p = AskSageProvider(api_key=KEY)
    models = p.list_models()
    claude = next(m for m in models if m.id == "claude-sonnet-4")
    assert claude.metadata["anthropic_ok"] is None
    assert p.status().error and "anthropic" in p.status().error


@responses.activate
def test_validate_key_401_false():
    responses.get(OPENAI_URL, status=401)
    assert AskSageProvider(api_key=KEY).validate_key() is False
    assert AskSageVariantProvider(variant="anthropic", api_key=KEY).validate_key() is False


@responses.activate
def test_validate_key_ok():
    responses.get(OPENAI_URL, json=_fx("openai_models.json"))
    assert AskSageProvider(api_key=KEY).validate_key("other") is True
    assert responses.calls[0].request.headers["Authorization"] == "Bearer other"


def test_no_key_validate_false():
    assert AskSageVariantProvider(variant="openai").validate_key() is False


@responses.activate
def test_status_never_raises():
    responses.get(OPENAI_URL, status=401)
    responses.get(ANTH_URL, status=401)
    p = AskSageProvider(api_key=KEY)
    st = p.status()
    assert st.reachable is True and st.authenticated is False and st.error
    per = p.status_by_variant()
    assert set(per) == {"openai", "anthropic"}
    assert all(not s.authenticated for s in per.values())


@responses.activate
def test_status_unreachable():
    import requests

    responses.get(OPENAI_URL, body=requests.ConnectionError("down"))
    responses.get(ANTH_URL, body=requests.ConnectionError("down"))
    st = AskSageProvider(api_key=KEY).status()
    assert st.reachable is False and st.authenticated is False


@responses.activate
def test_status_ok_counts():
    responses.get(OPENAI_URL, json=_fx("openai_models.json"))
    responses.get(ANTH_URL, json=_fx("anthropic_models.json"))
    st = AskSageProvider(api_key=KEY).status()
    assert st.reachable and st.authenticated and st.models_count == 4 and st.error is None


@responses.activate
def test_parse_error():
    responses.get(OPENAI_URL, json={"nope": 1})
    with pytest.raises(ProviderError) as ei:
        AskSageVariantProvider(variant="openai", api_key=KEY).list_models()
    assert ei.value.kind == "parse"


def test_key_resolved_from_keyring(mem_keyring):
    from argopinion.utils import secrets

    secrets.set_key("asksage", "kr-key")
    assert AskSageProvider().api_key == "kr-key"


def test_unknown_variant():
    with pytest.raises(ValueError):
        AskSageVariantProvider(variant="bogus")


@responses.activate
def test_image_models_excluded_from_tools():
    payload = {"data": [
        {"id": "gemini-3-2-flash-image", "created": 1747000000},
        {"id": "gpt-image-1", "created": 1747000000},
        {"id": "flux-schnell", "created": 1747000000},
        {"id": "imagen-4", "created": 1747000000},
        {"id": "imagen4", "created": 1747000000},
        {"id": "gpt-4o", "created": 1747000000},
    ]}
    responses.get(OPENAI_URL, json=payload)
    models = {m.id: m for m in AskSageVariantProvider(variant="openai", api_key=KEY).list_models()}
    for image_id in ("gemini-3-2-flash-image", "gpt-image-1", "flux-schnell", "imagen-4", "imagen4"):
        assert models[image_id].supports_tools is False, image_id
    assert models["gpt-4o"].supports_tools is True


@responses.activate
def test_dedupe_prefers_earliest_created_and_nonempty_display():
    openai_payload = {"data": [
        {"id": "claude-sonnet-4", "owned_by": "anthropic", "created": 1000000000},
    ]}
    anth_payload = {"data": [
        {"type": "model", "id": "claude-sonnet-4", "display_name": "Claude Sonnet 4",
         "created_at": "2025-05-14T00:00:00Z"},
        {"type": "model", "id": "claude-haiku-4", "created_at": "2025-05-14T00:00:00Z"},
    ]}
    responses.get(OPENAI_URL, json=openai_payload)
    responses.get(ANTH_URL, json=anth_payload)
    models = {m.id: m for m in AskSageProvider(api_key=KEY).list_models()}
    # earliest created wins even though anthropic (processed first) has a later one
    assert models["claude-sonnet-4"].created.timestamp() == 1000000000
    # non-empty anthropic display_name preferred over openai's bare id
    assert models["claude-sonnet-4"].display_name == "Claude Sonnet 4"


@responses.activate
def test_dedupe_prefers_nonempty_created_when_other_side_missing():
    openai_payload = {"data": [{"id": "claude-sonnet-4", "owned_by": "anthropic", "created": 1747000000}]}
    anth_payload = {"data": [{"type": "model", "id": "claude-sonnet-4", "display_name": "Claude Sonnet 4"}]}
    responses.get(OPENAI_URL, json=openai_payload)
    responses.get(ANTH_URL, json=anth_payload)
    models = {m.id: m for m in AskSageProvider(api_key=KEY).list_models()}
    assert models["claude-sonnet-4"].created is not None
    assert models["claude-sonnet-4"].created.timestamp() == 1747000000


@responses.activate
def test_unexpected_anthropic_failure_leaves_capability_unknown(monkeypatch):
    responses.get(OPENAI_URL, json=_fx("openai_models.json"))
    provider = AskSageProvider(api_key=KEY)

    def fail(_key):
        raise RuntimeError("unexpected failure")

    monkeypatch.setattr(provider.variants["anthropic"], "_fetch", fail)
    models = {m.id: m for m in provider.list_models()}
    assert "anthropic" in provider.last_errors
    assert models["claude-sonnet-4"].metadata["anthropic_ok"] is None
    assert models["gpt-4o"].metadata["anthropic_ok"] is False


@responses.activate
def test_openai_owned_by_is_optional():
    responses.get(OPENAI_URL, json={"data": [{"id": "x"}, {"id": "y", "owned_by": 1}]})
    models = AskSageVariantProvider(variant="openai", api_key=KEY).list_models()
    assert all(model.owned_by is None for model in models)
