"""Lightweight UI smoke tests — no browser, no network."""

from types import SimpleNamespace

import pytest


def test_create_app_registers_without_error():
    from argopinion.app import create_app

    create_app()


def test_pages_importable():
    from argopinion.ui import pages

    assert pages.connect and pages.harnesses and pages.models and pages.overview and pages.recommend


def test_format_helpers():
    from argopinion.ui.format import backend_label, human_context, money, status_label

    assert human_context(128000) == "128k"
    assert human_context(1_500_000) == "1.5M"
    assert human_context(None) == "—"
    assert money(None) == "—"
    assert money(1.5) == "$1.50"
    assert money(0) == "$0.00"
    assert money(0.0000001) == "$0.0000001"
    assert money(0.0012) == "$0.0012"
    assert backend_label("argo") == "Argo"
    assert backend_label(None) == "Unknown"
    assert status_label(SimpleNamespace(reachable=True, authenticated=True)) == "connected"
    assert status_label(SimpleNamespace(reachable=True, authenticated=False)) == "auth needed"
    assert status_label(SimpleNamespace(reachable=False, authenticated=False)) == "unreachable"


def test_reference_pricing_helpers():
    from argopinion.providers.base import ModelInfo
    from argopinion.ui.components.model_card import compare_rows, detail_fields, sort_models, table_row
    from argopinion.ui.pages.models import TABLE_COLUMNS

    unknown = ModelInfo("unknown", "Unknown", "alcf", is_free=True)
    partial = ModelInfo("partial", "Partial", "argo", price_input_per_mtok=0.00001,
                        benchlm_input_verified=True)
    zero = ModelInfo("zero", "Zero", "alcf", is_free=True, price_input_per_mtok=0.0,
                     price_output_per_mtok=0.001, benchlm_input_verified=True, benchlm_output_verified=True)
    unverified = ModelInfo("unverified", "Unverified", "argo", price_input_per_mtok=0.0000001,
                           price_output_per_mtok=50)
    assert [m.id for m in sort_models([unknown, partial, zero], "cheapest")] == ["unknown", "zero", "partial"]
    assert [m.id for m in sort_models([unknown, partial, zero], "most-expensive")] == ["partial", "unknown", "zero"]
    row = table_row(unknown)
    assert row["price_in"] == row["price_out"] == "free"
    assert "Free tier" in row["caps_title"]
    assert table_row(partial)["price_in"] == "$0.00001"
    assert table_row(partial)["price_out"] == "—"
    assert [c["label"] for c in TABLE_COLUMNS if c["name"] in {"price_in", "price_out"}] == [
        "$ In /1M", "$ Out /1M"
    ]
    compare = dict(compare_rows([unknown, zero, partial]))
    assert compare["input / 1M tok"] == ["free", "free", "$0.00001"]
    assert compare["output / 1M tok"] == ["free", "free", "—"]
    assert compare["Free tier"] == ["yes", "yes", "no"]
    detail = dict(detail_fields(unknown))
    assert detail["input / 1M tok"] == "free"
    assert detail["output / 1M tok"] == "free"
    assert detail["Free tier"] == "yes"
    assert table_row(unverified)["price_in"] == table_row(unverified)["price_out"] == "—"
    assert dict(detail_fields(unverified))["output / 1M tok"] == "—"
    assert dict(compare_rows([unverified]))["input / 1M tok"] == ["—"]
    for sort in ("cheapest", "most-expensive"):
        assert sort_models([unverified, zero], sort)[-1] is unverified


@pytest.mark.parametrize("provider,cluster,backend", [
    ("alcf", None, None),
    *[("alcf", cluster, None) for cluster in ("sophia", "metis", "minerva", "tara")],
    *[(f"alcf-{cluster}", None, None) for cluster in ("sophia", "metis", "minerva", "tara")],
    *[(f"alcf-inference-{cluster}", None, None) for cluster in ("sophia", "metis", "minerva", "tara")],
    ("argo", None, "alcf"),
])
@pytest.mark.parametrize("known_price", [False, True])
def test_alcf_free_pricing_and_filter(provider, cluster, backend, known_price):
    from argopinion.providers.base import ModelInfo
    from argopinion.ui.components.model_card import (
        compare_rows,
        detail_fields,
        filter_models,
        sort_models,
        table_row,
    )

    alcf = ModelInfo("alcf-model", "ALCF", provider, cluster=cluster, is_free=False, supports_tools=True,
                     price_input_per_mtok=12.0 if known_price else None,
                     price_output_per_mtok=34.0 if known_price else None,
                     benchlm_input_verified=known_price, benchlm_output_verified=known_price)
    alcf.backend = backend
    paid = ModelInfo("paid", "Paid", "argo", supports_tools=True, price_input_per_mtok=1.0,
                     price_output_per_mtok=2.0, benchlm_input_verified=True, benchlm_output_verified=True)
    free = ModelInfo("free", "Free", "asksage-openai", is_free=True, supports_tools=True,
                     price_input_per_mtok=3.0, benchlm_input_verified=True)
    assert filter_models([alcf, paid, free], free_only=True) == [alcf, free]
    assert filter_models([alcf, paid], backend="alcf") == [alcf]
    assert sort_models([paid, alcf, free], "cheapest") == [alcf, paid, free]
    assert sort_models([paid, alcf, free], "most-expensive") == [free, paid, alcf]
    row = table_row(alcf)
    assert row["price_in"] == row["price_out"] == "free"
    assert "💰" in row["caps"] and "Free tier" in row["caps_title"]
    compare = dict(compare_rows([alcf, paid, free]))
    assert compare["input / 1M tok"] == ["free", "$1.00", "$3.00"]
    assert compare["output / 1M tok"] == ["free", "$2.00", "—"]
    assert compare["Free tier"] == ["yes", "no", "yes"]
    details = dict(detail_fields(alcf))
    assert details["input / 1M tok"] == "free"
    assert details["output / 1M tok"] == "free"
    assert details["Free tier"] == "yes"
    assert alcf.is_free is False and alcf.price_input_per_mtok == (12.0 if known_price else None)


def test_zero_reference_price_is_displayed_per_field():
    from argopinion.providers.base import ModelInfo
    from argopinion.ui.components.model_card import compare_rows, detail_fields, table_row

    model = ModelInfo("reference", "Reference", "argo", price_input_per_mtok=0,
                      price_output_per_mtok=0.00001, benchlm_input_verified=True,
                      benchlm_output_verified=True)
    row = table_row(model)
    assert (row["price_in"], row["price_out"]) == ("free", "$0.00001")
    assert dict(compare_rows([model]))["input / 1M tok"] == ["free"]
    assert dict(detail_fields(model))["output / 1M tok"] == "$0.00001"
    assert model.is_free is False


def test_non_alcf_free_tier_does_not_imply_zero_price():
    from argopinion.providers.base import ModelInfo
    from argopinion.ui.components.model_card import compare_rows, filter_models, sort_models, table_row

    free = ModelInfo("free", "Free", "asksage", is_free=True, supports_tools=True)
    alcf = ModelInfo("alcf", "ALCF", "alcf", supports_tools=True)
    assert filter_models([free, alcf], free_only=True) == [free, alcf]
    assert table_row(free)["price_in"] == table_row(free)["price_out"] == "—"
    assert dict(compare_rows([free]))["Free tier"] == ["yes"]
    for sort in ("cheapest", "most-expensive"):
        assert sort_models([free, alcf], sort) == [alcf, free]


def test_human_context_whole_millions():
    from argopinion.ui.format import human_context

    assert human_context(1_000_000) == "1M"
    assert human_context(2_000_000) == "2M"
    assert human_context(1_048_576) == "1M"


def test_shorten_collapses_and_truncates():
    from argopinion.ui.format import shorten

    assert shorten("a\n  b") == "a b"
    assert shorten("x" * 300, 20).endswith("…") and len(shorten("x" * 300, 20)) == 20
    assert shorten(None) == ""
