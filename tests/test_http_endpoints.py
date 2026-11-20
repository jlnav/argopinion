import pytest
import requests
import responses

from argopinion.providers._http import ProviderError, get_json, post_json
from argopinion.providers.endpoints import (
    ENDPOINTS,
    endpoint_by_anthropic_base,
    endpoint_by_opencode_id,
    endpoint_for,
)


@responses.activate
def test_get_json_ok_and_bearer():
    responses.get("https://x.test/models", json={"data": []})
    assert get_json("https://x.test/models", token="t") == {"data": []}
    assert responses.calls[0].request.headers["Authorization"] == "Bearer t"


@responses.activate
@pytest.mark.parametrize("code,kind", [(401, "auth"), (403, "auth"), (500, "http")])
def test_get_json_errors(code, kind):
    responses.get("https://x.test/m", status=code)
    with pytest.raises(ProviderError) as ei:
        get_json("https://x.test/m")
    assert ei.value.kind == kind


@responses.activate
def test_unreachable_and_parse():
    responses.get("https://x.test/a", body=requests.ConnectionError("boom"))
    responses.get("https://x.test/b", body="not json")
    with pytest.raises(ProviderError) as ei:
        get_json("https://x.test/a")
    assert ei.value.kind == "unreachable"
    with pytest.raises(ProviderError) as ei:
        get_json("https://x.test/b")
    assert ei.value.kind == "parse"


@responses.activate
def test_post_json_latency():
    responses.post("https://x.test/c", json={"ok": 1})
    data, ms = post_json("https://x.test/c", {"a": 1})
    assert data == {"ok": 1} and ms >= 0


def test_endpoint_table():
    assert len([e for e in ENDPOINTS.values() if e.backend == "alcf"]) == 4
    assert endpoint_for("alcf", "sophia").anthropic_base.endswith("/sophia/vllm")
    assert endpoint_for("asksage", protocol="anthropic").opencode_id == "asksage-anthropic"
    assert endpoint_for("argo").anthropic_base == "https://apps.inside.anl.gov/argoapi"
    with pytest.raises(ValueError):
        endpoint_for("alcf")
    assert endpoint_by_opencode_id("alcf-inference-metis").cluster == "metis"
    assert endpoint_by_anthropic_base("https://apps.inside.anl.gov/argoapi/").backend == "argo"
